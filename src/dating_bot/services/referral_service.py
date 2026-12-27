"""Referrals with anti-fraud gating (Phase 6).

Lifecycle (worker-swept via :meth:`ReferralService.process_referrals`):

``pending``    registered through ``/start ref_<code>`` only
``qualified``  invited user completed the profile AND showed real
               activity (>= 1 like or message sent); welcome like-credits
               granted to the invited user
``rewarded``   after ``referral_reward_delay_hours`` and inside the
               monthly cap: referrer receives premium days
``rejected``   invited user banned/deleted (or account abusive) before
               the reward landed; welcome credits revoked
``revoked``    invited user banned after the reward: the exact reward
               entitlement row is revoked

Attaching is deliberately narrow: only brand-new accounts (no completed
profile, inside the attach window) can be referred, one referral per
invited account ever (UNIQUE), never self-referral.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from dating_bot.domain.enums import ReferralStatus, UserState
from dating_bot.domain.errors import DomainError, ValidationError
from dating_bot.infrastructure.config import Settings
from dating_bot.repositories.discovery import MatchingRepository
from dating_bot.repositories.models import OutboxEvent, Referral
from dating_bot.repositories.payments import PaymentRepository
from dating_bot.repositories.users import UserRepository


@dataclass(frozen=True)
class ReferralStats:
    code: str | None
    invited: int
    qualified: int
    rewarded: int
    pending: int


def _month_start(moment: datetime) -> datetime:
    return moment.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


class ReferralService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.payments = PaymentRepository(session)
        self.users = UserRepository(session, settings)

    # --- codes ---------------------------------------------------------------
    async def get_or_create_code(self, user_id: str) -> str:
        user = await self.users.get_user(user_id)
        if user is None:
            raise DomainError("account_not_found")
        if user.referral_code:
            return user.referral_code
        for _attempt in range(5):
            code = self.payments.generate_code()
            try:
                await self.payments.set_referral_code(user_id, code)
                await self.session.commit()
                return code
            except IntegrityError:
                await self.session.rollback()
        raise DomainError("referral_code_invalid")

    # --- attachment ------------------------------------------------------------
    async def attach_referral(self, referred_user_id: str, code: str) -> Referral | None:
        """Attach a brand-new account to a referrer. Returns None (silently)
        when the account is not attachable (already active/onboarded, too
        old, already referred) — the /start path must never leak or break."""
        clean_code = (code or "").strip().upper()
        if not clean_code:
            return None
        referrer = await self.payments.get_user_by_referral_code(clean_code)
        if referrer is None:
            raise ValidationError("referral_code_invalid")
        if referrer.id == referred_user_id:
            raise ValidationError("referral_self")
        if referrer.state in (UserState.BANNED.value, UserState.SUSPENDED.value, UserState.DELETED.value):
            return None
        existing = await self.payments.get_referral_by_referred(referred_user_id)
        if existing is not None:
            return existing
        referred = await self.users.get_user(referred_user_id)
        if referred is None or referred.state in (
            UserState.SUSPENDED.value,
            UserState.BANNED.value,
            UserState.DELETED.value,
        ):
            return None
        created = referred.created_at
        if created is not None and created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        if created is not None and created < datetime.now(UTC) - timedelta(
            hours=self.settings.referral_attach_window_hours
        ):
            return None
        profile_status = await self.payments.get_profile_status(referred_user_id)
        if profile_status == "active":
            return None  # already onboarded normally; no retroactive credit
        referral = Referral(
            referrer_user_id=referrer.id,
            referred_user_id=referred_user_id,
            code=clean_code,
            status=ReferralStatus.PENDING.value,
        )
        try:
            await self.payments.add_referral(referral)
            await self.session.commit()
            await self.session.refresh(referral)
        except IntegrityError:
            await self.session.rollback()
            return await self.payments.get_referral_by_referred(referred_user_id)
        return referral

    # --- stats -------------------------------------------------------------------
    async def stats(self, user_id: str) -> ReferralStats:
        user = await self.users.get_user(user_id)
        code = user.referral_code if user is not None else None
        rows = await self.payments.list_referrals_for_referrer(user_id)
        return ReferralStats(
            code=code,
            invited=len(rows),
            qualified=sum(1 for r in rows if r.status in ("qualified", "rewarded", "revoked")),
            rewarded=sum(1 for r in rows if r.status == "rewarded"),
            pending=sum(1 for r in rows if r.status == "pending"),
        )

    # --- worker sweep ------------------------------------------------------------
    async def _user_state(self, user_id: str) -> str | None:
        user = await self.users.get_user(user_id)
        return user.state if user is not None else None

    async def _notify(self, user_id: str, aggregate_id: str, event_type: str, text_key: str, params: dict) -> None:
        await MatchingRepository(self.session).add_outbox_event(
            OutboxEvent(
                event_type=event_type,
                aggregate_id=aggregate_id,
                recipient_user_id=user_id,
                payload={"text_key": text_key, "params": params},
                status="pending",
            )
        )

    async def process_referrals(self, *, now: datetime | None = None) -> dict[str, int]:
        moment = now or datetime.now(UTC)
        counts = {"qualified": 0, "rewarded": 0, "rejected": 0, "revoked": 0}

        # 1) pending -> qualified (real activity), or rejected on ban/delete.
        for referral in await self.payments.list_referrals_by_status(ReferralStatus.PENDING.value):
            referred_state = await self._user_state(referral.referred_user_id)
            if referred_state is None or referred_state == UserState.BANNED.value:
                referral.status = ReferralStatus.REJECTED.value
                counts["rejected"] += 1
                continue
            profile_status = await self.payments.get_profile_status(referral.referred_user_id)
            if profile_status != "active":
                continue
            likes, messages = await self.payments.count_user_activity(referral.referred_user_id)
            if likes + messages < 1:
                continue
            welcome = await self.payments.grant_credits(
                referral.referred_user_id,
                source="welcome",
                source_id=referral.id,
                credits=int(self.settings.referral_welcome_credits),
                now=moment,
            )
            referral.welcome_entitlement_id = welcome.id
            referral.status = ReferralStatus.QUALIFIED.value
            referral.qualified_at = moment
            counts["qualified"] += 1
            await self._notify(
                referral.referred_user_id,
                referral.id,
                "referral_welcome",
                "referral.welcome_granted",
                {"credits": int(self.settings.referral_welcome_credits)},
            )

        # 2) qualified -> rewarded (delay + both sides clean + monthly cap),
        #    or rejected when the invited account turns abusive.
        delay = timedelta(hours=self.settings.referral_reward_delay_hours)
        for referral in await self.payments.list_referrals_by_status(ReferralStatus.QUALIFIED.value):
            referred_state = await self._user_state(referral.referred_user_id)
            referrer_state = await self._user_state(referral.referrer_user_id)
            if referred_state is None or referred_state == UserState.BANNED.value or referrer_state == UserState.BANNED.value:
                referral.status = ReferralStatus.REJECTED.value
                if referral.welcome_entitlement_id:
                    await self.payments.revoke_entitlement(referral.welcome_entitlement_id, moment)
                counts["rejected"] += 1
                continue
            qualified_at = referral.qualified_at
            if qualified_at is not None and qualified_at.tzinfo is None:
                qualified_at = qualified_at.replace(tzinfo=UTC)
            if qualified_at is None or moment < qualified_at + delay:
                continue
            already = await self.payments.count_rewards_since(
                referral.referrer_user_id, _month_start(moment)
            )
            if already >= int(self.settings.referral_monthly_reward_cap):
                continue  # stays qualified; a later month may reward it
            reward = await self.payments.grant_timed(
                referral.referrer_user_id,
                "premium",
                source="referral",
                source_id=referral.id,
                duration=timedelta(days=int(self.settings.referral_reward_premium_days)),
                now=moment,
            )
            referral.reward_entitlement_id = reward.id
            referral.status = ReferralStatus.REWARDED.value
            referral.rewarded_at = moment
            counts["rewarded"] += 1
            await self._notify(
                referral.referrer_user_id,
                referral.id,
                "referral_reward",
                "referral.reward_granted",
                {"days": int(self.settings.referral_reward_premium_days)},
            )

        # 3) rewarded + later ban of the invited user -> claw the reward back.
        for referral in await self.payments.list_referrals_by_status(ReferralStatus.REWARDED.value):
            referred_state = await self._user_state(referral.referred_user_id)
            if referred_state is None or referred_state == UserState.BANNED.value:
                referral.status = ReferralStatus.REVOKED.value
                if referral.reward_entitlement_id:
                    await self.payments.revoke_entitlement(referral.reward_entitlement_id, moment)
                if referral.welcome_entitlement_id:
                    await self.payments.revoke_entitlement(referral.welcome_entitlement_id, moment)
                counts["revoked"] += 1

        await self.session.commit()
        return counts
