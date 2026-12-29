"""Matching/discovery repository: likes, conversations, blocks,
impressions, outbox events and reports (Phase 3)."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from dating_bot.repositories.models import (
    AppUser,
    Block,
    Conversation,
    DiscoveryImpression,
    Like,
    OutboxEvent,
    Preference,
    Profile,
    ProfileInterest,
    ProfilePhoto,
    Report,
)


def canonical_pair(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a < b else (b, a)


class MatchingRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # --- likes -------------------------------------------------------------
    async def get_like(self, actor_id: str, target_id: str) -> Like | None:
        result = await self.session.scalars(
            select(Like).where(Like.actor_id == actor_id, Like.target_id == target_id)
        )
        return result.first()

    async def get_like_by_id(self, like_id: str) -> Like | None:
        return await self.session.get(Like, like_id)

    async def delete_like(self, like: Like) -> None:
        await self.session.delete(like)
        await self.session.flush()

    async def add_like(self, like: Like) -> Like:
        self.session.add(like)
        await self.session.flush()
        return like

    # --- conversations -------------------------------------------------------
    async def get_conversation_between(self, a: str, b: str) -> Conversation | None:
        lo, hi = canonical_pair(a, b)
        result = await self.session.scalars(
            select(Conversation).where(Conversation.user_a_id == lo, Conversation.user_b_id == hi)
        )
        return result.first()

    async def get_conversation(self, conversation_id: str) -> Conversation | None:
        return await self.session.get(Conversation, conversation_id)

    async def create_conversation(self, a: str, b: str) -> Conversation:
        lo, hi = canonical_pair(a, b)
        conversation = Conversation(user_a_id=lo, user_b_id=hi, status="active")
        self.session.add(conversation)
        await self.session.flush()
        return conversation

    async def list_conversations_for_user(self, user_id: str) -> list[Conversation]:
        result = await self.session.scalars(
            select(Conversation)
            .where(or_(Conversation.user_a_id == user_id, Conversation.user_b_id == user_id))
            .order_by(Conversation.last_activity_at.desc())
        )
        return list(result.all())

    # --- blocks ---------------------------------------------------------------
    async def is_blocked_between(self, a: str, b: str) -> bool:
        result = await self.session.scalars(
            select(Block.id).where(
                or_(
                    (Block.blocker_id == a) & (Block.blocked_id == b),
                    (Block.blocker_id == b) & (Block.blocked_id == a),
                )
            )
        )
        return result.first() is not None

    async def get_block(self, blocker_id: str, blocked_id: str) -> Block | None:
        result = await self.session.scalars(
            select(Block).where(Block.blocker_id == blocker_id, Block.blocked_id == blocked_id)
        )
        return result.first()

    async def add_block(self, block: Block) -> Block:
        self.session.add(block)
        await self.session.flush()
        return block

    # --- impressions ------------------------------------------------------------
    async def add_impression(self, viewer_id: str, viewed_id: str) -> DiscoveryImpression:
        impression = DiscoveryImpression(viewer_id=viewer_id, viewed_id=viewed_id)
        self.session.add(impression)
        await self.session.flush()
        return impression

    async def count_impressions_for(self, viewed_id: str) -> int:
        from sqlalchemy import func

        total = await self.session.scalar(
            select(func.count()).select_from(DiscoveryImpression).where(
                DiscoveryImpression.viewed_id == viewed_id
            )
        )
        return int(total or 0)

    # --- batched reads for the discovery hot path (Phase 8) ------------------
    # The Phase-3 loop issued up to 3 queries per shortlist candidate
    # (interests + photos + impression count); at a 500-row shortlist
    # that is ~1500 round trips per card. These batch variants keep the
    # semantics identical with one query each.
    async def list_interest_codes_for_users(
        self, user_ids: list[str]
    ) -> dict[str, tuple[str, ...]]:
        if not user_ids:
            return {}
        rows = (
            await self.session.execute(
                select(ProfileInterest.user_id, ProfileInterest.tag_code)
                .where(ProfileInterest.user_id.in_(user_ids))
                .order_by(ProfileInterest.user_id, ProfileInterest.tag_code)
            )
        ).all()
        grouped: dict[str, list[str]] = {}
        for user_id, tag_code in rows:
            grouped.setdefault(user_id, []).append(tag_code)
        return {uid: tuple(codes) for uid, codes in grouped.items()}

    async def list_approved_photos_for_users(
        self, user_ids: list[str]
    ) -> dict[str, list[ProfilePhoto]]:
        if not user_ids:
            return {}
        rows = (
            await self.session.scalars(
                select(ProfilePhoto)
                .where(
                    ProfilePhoto.user_id.in_(user_ids),
                    ProfilePhoto.status == "approved",
                )
                .order_by(ProfilePhoto.user_id, ProfilePhoto.created_at)
            )
        ).all()
        grouped: dict[str, list[ProfilePhoto]] = {}
        for photo in rows:
            grouped.setdefault(photo.user_id, []).append(photo)
        return grouped

    async def count_impressions_for_users(self, user_ids: list[str]) -> dict[str, int]:
        if not user_ids:
            return {}
        rows = (
            await self.session.execute(
                select(DiscoveryImpression.viewed_id, func.count())
                .where(DiscoveryImpression.viewed_id.in_(user_ids))
                .group_by(DiscoveryImpression.viewed_id)
            )
        ).all()
        return {viewed_id: int(total) for viewed_id, total in rows}

    async def purge_impressions_before(self, cutoff: datetime) -> int:
        result = await self.session.execute(
            delete(DiscoveryImpression).where(DiscoveryImpression.created_at < cutoff)
        )
        await self.session.flush()
        return int(result.rowcount or 0)

    # --- discovery candidate shortlist (SQL pre-filter) -------------------------
    async def list_candidate_profiles(
        self, viewer_id: str, *, since: datetime, limit: int
    ) -> list[tuple[Profile, AppUser, Preference | None]]:
        blocked_exists = select(Block).where(
            or_(
                (Block.blocker_id == viewer_id) & (Block.blocked_id == Profile.user_id),
                (Block.blocker_id == Profile.user_id) & (Block.blocked_id == viewer_id),
            )
        ).exists()
        liked_exists = select(Like).where(
            Like.actor_id == viewer_id, Like.target_id == Profile.user_id
        ).exists()
        recent_impression_exists = select(DiscoveryImpression).where(
            DiscoveryImpression.viewer_id == viewer_id,
            DiscoveryImpression.viewed_id == Profile.user_id,
            DiscoveryImpression.created_at >= since,
        ).exists()
        result = await self.session.execute(
            select(Profile, AppUser, Preference)
            .join(AppUser, AppUser.id == Profile.user_id)
            .outerjoin(Preference, Preference.user_id == Profile.user_id)
            .where(
                Profile.status == "active",
                AppUser.state == "active",
                Profile.user_id != viewer_id,
                ~blocked_exists,
                ~liked_exists,
                ~recent_impression_exists,
            )
            .order_by(AppUser.last_seen_at.desc().nulls_last(), AppUser.created_at.desc())
            .limit(limit)
        )
        return [(row[0], row[1], row[2]) for row in result.all()]

    # --- outbox -------------------------------------------------------------------
    async def add_outbox_event(self, event: OutboxEvent) -> OutboxEvent:
        self.session.add(event)
        await self.session.flush()
        return event

    async def list_pending_outbox_ids(
        self, *, limit: int = 20, recipient_user_id: str | None = None
    ) -> list[str]:
        query = (
            select(OutboxEvent.id)
            .where(OutboxEvent.status == "pending")
            .order_by(OutboxEvent.created_at)
            .limit(limit)
        )
        if recipient_user_id:
            query = query.where(OutboxEvent.recipient_user_id == recipient_user_id)
        result = await self.session.scalars(query)
        return list(result.all())

    async def get_outbox_event(self, event_id: str) -> OutboxEvent | None:
        return await self.session.get(OutboxEvent, event_id)

    async def claim_outbox_event(self, event_id: str) -> bool:
        """Atomically move pending -> processing; False if someone else took it."""
        result = await self.session.execute(
            update(OutboxEvent)
            .where(OutboxEvent.id == event_id, OutboxEvent.status == "pending")
            .values(status="processing")
        )
        await self.session.commit()
        return int(result.rowcount or 0) == 1

    async def mark_outbox_sent(self, event_id: str) -> None:
        result = await self.session.execute(
            update(OutboxEvent)
            .where(OutboxEvent.id == event_id)
            .values(status="sent", attempts=OutboxEvent.attempts + 1, sent_at=datetime.now(UTC))
        )
        await self.session.commit()
        _ = result

    async def record_outbox_failure(
        self, event_id: str, *, error_type: str, max_attempts: int = 5
    ) -> None:
        event = await self.get_outbox_event(event_id)
        if event is None:
            return
        event.attempts += 1
        event.last_error_type = error_type[:64]
        event.status = "failed" if event.attempts >= max_attempts else "pending"
        await self.session.commit()

    # --- reports --------------------------------------------------------------------
    async def add_report(self, report: Report) -> Report:
        self.session.add(report)
        await self.session.flush()
        return report

    async def count_reports_for_target(self, target_user_id: str, *, since=None) -> int:
        query = select(func.count()).select_from(Report).where(Report.target_user_id == target_user_id)
        if since is not None:
            query = query.where(Report.created_at >= since)
        return int(await self.session.scalar(query) or 0)

    async def get_recent_duplicate_report(self, reporter_id: str, target_user_id: str, reason_code: str, *, since) -> Report | None:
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

    async def list_reports_for_target(self, target_user_id: str) -> list[Report]:
        result = await self.session.scalars(
            select(Report)
            .where(Report.target_user_id == target_user_id)
            .order_by(Report.created_at.desc())
        )
        return list(result.all())
