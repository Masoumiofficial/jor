"""Moderation workflow (Phase 5): prioritized report queue, warn /
suspend / ban with audit, appeals, human photo review queues."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from dating_bot.domain.enums import ProfileStatus, UserState
from dating_bot.domain.errors import DomainError, ValidationError
from dating_bot.infrastructure.config import Settings
from dating_bot.infrastructure.storage import ObjectStorage
from dating_bot.repositories.admin import AdminRepository
from dating_bot.repositories.chat import ChatRepository
from dating_bot.repositories.models import (
    Appeal,
    Message,
    ModerationAction,
    PhotoVerification,
    ProfilePhoto,
    Report,
)
from dating_bot.repositories.users import UserRepository
from dating_bot.services.admin_service import ROLE_OWNER, AdminContext, AdminService
from dating_bot.services.chat_service import ChatService
from dating_bot.services.photo_service import PhotoService
from dating_bot.shared.persian import normalize_text

log = logging.getLogger(__name__)

DECISIONS = {"dismissed", "no_action", "warned", "suspended", "banned"}
ACTION_FOR_DECISION = {"warned": "warn", "suspended": "suspend", "banned": "ban"}


@dataclass(frozen=True)
class ReportView:
    report: Report
    target_nickname: str
    reporter_nickname: str
    priority_score: int
    prior_reports_24h: int
    target_flagged_risk_7d: int


@dataclass(frozen=True)
class AppealView:
    appeal: Appeal
    appellant_nickname: str
    reason_text: str | None


class ModerationService:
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
        self.chat = ChatRepository(session)
        self.admin_service = AdminService(session, settings, media_storage, photos_storage, evidence_storage)

    # --- helpers --------------------------------------------------------------------
    async def _nickname(self, user_id: str) -> str:
        profile = await self.users.get_profile(user_id)
        return (profile.nickname if profile and profile.nickname else "") or "—"

    async def _audit(self, ctx: AdminContext | None, action: str, **kwargs) -> None:
        await self.admin_service.audit(ctx, action, **kwargs)

    async def _encrypt_for_admin(self, ctx: AdminContext, text: str) -> str:
        cipher = await self.users.user_cipher(ctx.user_id)
        return cipher.encrypt(text)

    async def _decrypt_for_owner(self, owner_user_id: str, token: str | None) -> str | None:
        if not token:
            return None
        try:
            cipher = await self.users.user_cipher(owner_user_id)
            return cipher.decrypt(token)
        except Exception:  # noqa: BLE001
            return None

    async def _check_target_not_protected_admin(self, ctx: AdminContext, target_user_id: str) -> None:
        target_admin = await self.admins.get_admin_by_user_id(target_user_id)
        if target_admin is None or not target_admin.is_active:
            return
        if target_admin.role == ROLE_OWNER or ctx.role != ROLE_OWNER:
            raise ValidationError("admin_target_protected")

    # --- report queue -------------------------------------------------------------------
    async def list_queue(self, ctx: AdminContext, *, limit: int = 20, offset: int = 0) -> list[ReportView]:
        self.admin_service.require(ctx, "reports.view")
        reports = await self.admins.list_report_queue(
            statuses=["new", "investigating"], limit=limit, offset=offset
        )
        now = datetime.now(UTC)
        views: list[ReportView] = []
        for report in reports:
            prior = await self.admins.count_reports_for_target(
                report.target_user_id, since=now - timedelta(hours=24)
            )
            flagged = await self.admins.max_flagged_risk_for_user(
                report.target_user_id, since=now - timedelta(days=7)
            )
            priority = int(report.risk_score or 0) + min(prior * 3, 15) + flagged // 2
            views.append(
                ReportView(
                    report=report,
                    target_nickname=await self._nickname(report.target_user_id),
                    reporter_nickname=await self._nickname(report.reporter_id),
                    priority_score=priority,
                    prior_reports_24h=prior,
                    target_flagged_risk_7d=flagged,
                )
            )
        views.sort(key=lambda v: (-v.priority_score, v.report.created_at))
        return views

    async def get_report(self, ctx: AdminContext, report_id: str) -> ReportView:
        self.admin_service.require(ctx, "reports.view")
        report = await self.admins.get_report(report_id)
        if report is None:
            raise DomainError("report_not_found")
        now = datetime.now(UTC)
        prior = await self.admins.count_reports_for_target(
            report.target_user_id, since=now - timedelta(hours=24)
        )
        flagged = await self.admins.max_flagged_risk_for_user(
            report.target_user_id, since=now - timedelta(days=7)
        )
        priority = int(report.risk_score or 0) + min(prior * 3, 15) + flagged // 2
        return ReportView(
            report=report,
            target_nickname=await self._nickname(report.target_user_id),
            reporter_nickname=await self._nickname(report.reporter_id),
            priority_score=priority,
            prior_reports_24h=prior,
            target_flagged_risk_7d=flagged,
        )

    async def report_details_text(self, ctx: AdminContext, report: Report) -> str | None:
        self.admin_service.require(ctx, "reports.view")
        return await self._decrypt_for_owner(report.reporter_id, report.details_enc)

    async def decide_report(
        self, ctx: AdminContext, report_id: str, decision: str, reason: str
    ) -> tuple[Report, ModerationAction | None]:
        self.admin_service.require(ctx, "reports.decide")
        if decision not in DECISIONS:
            raise ValidationError("report_decision_invalid")
        clean_reason = normalize_text(reason or "")
        if len(clean_reason) < 3:
            raise ValidationError("admin_reason_required")
        report = await self.admins.get_report(report_id)
        if report is None:
            raise DomainError("report_not_found")
        if report.status in ("actioned", "dismissed"):
            raise ValidationError("report_already_decided")
        action_record: ModerationAction | None = None
        mapped = ACTION_FOR_DECISION.get(decision)
        if mapped is not None:
            action_record = await self.act(
                ctx,
                report.target_user_id,
                mapped,
                clean_reason,
                report_id=report.id,
            )
        report.status = "dismissed" if decision == "dismissed" else "actioned"
        report.decision_code = decision
        report.decided_by_admin_id = ctx.admin_id
        report.decided_at = datetime.now(UTC)
        report.assigned_admin_id = ctx.admin_id
        report.resolution_note_enc = await self._encrypt_for_admin(ctx, clean_reason)
        await self._audit(
            ctx,
            "report_decide",
            target_type="report",
            target_id=report.id,
            reason=clean_reason[:300],
            details={"decision": decision},
        )
        await self.session.commit()
        await self.session.refresh(report)
        return report, action_record

    # --- user actions -----------------------------------------------------------------------
    async def act(
        self,
        ctx: AdminContext,
        target_user_id: str,
        action: str,
        reason: str,
        *,
        report_id: str | None = None,
        duration_hours: int | None = None,
    ) -> ModerationAction:
        self.admin_service.require(ctx, "users.act")
        if action not in ("warn", "suspend", "ban", "unsuspend", "unban"):
            raise ValidationError("moderation_action_invalid")
        if target_user_id == ctx.user_id:
            raise ValidationError("admin_target_protected")
        clean_reason = normalize_text(reason or "")
        if len(clean_reason) < 3:
            raise ValidationError("admin_reason_required")
        await self._check_target_not_protected_admin(ctx, target_user_id)
        if action == "ban":
            await self.admin_service.require_totp(ctx)
        user = await self.users.get_user(target_user_id)
        if user is None:
            raise ValidationError("target_unavailable")
        profile = await self.users.get_profile(target_user_id)
        expires_at = None
        if action == "warn":
            pass
        elif action == "suspend":
            user.state = UserState.SUSPENDED.value
            if profile is not None:
                profile.status = ProfileStatus.SUSPENDED.value
            if duration_hours:
                expires_at = datetime.now(UTC) + timedelta(hours=duration_hours)
            await self.admins.close_user_conversations_and_games(target_user_id)
        elif action == "ban":
            user.state = UserState.BANNED.value
            if profile is not None:
                profile.status = ProfileStatus.SUSPENDED.value
            await self.admins.close_user_conversations_and_games(target_user_id)
        else:  # unsuspend / unban
            user.state = UserState.ACTIVE.value
            if profile is not None and profile.status == ProfileStatus.SUSPENDED.value:
                profile.status = ProfileStatus.ACTIVE.value
        record = await self.admins.add_action(
            ModerationAction(
                target_user_id=target_user_id,
                report_id=report_id,
                admin_id=ctx.admin_id,
                action=action,
                reason_enc=await self._encrypt_for_admin(ctx, clean_reason),
                expires_at=expires_at,
            )
        )
        await self._audit(
            ctx,
            f"user_{action}",
            target_type="user",
            target_id=target_user_id,
            reason=clean_reason[:300],
            details={"report_id": report_id} if report_id else {},
        )
        await self.session.commit()
        await self.session.refresh(record)
        return record

    async def lift_expired_suspensions(self, now: datetime | None = None) -> int:
        moment = now or datetime.now(UTC)
        expired = await self.admins.list_expired_suspensions(moment)
        lifted = 0
        for action_record in expired:
            user = await self.users.get_user(action_record.target_user_id)
            if user is None or user.state != UserState.SUSPENDED.value:
                continue
            latest = await self.admins.latest_action_for_user(user.id)
            if latest is not None and latest.id != action_record.id:
                continue
            user.state = UserState.ACTIVE.value
            profile = await self.users.get_profile(user.id)
            if profile is not None and profile.status == ProfileStatus.SUSPENDED.value:
                profile.status = ProfileStatus.ACTIVE.value
            await self.admins.add_action(
                ModerationAction(
                    target_user_id=user.id,
                    action="unsuspend",
                    admin_id=None,
                    report_id=action_record.report_id,
                )
            )
            await self.admin_service.audit(
                None, "user_unsuspend", target_type="user", target_id=user.id,
                details={"reason": "expired_suspension"},
            )
            lifted += 1
        if lifted:
            await self.session.commit()
        return lifted

    # --- appeals -----------------------------------------------------------------------------------
    async def create_appeal(self, user_id: str, reason_text: str) -> Appeal:
        clean = normalize_text(reason_text or "")
        if len(clean) < 10:
            raise ValidationError("appeal_reason_invalid")
        if len(clean) > 1000:
            raise ValidationError("appeal_reason_too_long")
        if await self.admins.has_pending_appeal(user_id):
            raise DomainError("appeal_already_pending")
        latest = await self.admins.latest_action_for_user(user_id)
        cipher = await self.users.user_cipher(user_id)
        appeal = await self.admins.add_appeal(
            Appeal(
                user_id=user_id,
                moderation_action_id=latest.id if latest else None,
                report_id=latest.report_id if latest else None,
                reason_enc=cipher.encrypt(clean),
            )
        )
        await self.session.commit()
        await self.session.refresh(appeal)
        return appeal

    async def list_appeals(self, ctx: AdminContext, *, limit: int = 20) -> list[AppealView]:
        self.admin_service.require(ctx, "appeals.decide")
        rows = await self.admins.list_appeals(status="pending", limit=limit)
        views: list[AppealView] = []
        for appeal in rows:
            views.append(
                AppealView(
                    appeal=appeal,
                    appellant_nickname=await self._nickname(appeal.user_id),
                    reason_text=await self._decrypt_for_owner(appeal.user_id, appeal.reason_enc),
                )
            )
        return views

    async def decide_appeal(
        self, ctx: AdminContext, appeal_id: str, *, accept: bool, note: str | None = None
    ) -> Appeal:
        self.admin_service.require(ctx, "appeals.decide")
        appeal = await self.admins.get_appeal(appeal_id)
        if appeal is None:
            raise DomainError("appeal_not_found")
        if appeal.status != "pending":
            raise ValidationError("appeal_already_decided")
        if accept:
            user = await self.users.get_user(appeal.user_id)
            if user is not None and user.state in (
                UserState.SUSPENDED.value,
                UserState.BANNED.value,
            ):
                user.state = UserState.ACTIVE.value
                profile = await self.users.get_profile(user.id)
                if profile is not None and profile.status == ProfileStatus.SUSPENDED.value:
                    profile.status = ProfileStatus.ACTIVE.value
                linked = await self.admins.latest_action_for_user(user.id)
                await self.admins.add_action(
                    ModerationAction(
                        target_user_id=user.id,
                        report_id=appeal.report_id,
                        admin_id=ctx.admin_id,
                        action="unban" if linked and linked.action == "ban" else "unsuspend",
                        reason_enc=await self._encrypt_for_admin(ctx, note or "appeal accepted")
                        if note
                        else None,
                    )
                )
        appeal.status = "accepted" if accept else "rejected"
        appeal.decided_by_admin_id = ctx.admin_id
        appeal.decided_at = datetime.now(UTC)
        await self._audit(
            ctx,
            "appeal_decide",
            target_type="appeal",
            target_id=appeal.id,
            details={"accepted": accept},
        )
        await self.session.commit()
        await self.session.refresh(appeal)
        return appeal

    # --- photo review queues ---------------------------------------------------------------------------
    def _photo_service(self) -> PhotoService:
        if self.photos is None or self.evidence is None:
            raise DomainError("admin_forbidden")
        return PhotoService(self.session, self.settings, self.photos, self.evidence)

    def _chat_service(self) -> ChatService:
        if self.media is None:
            raise DomainError("admin_forbidden")
        return ChatService(self.session, self.settings, self.media)

    async def pending_profile_photos(self, ctx: AdminContext, *, limit: int = 20) -> list[ProfilePhoto]:
        self.admin_service.require(ctx, "photos.review")
        return await self.admins.list_pending_profile_photos(limit=limit)

    async def decide_profile_photo(self, ctx: AdminContext, photo_id: str, *, approve: bool) -> ProfilePhoto | None:
        self.admin_service.require(ctx, "photos.review")
        photo = await self._photo_service().decide_profile_photo(photo_id, approve=approve)
        await self._audit(
            ctx,
            "photo_decide",
            target_type="profile_photo",
            target_id=photo_id,
            details={"approved": approve},
        )
        await self.session.commit()
        return photo

    async def pending_verifications(self, ctx: AdminContext, *, limit: int = 20) -> list[PhotoVerification]:
        self.admin_service.require(ctx, "photos.review")
        return await self.admins.list_pending_verifications(limit=limit)

    async def decide_verification(self, ctx: AdminContext, attempt_id: str, *, approve: bool) -> PhotoVerification:
        self.admin_service.require(ctx, "photos.review")
        attempt = await self._photo_service().decide_verification(attempt_id, approve=approve)
        await self._audit(
            ctx,
            "photo_decide",
            target_type="verification",
            target_id=attempt_id,
            details={"approved": approve},
        )
        await self.session.commit()
        return attempt

    async def pending_chat_photos(self, ctx: AdminContext, *, limit: int = 20) -> list[Message]:
        self.admin_service.require(ctx, "photos.review")
        return await self.admins.list_held_review_messages(limit=limit)

    async def decide_chat_photo(self, ctx: AdminContext, message_id: str, *, approve: bool):
        self.admin_service.require(ctx, "photos.review")
        result = await self._chat_service().decide_photo_message(message_id, approve=approve)
        await self._audit(
            ctx,
            "photo_decide",
            target_type="chat_photo",
            target_id=message_id,
            details={"approved": approve},
        )
        await self.session.commit()
        return result

    # --- lifecycle ------------------------------------------------------------------------------------------------
    async def purge_report_evidence(self, now: datetime | None = None) -> int:
        moment = now or datetime.now(UTC)
        cutoff = moment - timedelta(seconds=self.settings.report_evidence_ttl_seconds)
        count = await self.admins.purge_report_evidence_before(cutoff)
        if count:
            await self.session.commit()
        return count
