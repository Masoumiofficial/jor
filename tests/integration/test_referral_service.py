"""Referral lifecycle + anti-fraud gating (Phase 6)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from dating_bot.domain.errors import DomainError
from dating_bot.repositories.models import AppUser, OutboxEvent, Referral
from dating_bot.services.matching_service import MatchingService
from dating_bot.services.payment_service import PaymentService
from dating_bot.services.referral_service import ReferralService
from tests.integration.test_discovery_service import make_user


async def _bare_user(session, settings, telegram_id: int) -> str:
    """A freshly created account (no completed profile yet)."""
    from dating_bot.services.registration_service import RegistrationService

    user = await RegistrationService(session, settings).get_or_create_user(telegram_id)
    return user.id


async def _set_state(session, user_id: str, state: str) -> None:
    user = await session.get(AppUser, user_id)
    assert user is not None
    user.state = state
    await session.commit()


async def test_code_is_stable_and_unique_lookup(session, settings):
    a = await make_user(session, settings, 991001, nickname="دعوت‌کننده")
    b = await make_user(session, settings, 991002, nickname="دیگری")
    service = ReferralService(session, settings)
    code_a = await service.get_or_create_code(a)
    assert await service.get_or_create_code(a) == code_a and len(code_a) == 8
    code_b = await service.get_or_create_code(b)
    assert code_b != code_a
    stats = await service.stats(a)
    assert stats.code == code_a and stats.invited == 0


async def test_attach_happy_path_and_idempotent(session, settings):
    referrer = await make_user(session, settings, 991011, nickname="میزبان")
    service = ReferralService(session, settings)
    code = await service.get_or_create_code(referrer)
    invited = await _bare_user(session, settings, 991012)
    first = await service.attach_referral(invited, code.lower())
    assert first is not None and first.status == "pending" and first.referrer_user_id == referrer
    again = await service.attach_referral(invited, code)
    assert again is not None and again.id == first.id


async def test_attach_rejects_self_bad_code_and_old_accounts(session, settings):
    referrer = await make_user(session, settings, 991021, nickname="خودش")
    service = ReferralService(session, settings)
    code = await service.get_or_create_code(referrer)
    with pytest.raises(DomainError) as exc:
        await service.attach_referral(referrer, code)
    assert exc.value.code == "referral_self"
    fresh = await _bare_user(session, settings, 991022)
    with pytest.raises(DomainError) as exc:
        await service.attach_referral(fresh, "ZZZZZZZZ")
    assert exc.value.code == "referral_code_invalid"

    # Already-onboarded accounts cannot be retroactively referred.
    onboarded = await make_user(session, settings, 991023, nickname="ثبت‌شده")
    assert await service.attach_referral(onboarded, code) is None

    # Accounts older than the attach window cannot be referred either.
    old = await _bare_user(session, settings, 991024)
    stored = await session.get(AppUser, old)
    assert stored is not None
    stored.created_at = datetime.now(UTC) - timedelta(days=30)
    await session.commit()
    assert await service.attach_referral(old, code) is None


async def test_qualification_requires_real_activity(session, settings):
    referrer = await make_user(session, settings, 991031, nickname="ارجاع‌دهنده")
    service = ReferralService(session, settings)
    code = await service.get_or_create_code(referrer)
    invited_tid = 991032
    invited = await _bare_user(session, settings, invited_tid)
    await service.attach_referral(invited, code)

    # Completing the profile alone is not enough.
    await make_user(session, settings, invited_tid, nickname="دعوت‌شده")
    counts = await service.process_referrals()
    assert counts["qualified"] == 0
    referral = await service.payments.get_referral_by_referred(invited)
    assert referral is not None and referral.status == "pending"

    # One real action (a like) qualifies them and grants welcome credits.
    other = await make_user(session, settings, 991033, nickname="هدف‌فعالیت")
    await MatchingService(session, settings).create_like(invited, other)
    counts = await service.process_referrals()
    assert counts["qualified"] == 1
    referral = await service.payments.get_referral_by_referred(invited)
    assert referral is not None and referral.status == "qualified"
    balance = await PaymentService(session, settings).like_credit_balance(invited)
    assert balance == settings.referral_welcome_credits
    events = (
        await session.scalars(
            select(OutboxEvent).where(
                OutboxEvent.event_type == "referral_welcome",
                OutboxEvent.recipient_user_id == invited,
            )
        )
    ).all()
    assert len(events) == 1


async def test_reward_after_delay_and_monthly_cap(session, settings):
    settings.referral_monthly_reward_cap = 1
    referrer = await make_user(session, settings, 991041, nickname="پاداش‌گیر")
    service = ReferralService(session, settings)
    code = await service.get_or_create_code(referrer)

    invited_ids = []
    for offset, tid in enumerate((991042, 991043)):
        invited = await _bare_user(session, settings, tid)
        await service.attach_referral(invited, code)
        await make_user(session, settings, tid, nickname=f"دعوت‌شده{offset}")
        target = await make_user(session, settings, 991050 + offset, nickname=f"هدف{offset}")
        await MatchingService(session, settings).create_like(invited, target)
        invited_ids.append(invited)
    await service.process_referrals()
    qualified_at = datetime.now(UTC)

    # Inside the delay window nothing is rewarded yet.
    counts = await service.process_referrals(now=qualified_at + timedelta(hours=1))
    assert counts["rewarded"] == 0

    # After the delay the cap (1/month) rewards exactly one of them.
    counts = await service.process_referrals(now=qualified_at + timedelta(hours=25))
    assert counts["rewarded"] == 1
    stats = await service.stats(referrer)
    assert stats.invited == 2 and stats.rewarded == 1
    summary = await PaymentService(session, settings).summary(referrer)
    assert summary.has_premium


async def test_ban_before_reward_rejects_and_revokes_welcome(session, settings):
    referrer = await make_user(session, settings, 991061, nickname="میزبان۲")
    service = ReferralService(session, settings)
    code = await service.get_or_create_code(referrer)
    invited = await _bare_user(session, settings, 991062)
    await service.attach_referral(invited, code)
    await make_user(session, settings, 991062, nickname="مجرم")
    target = await make_user(session, settings, 991063, nickname="قربانی")
    await MatchingService(session, settings).create_like(invited, target)
    await service.process_referrals()
    assert await PaymentService(session, settings).like_credit_balance(invited) > 0

    await _set_state(session, invited, "banned")
    counts = await service.process_referrals(now=datetime.now(UTC) + timedelta(hours=25))
    assert counts["rejected"] == 1
    referral = await service.payments.get_referral_by_referred(invited)
    assert referral is not None and referral.status == "rejected"
    assert await PaymentService(session, settings).like_credit_balance(invited) == 0


async def test_ban_after_reward_revokes_referrer_premium(session, settings):
    referrer = await make_user(session, settings, 991071, nickname="میزبان۳")
    service = ReferralService(session, settings)
    code = await service.get_or_create_code(referrer)
    invited = await _bare_user(session, settings, 991072)
    await service.attach_referral(invited, code)
    await make_user(session, settings, 991072, nickname="دعوت‌شده۳")
    target = await make_user(session, settings, 991073, nickname="هدف۳")
    await MatchingService(session, settings).create_like(invited, target)
    await service.process_referrals()
    counts = await service.process_referrals(now=datetime.now(UTC) + timedelta(hours=25))
    assert counts["rewarded"] == 1
    assert (await PaymentService(session, settings).summary(referrer)).has_premium

    await _set_state(session, invited, "banned")
    counts = await service.process_referrals()
    assert counts["revoked"] == 1
    referral = await session.get(Referral, (await service.payments.get_referral_by_referred(invited)).id)  # type: ignore[union-attr]
    assert referral is not None and referral.status == "revoked"
    assert not (await PaymentService(session, settings).summary(referrer)).has_premium
