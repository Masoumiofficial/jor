"""Anonymous chat relay service (Phase 4).

The bot is the only visible party: senders write to the bot, the service
checks memberships/blocks/safety, and the handler relays to the other
user.  Bodies are encrypted with the sender's key; media bytes are
encrypted before they touch storage.  Nothing here ever returns a
counterpart's Telegram id/username/phone to the other side — the sole
exception is an accepted contact exchange, by design.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from dating_bot.domain.enums import ProfileStatus, UserState
from dating_bot.domain.errors import DomainError, ValidationError
from dating_bot.infrastructure.config import Settings
from dating_bot.infrastructure.crypto import FieldCipher
from dating_bot.infrastructure.images import blurred_jpeg_bytes, process_image_bytes
from dating_bot.infrastructure.storage import ObjectStorage
from dating_bot.repositories.chat import ChatRepository
from dating_bot.repositories.discovery import MatchingRepository
from dating_bot.repositories.models import (
    ContactExchange,
    GameSession,
    Message,
    MessageDelivery,
    ModerationAction,
)
from dating_bot.repositories.reference import ReferenceRepository
from dating_bot.repositories.users import UserRepository
from dating_bot.services.safety_service import SafetyDecision, SafetyScanner
from dating_bot.shared.persian import normalize_text

log = logging.getLogger(__name__)

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{5,32}$")
_FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,200}$")
MAX_VOICE_BYTES = 5 * 1024 * 1024


@dataclass(frozen=True)
class SendResult:
    message: Message
    recipient_id: str
    delivered: bool
    safety: SafetyDecision
    relay_text: str | None = None
    relay_file_id: str | None = None
    relay_bytes: bytes | None = None


@dataclass(frozen=True)
class PhotoSendResult:
    message: Message
    recipient_id: str
    state: str  # held_consent | held_review
    blurred_bytes: bytes | None = None


@dataclass(frozen=True)
class PhotoConsentResult:
    message: Message
    accept: bool
    ready_to_deliver: bool
    original_bytes: bytes | None
    sender_id: str
    recipient_id: str


@dataclass(frozen=True)
class ContactResult:
    exchange: ContactExchange
    contact_value: str | None  # only when accepted


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


class ChatService:
    def __init__(
        self,
        session: AsyncSession,
        settings: Settings,
        media_storage: ObjectStorage,
        scanner: SafetyScanner | None = None,
    ) -> None:
        self.session = session
        self.settings = settings
        self.media = media_storage
        self.scanner = scanner or SafetyScanner()
        self.users = UserRepository(session, settings)
        self.matching = MatchingRepository(session)
        self.chat = ChatRepository(session)
        self.reference = ReferenceRepository(session)

    # --- helpers ---------------------------------------------------------------
    async def _conversation_for_member(self, conversation_id: str, user_id: str, *, require_active: bool = True):
        conversation = await self.matching.get_conversation(conversation_id)
        if conversation is None or user_id not in (conversation.user_a_id, conversation.user_b_id):
            raise DomainError("conversation_not_found")
        if require_active and conversation.status != "active":
            raise DomainError("conversation_closed")
        if require_active:
            member = await self.users.get_user(user_id)
            if member is None or member.state in (
                UserState.SUSPENDED.value,
                UserState.BANNED.value,
                UserState.DELETED.value,
            ):
                raise DomainError("account_suspended")
            member_profile = await self.users.get_profile(user_id)
            if member_profile is not None and member_profile.status == ProfileStatus.SUSPENDED.value:
                raise DomainError("account_suspended")
        return conversation

    @staticmethod
    def _other_id(conversation, user_id: str) -> str:
        return conversation.user_b_id if conversation.user_a_id == user_id else conversation.user_a_id

    async def _check_rate_limit(self, conversation_id: str, sender_id: str) -> None:
        since = datetime.now(UTC) - timedelta(minutes=1)
        count = await self.chat.count_messages_since(conversation_id, sender_id, since)
        if count >= self.settings.chat_rate_limit_per_minute:
            raise DomainError("rate_limited")

    async def _insert_message(self, conversation_id: str, factory) -> Message:
        """Insert with per-conversation sequence, retrying on races."""
        last_error: Exception | None = None
        for _attempt in range(4):
            message = factory(await self.chat.next_seq_no(conversation_id))
            try:
                await self.chat.add_message(message)
                return message
            except IntegrityError as exc:  # concurrent send took the seq
                await self.session.rollback()
                last_error = exc
        raise DomainError("rate_limited") from last_error

    async def _sender_cipher(self, user_id: str) -> FieldCipher:
        return await self.users.user_cipher(user_id)

    async def _store_encrypted(self, sender_id: str, prefix: str, data: bytes) -> str:
        cipher = await self._sender_cipher(sender_id)
        key = f"{prefix}/{sender_id}/{uuid.uuid4()}.bin"
        await self.media.put(key, cipher.encrypt_bytes(data), "application/octet-stream")
        return key

    async def _load_media(self, message: Message, *, blurred: bool = False) -> bytes:
        key = message.blur_object_key if blurred else message.object_key
        if not key:
            raise DomainError("photo_no_longer_available")
        blob = await self.media.get(key)
        cipher = await self._sender_cipher(message.sender_id)
        return cipher.decrypt_bytes(blob)

    # --- text ---------------------------------------------------------------------
    async def send_text(self, conversation_id: str, sender_id: str, raw_text: str) -> SendResult:
        conversation = await self._conversation_for_member(conversation_id, sender_id)
        await self._check_rate_limit(conversation_id, sender_id)
        text = normalize_text(raw_text or "")
        if not text:
            raise ValidationError("message_empty")
        if len(text) > 4000:
            raise ValidationError("message_too_long")
        if await self.matching.is_blocked_between(sender_id, self._other_id(conversation, sender_id)):
            raise DomainError("blocked_interaction")

        decision = self.scanner.scan(text)
        body_hash = hashlib.sha256(text.encode()).hexdigest()
        now = datetime.now(UTC)
        if decision.action != "block":
            repeats = await self.chat.count_recent_hash(
                conversation_id, sender_id, body_hash, now - timedelta(minutes=10)
            )
            if repeats >= 2:
                decision = SafetyDecision(
                    action="block",
                    risk_score=60,
                    codes=sorted(set(decision.codes) | {"spam_repetition"}),
                )
        if decision.action == "warn":
            warned = await self.chat.count_warned_since(sender_id, now - timedelta(hours=1))
            if warned >= 3:
                decision = SafetyDecision(
                    action="block",
                    risk_score=80,
                    codes=sorted(set(decision.codes) | {"repeated_after_warning"}),
                )

        cipher = await self._sender_cipher(sender_id)
        blocked = decision.action == "block"
        message = await self._insert_message(conversation_id,
            lambda seq: Message(
                conversation_id=conversation_id,
                sender_id=sender_id,
                seq_no=seq,
                content_type="text",
                body_enc=cipher.encrypt(text),
                body_hash=body_hash,
                status="flagged" if blocked else "sent",
                safety_action="blocked" if blocked else ("warned" if decision.action == "warn" else "none"),
                safety_codes=decision.codes,
                risk_score=decision.risk_score,
                consent_status="not_required",
            )
        )
        conversation.last_activity_at = now
        if blocked:
            await self._maybe_auto_suspend(sender_id, now)
        await self.session.commit()
        await self.session.refresh(message)
        return SendResult(
            message=message,
            recipient_id=self._other_id(conversation, sender_id),
            delivered=not blocked,
            safety=decision,
            relay_text=None if blocked else text,
        )

    async def _maybe_auto_suspend(self, sender_id: str, now: datetime) -> None:
        """Phase-5 anti-abuse: repeated blocked sends suspend the account."""
        threshold = self.settings.auto_suspend_blocked_messages_per_day
        if threshold <= 0:
            return
        blocked_count = await self.chat.count_blocked_since(sender_id, now - timedelta(days=1))
        if blocked_count < threshold:
            return
        user = await self.users.get_user(sender_id)
        if user is None or user.state != UserState.ACTIVE.value:
            return
        user.state = UserState.SUSPENDED.value
        profile = await self.users.get_profile(sender_id)
        if profile is not None:
            profile.status = ProfileStatus.SUSPENDED.value
        self.session.add(
            ModerationAction(target_user_id=sender_id, action="suspend", admin_id=None)
        )
        await self.session.flush()
        log.warning(
            "account auto-suspended after repeated blocked messages",
            extra={"fields": {"blocked_24h": blocked_count}},
        )

    # --- sticker / voice --------------------------------------------------------------
    async def send_sticker(self, conversation_id: str, sender_id: str, file_id: str, emoji: str | None) -> SendResult:
        conversation = await self._conversation_for_member(conversation_id, sender_id)
        await self._check_rate_limit(conversation_id, sender_id)
        if not _FILE_ID_RE.match(file_id or ""):
            raise ValidationError("sticker_invalid")
        if await self.matching.is_blocked_between(sender_id, self._other_id(conversation, sender_id)):
            raise DomainError("blocked_interaction")
        cipher = await self._sender_cipher(sender_id)
        message = await self._insert_message(conversation_id,
            lambda seq: Message(
                conversation_id=conversation_id,
                sender_id=sender_id,
                seq_no=seq,
                content_type="sticker",
                telegram_file_id_enc=cipher.encrypt(file_id),
                body_hash=hashlib.sha256(file_id.encode()).hexdigest(),
                emoji=(emoji or "")[:32] or None,
                status="sent",
                consent_status="not_required",
            )
        )
        conversation.last_activity_at = datetime.now(UTC)
        await self.session.commit()
        await self.session.refresh(message)
        return SendResult(
            message=message,
            recipient_id=self._other_id(conversation, sender_id),
            delivered=True,
            safety=SafetyDecision("allow", 0, []),
            relay_file_id=file_id,
        )

    async def send_voice(
        self, conversation_id: str, sender_id: str, raw: bytes, *, duration_sec: int | None = None
    ) -> SendResult:
        conversation = await self._conversation_for_member(conversation_id, sender_id)
        await self._check_rate_limit(conversation_id, sender_id)
        if not raw:
            raise ValidationError("voice_empty")
        if len(raw) > MAX_VOICE_BYTES:
            raise ValidationError("voice_too_large")
        if not (raw.startswith((b"OggS", b"ID3")) or raw[:4] in (b"RIFF", b"\xff\xfb")):
            raise ValidationError("voice_invalid_type")
        if await self.matching.is_blocked_between(sender_id, self._other_id(conversation, sender_id)):
            raise DomainError("blocked_interaction")
        key = await self._store_encrypted(sender_id, "voice", raw)
        try:
            message = await self._insert_message(conversation_id,
                lambda seq: Message(
                    conversation_id=conversation_id,
                    sender_id=sender_id,
                    seq_no=seq,
                    content_type="voice",
                    object_key=key,
                    mime_type="audio/ogg",
                    duration_sec=duration_sec,
                    body_hash=hashlib.sha256(raw).hexdigest(),
                    status="sent",
                    consent_status="not_required",
                )
            )
        except Exception:
            await self.media.delete(key)
            raise
        conversation.last_activity_at = datetime.now(UTC)
        await self.session.commit()
        await self.session.refresh(message)
        return SendResult(
            message=message,
            recipient_id=self._other_id(conversation, sender_id),
            delivered=True,
            safety=SafetyDecision("allow", 0, []),
            relay_bytes=raw,
        )

    # --- photo with consent --------------------------------------------------------------
    def _hash_distance(self, a_hex: str, b_hex: str) -> int:
        try:
            return (int(a_hex, 16) ^ int(b_hex, 16)).bit_count()
        except ValueError:
            return 99

    async def send_photo(self, conversation_id: str, sender_id: str, raw: bytes) -> PhotoSendResult:
        conversation = await self._conversation_for_member(conversation_id, sender_id)
        await self._check_rate_limit(conversation_id, sender_id)
        recipient_id = self._other_id(conversation, sender_id)
        if await self.matching.is_blocked_between(sender_id, recipient_id):
            raise DomainError("blocked_interaction")

        processed = await asyncio.to_thread(process_image_bytes, raw)
        blurred = await asyncio.to_thread(blurred_jpeg_bytes, processed.data)

        sender = await self.users.get_user(sender_id)
        created = _as_utc(sender.created_at) if sender else None
        established_by_age = created is not None and created < datetime.now(UTC) - timedelta(days=7)
        established = established_by_age or await self.chat.has_delivered_photo(sender_id)
        known_bad = any(
            self._hash_distance(processed.perceptual_hash, known) <= 6
            for known in await self.chat.rejected_photo_hashes()
        )
        held_for_review = known_bad or not established
        status = "held_review" if held_for_review else "held_consent"

        cipher = await self._sender_cipher(sender_id)
        object_key = f"photo/{sender_id}/{uuid.uuid4()}.bin"
        blur_key = f"photo-blur/{sender_id}/{uuid.uuid4()}.bin"
        await self.media.put(object_key, cipher.encrypt_bytes(processed.data), "application/octet-stream")
        await self.media.put(blur_key, cipher.encrypt_bytes(blurred), "application/octet-stream")
        try:
            message = await self._insert_message(conversation_id,
                lambda seq: Message(
                    conversation_id=conversation_id,
                    sender_id=sender_id,
                    seq_no=seq,
                    content_type="photo",
                    object_key=object_key,
                    blur_object_key=blur_key,
                    mime_type=processed.content_type,
                    photo_sha256=processed.sha256,
                    perceptual_hash=processed.perceptual_hash,
                    body_hash=processed.sha256,
                    status=status,
                    consent_status="pending",
                )
            )
        except Exception:
            await self.media.delete(object_key)
            await self.media.delete(blur_key)
            raise
        conversation.last_activity_at = datetime.now(UTC)
        await self.session.commit()
        await self.session.refresh(message)
        return PhotoSendResult(
            message=message,
            recipient_id=recipient_id,
            state=status,
            blurred_bytes=None if held_for_review else blurred,
        )

    async def respond_photo_consent(self, message_id: str, responder_id: str, *, accept: bool) -> PhotoConsentResult:
        message = await self.chat.get_message(message_id)
        if message is None or message.content_type != "photo":
            raise DomainError("photo_no_longer_available")
        conversation = await self._conversation_for_member(
            message.conversation_id, responder_id, require_active=False
        )
        recipient_id = self._other_id(conversation, message.sender_id)
        if responder_id != recipient_id:
            raise DomainError("conversation_not_found")
        if message.status in ("rejected", "purged", "flagged"):
            raise ValidationError("photo_no_longer_available")
        if message.status == "delivered" and accept:
            return PhotoConsentResult(
                message=message, accept=True, ready_to_deliver=True,
                original_bytes=await self._load_media(message),
                sender_id=message.sender_id, recipient_id=recipient_id,
            )
        if message.consent_status not in ("pending", "accepted"):
            raise ValidationError("photo_no_longer_available")

        if accept:
            message.consent_status = "accepted"
            if message.status == "held_review":
                await self.session.commit()
                return PhotoConsentResult(
                    message=message, accept=True, ready_to_deliver=False, original_bytes=None,
                    sender_id=message.sender_id, recipient_id=recipient_id,
                )
            message.status = "delivered"
            await self.session.commit()
            return PhotoConsentResult(
                message=message, accept=True, ready_to_deliver=True,
                original_bytes=await self._load_media(message),
                sender_id=message.sender_id, recipient_id=recipient_id,
            )

        keys = [k for k in (message.object_key, message.blur_object_key) if k]
        message.consent_status = "declined"
        message.status = "rejected"
        message.object_key = None
        message.blur_object_key = None
        await self.session.commit()
        for key in keys:
            await self.media.delete(key)
        return PhotoConsentResult(
            message=message, accept=False, ready_to_deliver=False, original_bytes=None,
            sender_id=message.sender_id, recipient_id=recipient_id,
        )

    async def decide_photo_message(self, message_id: str, *, approve: bool) -> PhotoConsentResult:
        """Human-review decision (invoked by the Phase-5 admin panel)."""
        message = await self.chat.get_message(message_id)
        if message is None or message.content_type != "photo":
            raise DomainError("photo_no_longer_available")
        if message.status != "held_review":
            raise ValidationError("photo_not_in_review")
        conversation = await self.matching.get_conversation(message.conversation_id)
        recipient_id = self._other_id(conversation, message.sender_id) if conversation else message.sender_id
        if not approve:
            keys = [k for k in (message.object_key, message.blur_object_key) if k]
            message.status = "rejected"
            message.object_key = None
            message.blur_object_key = None
            await self.session.commit()
            for key in keys:
                await self.media.delete(key)
            return PhotoConsentResult(
                message=message, accept=False, ready_to_deliver=False, original_bytes=None,
                sender_id=message.sender_id, recipient_id=recipient_id,
            )
        if message.consent_status == "accepted":
            message.status = "delivered"
            await self.session.commit()
            return PhotoConsentResult(
                message=message, accept=True, ready_to_deliver=True,
                original_bytes=await self._load_media(message),
                sender_id=message.sender_id, recipient_id=recipient_id,
            )
        message.status = "held_consent"
        await self.session.commit()
        return PhotoConsentResult(
            message=message, accept=True, ready_to_deliver=False, original_bytes=None,
            sender_id=message.sender_id, recipient_id=recipient_id,
        )

    async def get_media_bytes(
        self, message_id: str, requester_id: str, *, blurred: bool = False
    ) -> bytes:
        message = await self.chat.get_message(message_id)
        if message is None:
            raise DomainError("photo_no_longer_available")
        await self._conversation_for_member(message.conversation_id, requester_id, require_active=False)
        return await self._load_media(message, blurred=blurred)

    async def get_blurred_photo_bytes(self, message_id: str) -> bytes | None:
        message = await self.chat.get_message(message_id)
        if message is None or not message.blur_object_key:
            return None
        return await self._load_media(message, blurred=True)

    async def get_message_media_for_review(self, message_id: str) -> bytes:
        """Original media bytes for an authorized admin review.

        Caller (AdminService) must check permissions and write the audit
        entry first; this accessor intentionally skips membership checks.
        """
        message = await self.chat.get_message(message_id)
        if message is None:
            raise DomainError("photo_no_longer_available")
        return await self._load_media(message)

    async def record_delivery(self, message_id: str, recipient_id: str, telegram_message_id: int) -> None:
        await self.chat.add_delivery(
            MessageDelivery(
                message_id=message_id, recipient_id=recipient_id, telegram_message_id=telegram_message_id
            )
        )
        await self.session.commit()

    # --- contact exchange ---------------------------------------------------------------
    async def request_contact_exchange(
        self, conversation_id: str, requester_id: str, raw_value: str
    ) -> ContactExchange:
        await self._conversation_for_member(conversation_id, requester_id)
        value = normalize_text(raw_value or "").lstrip("@").strip()
        if not _USERNAME_RE.match(value):
            raise ValidationError("contact_value_invalid")
        pending = await self.chat.get_pending_exchange(conversation_id)
        if pending is not None and _as_utc(pending.expires_at) and _as_utc(pending.expires_at) > datetime.now(UTC):  # type: ignore[arg-type]
            raise DomainError("contact_exchange_pending")
        cipher = await self._sender_cipher(requester_id)
        exchange = await self.chat.add_contact_exchange(
            ContactExchange(
                conversation_id=conversation_id,
                requested_by=requester_id,
                contact_value_enc=cipher.encrypt(value),
                status="pending",
                expires_at=datetime.now(UTC) + timedelta(hours=24),
            )
        )
        await self.session.commit()
        await self.session.refresh(exchange)
        return exchange

    async def respond_contact_exchange(
        self, exchange_id: str, responder_id: str, *, accept: bool
    ) -> ContactResult:
        exchange = await self.chat.get_contact_exchange(exchange_id)
        if exchange is None:
            raise DomainError("contact_exchange_not_found")
        await self._conversation_for_member(
            exchange.conversation_id, responder_id, require_active=False
        )
        if responder_id == exchange.requested_by:
            raise DomainError("contact_exchange_not_found")
        if exchange.status != "pending":
            raise ValidationError("contact_exchange_decided")
        expires = _as_utc(exchange.expires_at)
        if expires is not None and expires < datetime.now(UTC):
            exchange.status = "expired"
            await self.session.commit()
            raise ValidationError("contact_expired")
        if not accept:
            exchange.status = "declined"
            exchange.responded_at = datetime.now(UTC)
            await self.session.commit()
            return ContactResult(exchange=exchange, contact_value=None)
        exchange.status = "accepted"
        exchange.responded_at = datetime.now(UTC)
        cipher = await self._sender_cipher(exchange.requested_by)
        value = cipher.decrypt(exchange.contact_value_enc)
        await self.session.commit()
        return ContactResult(exchange=exchange, contact_value=value)

    # --- lifecycle / history / starters -----------------------------------------------------
    async def close_conversation(self, conversation_id: str, user_id: str):
        conversation = await self._conversation_for_member(
            conversation_id, user_id, require_active=False
        )
        if conversation.status == "active":
            conversation.status = "closed"
            conversation.closed_at = datetime.now(UTC)
            games = (
                await self.session.scalars(
                    select(GameSession).where(
                        GameSession.conversation_id == conversation_id,
                        GameSession.status.in_(["waiting", "playing"]),
                    )
                )
            ).all()
            for game in games:
                game.status = "cancelled"
                game.finished_at = datetime.now(UTC)
            pending = await self.chat.get_pending_exchange(conversation_id)
            if pending is not None:
                pending.status = "expired"
            await self.session.commit()
            await self.session.refresh(conversation)
        return conversation

    async def list_history(self, conversation_id: str, user_id: str, *, limit: int = 50) -> list[Message]:
        await self._conversation_for_member(conversation_id, user_id, require_active=False)
        rows = await self.chat.list_messages(conversation_id, limit=limit)
        return list(reversed(rows))

    async def get_starter_prompts(self, conversation_id: str, user_id: str) -> list[tuple[str, str | None]]:
        conversation = await self._conversation_for_member(conversation_id, user_id, require_active=False)
        other_id = self._other_id(conversation, user_id)
        mine = set(await self.users.list_interest_codes(user_id))
        theirs = set(await self.users.list_interest_codes(other_id))
        common = sorted(mine & theirs)
        prompts: list[tuple[str, str | None]] = []
        if common:
            prompts.append(("common_interest", common[0]))
        prompts.append(("generic_1", None))
        prompts.append(("generic_2", None))
        return prompts

    async def expire_pending_contact_exchanges(self, now: datetime | None = None) -> int:
        count = await self.chat.expire_pending_exchanges(now or datetime.now(UTC))
        await self.session.commit()
        return count

    async def close_idle_conversations(self, now: datetime | None = None) -> int:
        moment = now or datetime.now(UTC)
        cutoff = moment - timedelta(seconds=self.settings.conversation_idle_close_seconds)
        count = await self.chat.close_idle_conversations(cutoff)
        await self.session.commit()
        return count

    async def purge_ready_messages(self, now: datetime | None = None, *, limit: int = 100) -> int:
        """Delete message content/media 30 days after conversation close."""
        moment = now or datetime.now(UTC)
        cutoff = moment - timedelta(seconds=self.settings.message_body_ttl_seconds)
        messages = await self.chat.list_messages_for_purge(cutoff, limit=limit)
        keys: list[str] = []
        for message in messages:
            keys += [k for k in (message.object_key, message.blur_object_key) if k]
            message.object_key = None
            message.blur_object_key = None
            message.body_enc = None
            message.body_hash = None
            message.telegram_file_id_enc = None
            message.status = "purged"
        if messages:
            await self.session.commit()
            for key in keys:
                try:
                    await self.media.delete(key)
                except Exception:  # noqa: BLE001 - purge is best-effort per object
                    log.warning("media purge delete failed", extra={"fields": {"object_key": key}})
        return len(messages)
