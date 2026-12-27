"""Admin authentication, permissions, audit, message oversight (Phase 5).

Trust model (owner decision, PHASE1 §10.1): owner/moderator admins may
view and search retained messages; support may not.  Every privileged
read/write is written to the append-only audit log *without message
bodies* (search queries are stored only as a SHA-256 hash).  Anomalous
volume per admin per hour raises an alert that the handler forwards
to the owners.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import secrets
import struct
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dating_bot.domain.errors import DomainError, ValidationError
from dating_bot.infrastructure.config import Settings
from dating_bot.infrastructure.storage import ObjectStorage
from dating_bot.repositories.admin import AdminRepository
from dating_bot.repositories.chat import ChatRepository
from dating_bot.repositories.discovery import MatchingRepository
from dating_bot.repositories.models import (
    AdminAuditLog,
    AdminUser,
    Broadcast,
    ConsentRecord,
    Entitlement,
    GameParticipant,
    Like,
    Message,
    ModerationAction,
    Referral,
    Report,
    StarInvoice,
    StarTransaction,
)
from dating_bot.repositories.users import UserRepository
from dating_bot.services.chat_service import ChatService
from dating_bot.shared.persian import normalize_text

log = logging.getLogger(__name__)

ROLE_OWNER = "owner"
ROLE_MODERATOR = "moderator"
ROLE_SUPPORT = "support"

_PERMISSIONS: dict[str, set[str]] = {
    "reports.view": {ROLE_OWNER, ROLE_MODERATOR},
    "reports.decide": {ROLE_OWNER, ROLE_MODERATOR},
    "users.act": {ROLE_OWNER, ROLE_MODERATOR},
    "appeals.decide": {ROLE_OWNER, ROLE_MODERATOR},
    "photos.review": {ROLE_OWNER, ROLE_MODERATOR},
    "messages.view": {ROLE_OWNER, ROLE_MODERATOR},
    "messages.search": {ROLE_OWNER, ROLE_MODERATOR},
    "export.user": {ROLE_OWNER},
    "broadcast.send": {ROLE_OWNER},
    "admins.manage": {ROLE_OWNER},
    "audit.view": {ROLE_OWNER},
    "stats.view": {ROLE_OWNER, ROLE_MODERATOR, ROLE_SUPPORT},
}

_SENSITIVE_ACTIONS = {"message_search", "conversation_view", "export_user_data"}


@dataclass(frozen=True)
class AdminContext:
    admin_id: str
    user_id: str
    telegram_id: int
    role: str

    @property
    def is_owner(self) -> bool:
        return self.role == ROLE_OWNER


@dataclass(frozen=True)
class MessageHit:
    message: Message
    sender_nickname: str
    snippet: str


@dataclass(frozen=True)
class ConversationView:
    messages: list[Message]
    texts: dict[str, str]


# --- TOTP (RFC 6238, stdlib only) ---------------------------------------------------


def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _b32_decode(secret: str) -> bytes:
    padded = secret.strip().upper().replace(" ", "")
    padded += "=" * (-len(padded) % 8)
    return base64.b32decode(padded)


def totp_code_for_counter(secret_b32: str, counter: int) -> str:
    key = _b32_decode(secret_b32)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{binary % 1_000_000:06d}"


def current_totp_counter(now_ts: float | None = None) -> int:
    return int((time.time() if now_ts is None else now_ts) // 30)


def verify_totp_code(secret_b32: str, code: str, *, window: int = 1, now_ts: float | None = None) -> int | None:
    """Return the matched counter (raises nothing) or None."""
    cleaned = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(cleaned) != 6:
        return None
    counter = current_totp_counter(now_ts)
    for candidate in range(counter - window, counter + window + 1):
        if candidate < 0:
            continue
        if secrets.compare_digest(totp_code_for_counter(secret_b32, candidate), cleaned):
            return candidate
    return None


class AdminService:
    def __init__(
        self,
        session: AsyncSession,
        settings: Settings,
        media_storage: ObjectStorage | None = None,
        photos_storage: ObjectStorage | None = None,
        evidence_storage: ObjectStorage | None = None,
    ) -> None:
        self.session = session
        self.settings = settings
        self.media = media_storage
        self.photos = photos_storage
        self.evidence = evidence_storage
        self.admins = AdminRepository(session, settings)
        self.users = UserRepository(session, settings)
        self.matching = MatchingRepository(session)
        self.chat = ChatRepository(session)

    # --- identity / bootstrap -----------------------------------------------------
    def _role_for_telegram(self, telegram_id: int) -> str | None:
        if telegram_id in self.settings.owner_admin_ids:
            return ROLE_OWNER
        if telegram_id in self.settings.moderator_admin_ids:
            return ROLE_MODERATOR
        if telegram_id in self.settings.support_admin_ids:
            return ROLE_SUPPORT
        return None

    async def ensure_admin(self, telegram_id: int) -> AdminContext | None:
        """Resolve (creating the AppUser/AdminUser rows if needed) an admin.

        Env allowlists grant the role at bootstrap; an existing DB row is
        honoured even if the id was later removed from env, so disabling
        an admin is an explicit panel action, not a silent env edit.
        """
        env_role = self._role_for_telegram(telegram_id)
        user = await self.users.get_user_by_telegram_id(telegram_id)
        if user is None:
            if env_role is None:
                return None
            user = await self.users.create_user_with_identity(telegram_id)
            await self.session.flush()
        admin = await self.admins.get_admin_by_user_id(user.id)
        if admin is None:
            if env_role is None:
                return None
            admin = await self.admins.add_admin(AdminUser(user_id=user.id, role=env_role))
            await self.session.commit()
        elif env_role is not None and admin.role != env_role:
            # Env is the bootstrap authority for role changes.
            admin.role = env_role
            await self.session.commit()
        if not admin.is_active:
            raise DomainError("admin_disabled")
        return AdminContext(admin_id=admin.id, user_id=user.id, telegram_id=telegram_id, role=admin.role)

    async def get_context(self, ctx: AdminContext) -> AdminContext:
        admin = await self.admins.get_admin(ctx.admin_id)
        if admin is None or not admin.is_active:
            raise DomainError("admin_disabled")
        return AdminContext(
            admin_id=admin.id, user_id=ctx.user_id, telegram_id=ctx.telegram_id, role=admin.role
        )

    def require(self, ctx: AdminContext, permission: str) -> None:
        if ctx.role not in _PERMISSIONS.get(permission, set()):
            raise DomainError("admin_forbidden")

    async def require_totp(self, ctx: AdminContext) -> None:
        admin = await self.admins.get_admin(ctx.admin_id)
        if admin is None or admin.totp_enabled_at is None:
            raise DomainError("totp_required")

    # --- audit ----------------------------------------------------------------------
    async def audit(
        self,
        ctx: AdminContext | None,
        action: str,
        *,
        target_type: str | None = None,
        target_id: str | None = None,
        reason: str | None = None,
        details: dict | None = None,
    ) -> AdminAuditLog:
        entry = AdminAuditLog(
            actor_admin_id=ctx.admin_id if ctx else None,
            actor_user_id=ctx.user_id if ctx else None,
            actor_role=ctx.role if ctx else "system",
            action=action,
            target_type=target_type,
            target_id=str(target_id) if target_id else None,
            reason=(reason or "")[:300] or None,
            details=details or {},
        )
        return await self.admins.add_audit(entry)

    async def check_anomaly(self, ctx: AdminContext) -> bool:
        """True (once/hour) when this admin's sensitive-action volume spikes."""
        since = datetime.now(UTC) - timedelta(hours=1)
        count = await self.admins.count_audit_since(
            actor_user_id=ctx.user_id, action_in=sorted(_SENSITIVE_ACTIONS), since=since
        )
        if count < self.settings.admin_audit_anomaly_threshold_per_hour:
            return False
        if await self.admins.has_recent_audit(
            actor_user_id=ctx.user_id, action="anomaly_alert", since=since
        ):
            return False
        await self.audit(
            ctx,
            "anomaly_alert",
            target_type="admin",
            target_id=ctx.admin_id,
            details={"count_last_hour": count},
        )
        return True

    # --- TOTP enrollment / verification ------------------------------------------------
    async def _admin_or_raise(self, ctx: AdminContext) -> AdminUser:
        admin = await self.admins.get_admin(ctx.admin_id)
        if admin is None:
            raise DomainError("admin_not_found")
        return admin

    async def start_totp_enrollment(self, ctx: AdminContext) -> str:
        admin = await self._admin_or_raise(ctx)
        secret = generate_totp_secret()
        cipher = await self.users.user_cipher(ctx.user_id)
        admin.totp_secret_enc = cipher.encrypt(secret)
        admin.totp_enabled_at = None
        admin.totp_last_step = -1
        await self.audit(ctx, "totp_enroll_start", target_type="admin", target_id=admin.id)
        await self.session.commit()
        return secret

    async def _verify_with_replay_guard(self, admin: AdminUser, user_id: str, code: str) -> int:
        if not admin.totp_secret_enc:
            raise ValidationError("totp_not_enabled")
        cipher = await self.users.user_cipher(user_id)
        secret = cipher.decrypt(admin.totp_secret_enc)
        counter = verify_totp_code(secret, code, window=self.settings.admin_totp_window_steps)
        if counter is None or counter <= admin.totp_last_step:
            raise ValidationError("totp_code_invalid")
        return counter

    async def confirm_totp_enrollment(self, ctx: AdminContext, code: str) -> None:
        admin = await self._admin_or_raise(ctx)
        counter = await self._verify_with_replay_guard(admin, ctx.user_id, code)
        admin.totp_last_step = counter
        admin.totp_enabled_at = datetime.now(UTC)
        await self.audit(ctx, "totp_enroll_confirm", target_type="admin", target_id=admin.id)
        await self.session.commit()

    async def verify_totp(self, ctx: AdminContext, code: str) -> None:
        admin = await self._admin_or_raise(ctx)
        if admin.totp_enabled_at is None:
            raise ValidationError("totp_not_enabled")
        counter = await self._verify_with_replay_guard(admin, ctx.user_id, code)
        admin.totp_last_step = counter
        await self.audit(ctx, "totp_verify", target_type="admin", target_id=admin.id)
        await self.session.commit()

    async def reset_totp(self, ctx: AdminContext, target_admin_id: str) -> None:
        self.require(ctx, "admins.manage")
        await self.require_totp(ctx)
        target = await self.admins.get_admin(target_admin_id)
        if target is None:
            raise DomainError("admin_not_found")
        target.totp_secret_enc = None
        target.totp_enabled_at = None
        target.totp_last_step = -1
        await self.audit(
            ctx, "admin_totp_reset", target_type="admin", target_id=target_admin_id
        )
        await self.session.commit()

    async def set_admin_active(self, ctx: AdminContext, target_admin_id: str, *, active: bool) -> None:
        self.require(ctx, "admins.manage")
        await self.require_totp(ctx)
        target = await self.admins.get_admin(target_admin_id)
        if target is None:
            raise DomainError("admin_not_found")
        if target.id == ctx.admin_id and not active:
            raise ValidationError("admin_target_protected")
        if (
            not active
            and target.role == ROLE_OWNER
            and target.is_active
            and await self.admins.count_active_owners() <= 1
        ):
            raise ValidationError("admin_target_protected")
        target.is_active = active
        await self.audit(
            ctx,
            "admin_enable" if active else "admin_disable",
            target_type="admin",
            target_id=target_admin_id,
        )
        await self.session.commit()

    async def list_admins(self, ctx: AdminContext) -> list[AdminUser]:
        self.require(ctx, "admins.manage")
        return await self.admins.list_admins()

    # --- message oversight (owner/moderator only) -----------------------------------------
    def _chat_service(self) -> ChatService:
        if self.media is None:
            raise DomainError("admin_forbidden")
        return ChatService(self.session, self.settings, self.media)

    async def _decrypt_text(self, message: Message) -> str | None:
        if not message.body_enc:
            return None
        try:
            cipher = await self.users.user_cipher(message.sender_id)
            return cipher.decrypt(message.body_enc)
        except Exception:  # noqa: BLE001 - sender key may be shredded (deleted sender)
            return None

    async def _nickname(self, user_id: str) -> str:
        profile = await self.users.get_profile(user_id)
        return (profile.nickname if profile and profile.nickname else "") or "—"

    async def search_messages(
        self, ctx: AdminContext, query: str, *, limit: int | None = None, offset: int = 0
    ) -> tuple[list[MessageHit], bool]:
        """Keyword search decrypting at query time (no plaintext index)."""
        self.require(ctx, "messages.search")
        needle = normalize_text(query or "")
        if not needle:
            raise ValidationError("admin_search_query_empty")
        max_results = min(limit or self.settings.admin_message_search_limit, 200)
        hits: list[MessageHit] = []
        matched = 0
        scanned = 0
        batch_offset = 0
        while len(hits) < max_results:
            batch = await self.admins.list_text_messages_for_search(
                offset=batch_offset, limit=200
            )
            if not batch:
                break
            batch_offset += len(batch)
            scanned += len(batch)
            for message in batch:
                text = await self._decrypt_text(message)
                if text is None or needle not in text:
                    continue
                matched += 1
                if matched <= offset:
                    continue
                index = text.index(needle)
                start = max(0, index - 60)
                snippet = ("…" if start else "") + text[start : index + len(needle) + 80].replace("\n", " ")
                hits.append(
                    MessageHit(
                        message=message,
                        sender_nickname=await self._nickname(message.sender_id),
                        snippet=snippet.strip(),
                    )
                )
                if len(hits) >= max_results:
                    break
        await self.audit(
            ctx,
            "message_search",
            target_type="message",
            details={
                "query_hash": hashlib.sha256(needle.encode()).hexdigest()[:16],
                "result_count": matched,
                "scanned": scanned,
            },
        )
        alerted = await self.check_anomaly(ctx)
        await self.session.commit()
        return hits, alerted

    async def view_conversation(
        self, ctx: AdminContext, conversation_id: str, *, limit: int = 50
    ) -> tuple[ConversationView, bool]:
        self.require(ctx, "messages.view")
        conversation = await self.matching.get_conversation(conversation_id)
        if conversation is None:
            raise DomainError("conversation_not_found")
        messages = await self.chat.list_messages(conversation_id, limit=limit)
        ordered = list(reversed(messages))
        texts: dict[str, str] = {}
        for message in ordered:
            text = await self._decrypt_text(message)
            if text is not None:
                texts[message.id] = text
        await self.audit(
            ctx,
            "conversation_view",
            target_type="conversation",
            target_id=conversation_id,
            details={"message_count": len(ordered)},
        )
        alerted = await self.check_anomaly(ctx)
        await self.session.commit()
        return ConversationView(messages=ordered, texts=texts), alerted

    async def get_chat_photo_bytes(self, ctx: AdminContext, message_id: str) -> bytes:
        self.require(ctx, "photos.review")
        data = await self._chat_service().get_message_media_for_review(message_id)
        await self.audit(ctx, "photo_view", target_type="message", target_id=message_id)
        await self.session.commit()
        return data

    async def get_profile_photo_bytes(self, ctx: AdminContext, photo_id: str) -> bytes:
        self.require(ctx, "photos.review")
        photo = await self.users.get_photo(photo_id)
        if photo is None or self.photos is None:
            raise DomainError("photo_no_longer_available")
        data = await self.photos.get(photo.object_key)
        await self.audit(ctx, "photo_view", target_type="profile_photo", target_id=photo_id)
        await self.session.commit()
        return data

    async def get_verification_photo_bytes(self, ctx: AdminContext, attempt_id: str) -> bytes:
        self.require(ctx, "photos.review")
        attempt = await self.users.get_verification(attempt_id)
        if attempt is None or attempt.object_key is None or self.evidence is None:
            raise DomainError("photo_no_longer_available")
        data = await self.evidence.get(attempt.object_key)
        await self.audit(ctx, "photo_view", target_type="verification", target_id=attempt_id)
        await self.session.commit()
        return data

    # --- stats / audit -------------------------------------------------------------------------
    async def stats(self, ctx: AdminContext) -> dict[str, int]:
        self.require(ctx, "stats.view")
        result = await self.admins.stats(datetime.now(UTC) - timedelta(hours=24))
        await self.audit(ctx, "stats_view")
        await self.session.commit()
        return result

    async def list_audit(self, ctx: AdminContext, *, limit: int = 20) -> list[AdminAuditLog]:
        self.require(ctx, "audit.view")
        entries = await self.admins.list_audit(limit=limit)
        await self.audit(ctx, "audit_view")
        await self.session.commit()
        return entries

    # --- broadcasts --------------------------------------------------------------------------------
    async def create_broadcast(self, ctx: AdminContext, text: str) -> Broadcast:
        self.require(ctx, "broadcast.send")
        await self.require_totp(ctx)
        clean = normalize_text(text or "")
        if not clean or len(clean) > 1000:
            raise ValidationError("broadcast_text_invalid")
        admin_ids = await self.admins.admin_user_ids()
        recipients = await self.admins.list_active_recipient_ids(exclude_user_ids=admin_ids)
        cipher = await self.users.user_cipher(ctx.user_id)
        broadcast = await self.admins.add_broadcast(
            Broadcast(
                created_by_admin_id=ctx.admin_id,
                text_enc=cipher.encrypt(clean),
                recipient_user_ids=recipients,
            )
        )
        await self.audit(
            ctx,
            "broadcast_create",
            target_type="broadcast",
            target_id=broadcast.id,
            details={"recipients": len(recipients)},
        )
        await self.session.commit()
        await self.session.refresh(broadcast)
        return broadcast

    async def deliver_broadcasts(self, bot, *, max_per_run: int = 200) -> int:
        """Deliver the oldest queued broadcast at the configured pace."""
        broadcast = await self.admins.get_next_broadcast()
        if broadcast is None:
            return 0
        creator = await self.admins.get_admin(broadcast.created_by_admin_id)
        if creator is None:
            broadcast.status = "failed"
            broadcast.last_error_type = "creator_missing"
            broadcast.finished_at = datetime.now(UTC)
            await self.session.commit()
            return 0
        cipher = await self.users.user_cipher(creator.user_id)
        text = cipher.decrypt(broadcast.text_enc)
        recipients = list(broadcast.recipient_user_ids or [])
        if broadcast.status == "pending":
            broadcast.status = "sending"
            broadcast.started_at = datetime.now(UTC)
        interval = 1.0 / max(1, self.settings.broadcast_rate_per_second)
        delivered_now = 0
        cursor = int(broadcast.sent_count or 0)
        try:
            while cursor < len(recipients) and delivered_now < max_per_run:
                user_id = recipients[cursor]
                cursor += 1
                delivered_now += 1
                try:
                    identity = await self.users.get_identity(user_id)
                    if identity is None:
                        raise LookupError("no identity")
                    recipient_cipher = await self.users.user_cipher(user_id)
                    telegram_id = int(recipient_cipher.decrypt(identity.telegram_id_enc))
                    await bot.send_message(telegram_id, text)
                    broadcast.delivered_count = int(broadcast.delivered_count or 0) + 1
                except Exception as exc:  # noqa: BLE001 - one bad recipient never stops the run
                    broadcast.failed_count = int(broadcast.failed_count or 0) + 1
                    broadcast.last_error_type = type(exc).__name__
                broadcast.sent_count = cursor
                if delivered_now < max_per_run and cursor < len(recipients):
                    await asyncio.sleep(interval)
        finally:
            if cursor >= len(recipients):
                broadcast.status = "sent"
                broadcast.finished_at = datetime.now(UTC)
            await self.session.commit()
        return delivered_now

    # --- per-user export (owner only, recorded reason) ------------------------------------------------
    async def _decrypt_with_owner(self, owner_user_id: str, token: str | None) -> str | None:
        if not token:
            return None
        try:
            cipher = await self.users.user_cipher(owner_user_id)
            return cipher.decrypt(token)
        except Exception:  # noqa: BLE001
            return None

    async def export_user_data(self, ctx: AdminContext, target_user_id: str, reason: str) -> dict:
        self.require(ctx, "export.user")
        await self.require_totp(ctx)
        clean_reason = normalize_text(reason or "")
        if len(clean_reason) < 5:
            raise ValidationError("admin_export_reason_required")
        user = await self.users.get_user(target_user_id)
        if user is None:
            raise DomainError("target_unavailable")
        profile = await self.users.get_profile(target_user_id)
        interests = await self.users.list_interest_codes(target_user_id)
        consents = (
            await self.session.scalars(
                select(ConsentRecord).where(ConsentRecord.user_id == target_user_id)
            )
        ).all()
        photos = await self.users.list_photos(target_user_id)
        conversations = await self.matching.list_conversations_for_user(target_user_id)
        messages_out: list[dict] = []
        for conversation in conversations:
            rows = await self.chat.list_messages(conversation.id, limit=500)
            for message in reversed(rows):
                messages_out.append(
                    {
                        "conversation_id": conversation.id,
                        "sender_id": message.sender_id,
                        "content_type": message.content_type,
                        "text": await self._decrypt_text(message),
                        "status": message.status,
                        "safety_codes": message.safety_codes,
                        "created_at": _iso(message.created_at),
                    }
                )
        likes_given = (
            await self.session.scalars(select(Like).where(Like.actor_id == target_user_id))
        ).all()
        likes_out = [
            {
                "target_id": like.target_id,
                "kind": like.kind,
                "intro": await self._decrypt_with_owner(target_user_id, like.intro_message_enc),
                "created_at": _iso(like.created_at),
            }
            for like in likes_given
        ]
        reports_by = (
            await self.session.scalars(select(Report).where(Report.reporter_id == target_user_id))
        ).all()
        reports_about = (
            await self.session.scalars(select(Report).where(Report.target_user_id == target_user_id))
        ).all()

        async def report_row(report: Report) -> dict:
            return {
                "id": report.id,
                "reason_code": report.reason_code,
                "status": report.status,
                "risk_score": report.risk_score,
                "details": await self._decrypt_with_owner(report.reporter_id, report.details_enc),
                "created_at": _iso(report.created_at),
            }

        reports_by_out = [await report_row(r) for r in reports_by]
        reports_about_out = [await report_row(r) for r in reports_about]

        actions = (
            await self.session.scalars(
                select(ModerationAction).where(ModerationAction.target_user_id == target_user_id)
            )
        ).all()
        badges_text = (
            await self.session.scalars(
                select(GameParticipant).where(GameParticipant.user_id == target_user_id)
            )
        ).all()
        # Phase 8: payments & referrals belong to a complete user export.
        # Telegram charge ids are intentionally excluded (internal ids only).
        invoices = (
            await self.session.scalars(
                select(StarInvoice).where(StarInvoice.user_id == target_user_id)
            )
        ).all()
        transactions = (
            await self.session.scalars(
                select(StarTransaction).where(StarTransaction.user_id == target_user_id)
            )
        ).all()
        entitlements = (
            await self.session.scalars(
                select(Entitlement).where(Entitlement.user_id == target_user_id)
            )
        ).all()
        referrals_out = (
            await self.session.scalars(
                select(Referral).where(
                    (Referral.referrer_user_id == target_user_id)
                    | (Referral.referred_user_id == target_user_id)
                )
            )
        ).all()
        payments_out = {
            "invoices": [
                {
                    "id": inv.id,
                    "product_code": inv.product_code,
                    "amount_stars": inv.amount_stars,
                    "currency": inv.currency,
                    "status": inv.status,
                    "created_at": _iso(inv.created_at),
                    "paid_at": _iso(inv.paid_at),
                }
                for inv in invoices
            ],
            "transactions": [
                {
                    "id": tx.id,
                    "amount_stars": tx.amount_stars,
                    "currency": tx.currency,
                    "status": tx.status,
                    "created_at": _iso(tx.created_at),
                    "refunded_at": _iso(tx.refunded_at),
                }
                for tx in transactions
            ],
            "entitlements": [
                {
                    "kind": e.kind,
                    "source": e.source,
                    "starts_at": _iso(e.starts_at),
                    "ends_at": _iso(e.ends_at),
                    "credits_total": e.credits_total,
                    "credits_used": e.credits_used,
                    "revoked_at": _iso(e.revoked_at),
                }
                for e in entitlements
            ],
            "referrals": [
                {
                    "role": "referrer" if r.referrer_user_id == target_user_id else "referred",
                    "status": r.status,
                    "created_at": _iso(r.created_at),
                    "qualified_at": _iso(r.qualified_at),
                    "rewarded_at": _iso(r.rewarded_at),
                }
                for r in referrals_out
            ],
        }
        data = {
            "exported_at": _iso(datetime.now(UTC)),
            "user": {
                "id": user.id,
                "state": user.state,
                "locale": user.locale,
                "created_at": _iso(user.created_at),
            },
            "profile": (
                {
                    "nickname": profile.nickname,
                    "birth_year": profile.birth_year,
                    "gender": profile.gender,
                    "province_code": profile.province_code,
                    "city_id": profile.city_id,
                    "goal": profile.goal,
                    "bio": profile.bio,
                    "status": profile.status,
                    "is_photo_verified": profile.is_photo_verified,
                }
                if profile
                else None
            ),
            "interests": interests,
            "consents": [
                {"type": c.consent_type, "version": c.version, "accepted_at": _iso(c.accepted_at)}
                for c in consents
            ],
            "photos": [
                {
                    "id": p.id,
                    "status": p.status,
                    "sha256": p.sha256,
                    "created_at": _iso(p.created_at),
                }
                for p in photos
            ],
            "conversations": [
                {"id": c.id, "status": c.status, "created_at": _iso(c.created_at)}
                for c in conversations
            ],
            "messages": messages_out,
            "likes_given": likes_out,
            "reports_by": reports_by_out,
            "reports_about": reports_about_out,
            "moderation_actions": [
                {"action": a.action, "created_at": _iso(a.created_at)} for a in actions
            ],
            "payments": payments_out,
            "game_participations": [
                {"session_id": g.session_id, "score": g.score} for g in badges_text
            ],
        }
        await self.audit(
            ctx,
            "export_user_data",
            target_type="user",
            target_id=target_user_id,
            reason=clean_reason[:300],
            details={"messages_exported": len(messages_out)},
        )
        await self.session.commit()
        return data


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None

