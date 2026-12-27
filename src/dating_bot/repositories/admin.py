"""Admin/moderation repository (Phase 5): admins, audit log, report
queue, moderation actions, appeals, broadcasts and review queues."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from dating_bot.infrastructure.config import Settings
from dating_bot.repositories.models import (
    AdminAuditLog,
    AdminUser,
    Appeal,
    AppUser,
    Broadcast,
    Conversation,
    GameSession,
    Message,
    ModerationAction,
    PhotoVerification,
    Profile,
    ProfilePhoto,
    Report,
)
from dating_bot.repositories.users import UserRepository


class AdminRepository:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.users = UserRepository(session, settings)

    # --- admins ---------------------------------------------------------------
    async def get_admin_by_user_id(self, user_id: str) -> AdminUser | None:
        result = await self.session.scalars(select(AdminUser).where(AdminUser.user_id == user_id))
        return result.first()

    async def get_admin_by_telegram_id(self, telegram_id: int) -> AdminUser | None:
        user = await self.users.get_user_by_telegram_id(telegram_id)
        if user is None:
            return None
        return await self.get_admin_by_user_id(user.id)

    async def get_admin(self, admin_id: str) -> AdminUser | None:
        return await self.session.get(AdminUser, admin_id)

    async def add_admin(self, admin: AdminUser) -> AdminUser:
        self.session.add(admin)
        await self.session.flush()
        return admin

    async def list_admins(self) -> list[AdminUser]:
        result = await self.session.scalars(select(AdminUser).order_by(AdminUser.created_at))
        return list(result.all())

    async def count_active_owners(self) -> int:
        total = await self.session.scalar(
            select(func.count())
            .select_from(AdminUser)
            .where(AdminUser.role == "owner", AdminUser.is_active.is_(True))
        )
        return int(total or 0)

    async def admin_user_ids(self) -> set[str]:
        result = await self.session.scalars(select(AdminUser.user_id))
        return set(result.all())

    # --- audit ------------------------------------------------------------------
    async def add_audit(self, entry: AdminAuditLog) -> AdminAuditLog:
        self.session.add(entry)
        await self.session.flush()
        return entry

    async def list_audit(self, *, limit: int = 20) -> list[AdminAuditLog]:
        result = await self.session.scalars(
            select(AdminAuditLog).order_by(AdminAuditLog.created_at.desc()).limit(limit)
        )
        return list(result.all())

    async def count_audit_since(
        self, *, actor_user_id: str | None, action_in: list[str] | None, since: datetime
    ) -> int:
        query = (
            select(func.count())
            .select_from(AdminAuditLog)
            .where(AdminAuditLog.created_at >= since)
        )
        if actor_user_id:
            query = query.where(AdminAuditLog.actor_user_id == actor_user_id)
        if action_in:
            query = query.where(AdminAuditLog.action.in_(action_in))
        return int(await self.session.scalar(query) or 0)

    async def has_recent_audit(self, *, actor_user_id: str, action: str, since: datetime) -> bool:
        row = (
            await self.session.scalars(
                select(AdminAuditLog.id).where(
                    AdminAuditLog.actor_user_id == actor_user_id,
                    AdminAuditLog.action == action,
                    AdminAuditLog.created_at >= since,
                )
            )
        ).first()
        return row is not None

    # --- report queue -------------------------------------------------------------
    async def get_report(self, report_id: str) -> Report | None:
        return await self.session.get(Report, report_id)

    async def list_report_queue(
        self, *, statuses: list[str] | None = None, limit: int = 20, offset: int = 0
    ) -> list[Report]:
        query = select(Report)
        if statuses:
            query = query.where(Report.status.in_(statuses))
        result = await self.session.scalars(
            query.order_by(Report.risk_score.desc(), Report.created_at.asc()).limit(limit).offset(offset)
        )
        return list(result.all())

    async def count_reports_for_target(self, target_user_id: str, *, since: datetime | None = None) -> int:
        query = (
            select(func.count())
            .select_from(Report)
            .where(Report.target_user_id == target_user_id)
        )
        if since is not None:
            query = query.where(Report.created_at >= since)
        return int(await self.session.scalar(query) or 0)

    async def get_recent_duplicate_report(
        self, reporter_id: str, target_user_id: str, reason_code: str, *, since: datetime
    ) -> Report | None:
        result = await self.session.scalars(
            select(Report)
            .where(
                Report.reporter_id == reporter_id,
                Report.target_user_id == target_user_id,
                Report.reason_code == reason_code,
                Report.created_at >= since,
                Report.status.in_(["new", "investigating"]),
            )
            .order_by(Report.created_at.desc())
        )
        return result.first()

    async def max_flagged_risk_for_user(self, user_id: str, *, since: datetime) -> int:
        value = await self.session.scalar(
            select(func.max(Message.risk_score)).where(
                Message.sender_id == user_id, Message.created_at >= since
            )
        )
        return int(value or 0)

    async def count_flagged_messages_since(self, *, since: datetime) -> int:
        total = await self.session.scalar(
            select(func.count())
            .select_from(Message)
            .where(Message.created_at >= since, Message.safety_action.in_(["blocked", "warned"]))
        )
        return int(total or 0)

    # --- moderation actions ---------------------------------------------------------
    async def add_action(self, action_record: ModerationAction) -> ModerationAction:
        self.session.add(action_record)
        await self.session.flush()
        return action_record

    async def list_actions_for_target(self, target_user_id: str, *, limit: int = 20) -> list[ModerationAction]:
        result = await self.session.scalars(
            select(ModerationAction)
            .where(ModerationAction.target_user_id == target_user_id)
            .order_by(ModerationAction.created_at.desc())
            .limit(limit)
        )
        return list(result.all())

    async def latest_action_for_user(self, user_id: str) -> ModerationAction | None:
        result = await self.session.scalars(
            select(ModerationAction)
            .where(ModerationAction.target_user_id == user_id)
            .order_by(ModerationAction.created_at.desc())
        )
        return result.first()

    async def list_expired_suspensions(self, now: datetime) -> list[ModerationAction]:
        result = await self.session.scalars(
            select(ModerationAction)
            .where(
                ModerationAction.action == "suspend",
                ModerationAction.expires_at.is_not(None),
                ModerationAction.expires_at <= now,
            )
            .order_by(ModerationAction.expires_at)
        )
        return list(result.all())

    # --- appeals ----------------------------------------------------------------------
    async def add_appeal(self, appeal: Appeal) -> Appeal:
        self.session.add(appeal)
        await self.session.flush()
        return appeal

    async def get_appeal(self, appeal_id: str) -> Appeal | None:
        return await self.session.get(Appeal, appeal_id)

    async def list_appeals(self, *, status: str | None = "pending", limit: int = 20) -> list[Appeal]:
        query = select(Appeal)
        if status:
            query = query.where(Appeal.status == status)
        result = await self.session.scalars(
            query.order_by(Appeal.created_at.asc()).limit(limit)
        )
        return list(result.all())

    async def has_pending_appeal(self, user_id: str) -> bool:
        row = (
            await self.session.scalars(
                select(Appeal.id).where(Appeal.user_id == user_id, Appeal.status == "pending")
            )
        ).first()
        return row is not None

    # --- broadcasts ---------------------------------------------------------------------
    async def add_broadcast(self, broadcast: Broadcast) -> Broadcast:
        self.session.add(broadcast)
        await self.session.flush()
        return broadcast

    async def get_broadcast(self, broadcast_id: str) -> Broadcast | None:
        return await self.session.get(Broadcast, broadcast_id)

    async def get_next_broadcast(self) -> Broadcast | None:
        result = await self.session.scalars(
            select(Broadcast)
            .where(Broadcast.status.in_(["pending", "sending"]))
            .order_by(Broadcast.created_at.asc())
        )
        return result.first()

    async def list_active_recipient_ids(self, *, exclude_user_ids: set[str]) -> list[str]:
        result = await self.session.scalars(
            select(Profile.user_id)
            .join(AppUser, AppUser.id == Profile.user_id)
            .where(Profile.status == "active", AppUser.state == "active")
            .order_by(Profile.created_at)
        )
        return [uid for uid in result.all() if uid not in exclude_user_ids]

    # --- review queues --------------------------------------------------------------------
    async def list_pending_profile_photos(self, *, limit: int = 20) -> list[ProfilePhoto]:
        result = await self.session.scalars(
            select(ProfilePhoto)
            .where(ProfilePhoto.status == "pending")
            .order_by(ProfilePhoto.created_at.asc())
            .limit(limit)
        )
        return list(result.all())

    async def list_pending_verifications(self, *, limit: int = 20) -> list[PhotoVerification]:
        result = await self.session.scalars(
            select(PhotoVerification)
            .where(PhotoVerification.status == "pending", PhotoVerification.object_key.is_not(None))
            .order_by(PhotoVerification.created_at.asc())
            .limit(limit)
        )
        return list(result.all())

    async def list_held_review_messages(self, *, limit: int = 20) -> list[Message]:
        result = await self.session.scalars(
            select(Message)
            .where(Message.status == "held_review")
            .order_by(Message.created_at.asc())
            .limit(limit)
        )
        return list(result.all())

    async def list_text_messages_for_search(self, *, offset: int = 0, limit: int = 200) -> list[Message]:
        result = await self.session.scalars(
            select(Message)
            .where(Message.body_enc.is_not(None), Message.status != "purged")
            .order_by(Message.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(result.all())

    # --- stats -----------------------------------------------------------------------------
    async def stats(self, since_24h: datetime) -> dict[str, int]:
        users_by_state = (
            await self.session.execute(
                select(AppUser.state, func.count()).group_by(AppUser.state)
            )
        ).all()
        by_state = {str(state): int(count) for state, count in users_by_state}
        active_profiles = await self.session.scalar(
            select(func.count()).select_from(Profile).where(Profile.status == "active")
        )
        new_reports = await self.session.scalar(
            select(func.count()).select_from(Report).where(Report.status == "new")
        )
        pending_appeals = await self.session.scalar(
            select(func.count()).select_from(Appeal).where(Appeal.status == "pending")
        )
        pending_photos = await self.session.scalar(
            select(func.count()).select_from(ProfilePhoto).where(ProfilePhoto.status == "pending")
        )
        held_photos = await self.session.scalar(
            select(func.count()).select_from(Message).where(Message.status == "held_review")
        )
        active_conversations = await self.session.scalar(
            select(func.count())
            .select_from(Conversation)
            .where(Conversation.status == "active")
        )
        flagged_24h = await self.count_flagged_messages_since(since=since_24h)
        audit_24h = await self.count_audit_since(actor_user_id=None, action_in=None, since=since_24h)
        return {
            "total_users": sum(by_state.values()),
            "active_users": by_state.get("active", 0),
            "suspended_users": by_state.get("suspended", 0),
            "banned_users": by_state.get("banned", 0),
            "active_profiles": int(active_profiles or 0),
            "new_reports": int(new_reports or 0),
            "pending_appeals": int(pending_appeals or 0),
            "pending_photos": int(pending_photos or 0) + int(held_photos or 0),
            "active_conversations": int(active_conversations or 0),
            "flagged_messages_24h": flagged_24h,
            "audit_actions_24h": audit_24h,
        }

    # --- lifecycle helpers ----------------------------------------------------------------------
    async def close_user_conversations_and_games(self, user_id: str) -> None:
        now = datetime.now(UTC)
        await self.session.execute(
            update(Conversation)
            .where(
                Conversation.status == "active",
                (Conversation.user_a_id == user_id) | (Conversation.user_b_id == user_id),
            )
            .values(status="closed", closed_at=now)
        )
        await self.session.execute(
            update(GameSession)
            .where(
                GameSession.status.in_(["waiting", "playing"]),
                GameSession.host_user_id == user_id,
            )
            .values(status="cancelled", finished_at=now)
        )
        await self.session.flush()

    async def purge_report_evidence_before(self, cutoff: datetime) -> int:
        result = await self.session.execute(
            update(Report)
            .where(
                Report.decided_at.is_not(None),
                Report.decided_at < cutoff,
                (Report.details_enc.is_not(None)) | (Report.resolution_note_enc.is_not(None)),
            )
            .values(details_enc=None, resolution_note_enc=None)
        )
        await self.session.flush()
        return int(result.rowcount or 0)

    async def search_users_by_nickname(self, nickname_query: str, *, limit: int = 10) -> list[Profile]:
        result = await self.session.scalars(
            select(Profile)
            .where(Profile.nickname.contains(nickname_query))
            .order_by(Profile.created_at)
            .limit(limit)
        )
        return list(result.all())
