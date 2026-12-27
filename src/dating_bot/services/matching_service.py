"""Likes, mutual matches, blocks and reports (Phase 3).

Invariants enforced here, in the service layer (never only in the UI):
- a conversation exists only after a like in both directions,
- a one-sided like is invisible to its target,
- an intro message attached to a like is stored encrypted and delivered
  (via the outbox) only when the like becomes a match,
- a block hides both users from each other everywhere and closes any
  conversation between them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dating_bot.domain.errors import DomainError, ValidationError
from dating_bot.domain.validation import validate_intro_message
from dating_bot.infrastructure.config import Settings
from dating_bot.repositories.discovery import MatchingRepository
from dating_bot.repositories.models import Block, Conversation, Like, OutboxEvent, Report
from dating_bot.repositories.payments import PaymentRepository
from dating_bot.repositories.users import UserRepository
from dating_bot.shared.persian import normalize_text

REPORT_REASONS = {"spam", "scam", "harassment", "sexual", "threat", "underage", "fake_profile", "other"}

# Phase-5 queue priority base scores (deterministic, explainable).
REPORT_RISK_BASE = {
    "underage": 100,
    "threat": 90,
    "sexual": 80,
    "scam": 75,
    "harassment": 60,
    "fake_profile": 45,
    "other": 40,
    "spam": 35,
}


@dataclass(frozen=True)
class LikeResult:
    like: Like
    match_created: bool
    conversation: Conversation | None


class MatchingService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.users = UserRepository(session, settings)
        self.matching = MatchingRepository(session)
        self.payments = PaymentRepository(session)

    async def _validate_pair(self, actor_id: str, target_id: str) -> None:
        if actor_id == target_id:
            raise ValidationError("invalid_target")
        actor_profile = await self.users.get_profile(actor_id)
        if actor_profile is None or actor_profile.status != "active":
            raise DomainError("profile_not_active")
        target_profile = await self.users.get_profile(target_id)
        if target_profile is None or target_profile.status != "active":
            raise ValidationError("target_unavailable")
        if await self.matching.is_blocked_between(actor_id, target_id):
            raise DomainError("blocked_interaction")

    async def create_like(
        self,
        actor_id: str,
        target_id: str,
        *,
        kind: str = "like",
        intro_message: str | None = None,
    ) -> LikeResult:
        if kind not in ("like", "like_with_message"):
            raise ValidationError("like_kind_invalid")
        intro_text: str | None = None
        if kind == "like_with_message":
            intro_text = validate_intro_message(
                intro_message or "", max_length=self.settings.intro_message_max_length
            )
        await self._validate_pair(actor_id, target_id)
        recent_likes = await self.session.scalar(
            select(func.count())
            .select_from(Like)
            .where(Like.actor_id == actor_id, Like.created_at >= datetime.now(UTC) - timedelta(minutes=1))
        )
        if int(recent_likes or 0) >= self.settings.like_rate_limit_per_minute:
            raise DomainError("rate_limited")

        existing = await self.matching.get_like(actor_id, target_id)
        if existing is None:
            await self._enforce_daily_like_quota(actor_id)
            intro_enc = None
            if intro_text is not None:
                cipher = await self.users.user_cipher(actor_id)
                intro_enc = cipher.encrypt(intro_text)
            existing = await self.matching.add_like(
                Like(actor_id=actor_id, target_id=target_id, kind=kind, intro_message_enc=intro_enc)
            )

        reciprocal = await self.matching.get_like(target_id, actor_id)
        conversation = await self.matching.get_conversation_between(actor_id, target_id)
        match_created = False
        if reciprocal is not None and conversation is None:
            conversation = await self._create_match(existing, reciprocal)
            match_created = True
        # An existing conversation (even a closed one) is never reopened or
        # re-notified by a duplicate like; blocking is rejected above.

        await self.session.commit()
        await self.session.refresh(existing)
        if conversation is not None:
            await self.session.refresh(conversation)
        return LikeResult(like=existing, match_created=match_created, conversation=conversation)

    async def _enforce_daily_like_quota(self, actor_id: str) -> None:
        """Daily like cap (Phase 6): premium raises the cap; beyond it a
        like-credit is consumed; with neither, the like is refused.
        The per-minute burst limit above still applies to everyone."""
        limit = await self.payments.active_until(actor_id, "premium", datetime.now(UTC))
        cap = (
            int(self.settings.premium_daily_like_limit)
            if limit is not None
            else int(self.settings.free_daily_like_limit)
        )
        since = datetime.now(UTC) - timedelta(hours=24)
        count = await self.session.scalar(
            select(func.count())
            .select_from(Like)
            .where(Like.actor_id == actor_id, Like.created_at >= since)
        )
        if int(count or 0) < cap:
            return
        if not await self.payments.consume_like_credit(actor_id):
            raise DomainError("daily_like_limit_reached")

    async def undo_like(self, actor_id: str, target_id: str) -> None:
        """Premium feature: withdraw a one-sided like before it matches."""
        like = await self.matching.get_like(actor_id, target_id)
        if like is None:
            raise DomainError("like_not_found")
        if await self.matching.get_conversation_between(actor_id, target_id) is not None:
            raise DomainError("like_undo_unavailable")
        now = datetime.now(UTC)
        if not await self.payments.has_active_kind(actor_id, "premium", now):
            raise DomainError("entitlement_required")
        created = like.created_at
        if created is not None and created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        if created is not None and created < now - timedelta(hours=self.settings.undo_like_window_hours):
            raise DomainError("like_undo_expired")
        await self.matching.delete_like(like)
        await self.session.commit()

    async def _create_match(self, like_a: Like, like_b: Like) -> Conversation:
        conversation = await self.matching.create_conversation(like_a.actor_id, like_b.actor_id)
        for recipient_like, other_like in ((like_a, like_b), (like_b, like_a)):
            intro_like = other_like if other_like.intro_message_enc else None
            payload = {
                "other_user_id": other_like.actor_id,
                "intro_sender_id": intro_like.actor_id if intro_like else None,
                "intro_like_id": intro_like.id if intro_like else None,
            }
            await self.matching.add_outbox_event(
                OutboxEvent(
                    event_type="match_created",
                    aggregate_id=conversation.id,
                    recipient_user_id=recipient_like.actor_id,
                    payload=payload,
                    status="pending",
                )
            )
        return conversation

    async def block_user(self, blocker_id: str, blocked_id: str) -> Block:
        if blocker_id == blocked_id:
            raise ValidationError("invalid_target")
        target_profile = await self.users.get_profile(blocked_id)
        if target_profile is None:
            raise ValidationError("target_unavailable")
        existing = await self.matching.get_block(blocker_id, blocked_id)
        if existing is not None:
            return existing
        block = await self.matching.add_block(Block(blocker_id=blocker_id, blocked_id=blocked_id))
        conversation = await self.matching.get_conversation_between(blocker_id, blocked_id)
        if conversation is not None and conversation.status == "active":
            conversation.status = "blocked"
            conversation.closed_at = datetime.now(UTC)
        await self.session.commit()
        await self.session.refresh(block)
        return block

    async def list_conversations(self, user_id: str) -> list[Conversation]:
        conversations = await self.matching.list_conversations_for_user(user_id)
        return [c for c in conversations if c.status == "active"]

    async def get_conversation_for_user(self, conversation_id: str, user_id: str) -> Conversation:
        conversation = await self.matching.get_conversation(conversation_id)
        if conversation is None or user_id not in (conversation.user_a_id, conversation.user_b_id):
            raise DomainError("conversation_not_found")
        return conversation

    async def get_telegram_id(self, user_id: str) -> int:
        identity = await self.users.get_identity(user_id)
        if identity is None:
            raise DomainError("account_not_found")
        cipher = await self.users.user_cipher(user_id)
        return int(cipher.decrypt(identity.telegram_id_enc))


class ReportService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.users = UserRepository(session, settings)
        self.matching = MatchingRepository(session)

    async def create_report(
        self,
        reporter_id: str,
        target_user_id: str,
        reason_code: str,
        *,
        details: str | None = None,
        target_type: str = "profile",
        conversation_id: str | None = None,
    ) -> Report:
        if reason_code not in REPORT_REASONS:
            raise ValidationError("report_reason_invalid")
        if reporter_id == target_user_id:
            raise ValidationError("invalid_target")
        if await self.users.get_user(target_user_id) is None:
            raise ValidationError("target_unavailable")
        # Idempotent re-report: same reporter/target/reason inside 24h
        # returns the still-open report instead of flooding the queue.
        from datetime import UTC as _UTC
        from datetime import datetime as _dt
        from datetime import timedelta as _td

        _now = _dt.now(_UTC)
        duplicate = await self.matching.get_recent_duplicate_report(
            reporter_id, target_user_id, reason_code, since=_now - _td(hours=24)
        )
        if duplicate is not None:
            return duplicate
        details_enc: str | None = None
        if details:
            text = normalize_text(details)
            if len(text) > 1000:
                raise ValidationError("report_details_too_long")
            if text:
                cipher = await self.users.user_cipher(reporter_id)
                details_enc = cipher.encrypt(text)
        prior = await self.matching.count_reports_for_target(
            target_user_id, since=_now - _td(days=7)
        )
        risk_score = min(100, REPORT_RISK_BASE.get(reason_code, 40) + min(prior * 2, 20))
        report = await self.matching.add_report(
            Report(
                reporter_id=reporter_id,
                target_user_id=target_user_id,
                target_type=target_type,
                conversation_id=conversation_id,
                reason_code=reason_code,
                risk_score=risk_score,
                details_enc=details_enc,
            )
        )
        await self.session.commit()
        await self.session.refresh(report)
        return report
