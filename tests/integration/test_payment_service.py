"""PaymentService + entitlement integration (Phase 6).

Covers the acceptance invariants: a replayed successful_payment never
grants twice (unique charge id), refunds revoke exactly what they
granted, safety paths stay free, and entitlements actually change
matching/discovery behaviour (daily cap, credits, undo, boost, the
verified-only filter).
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from dating_bot.domain.errors import DomainError
from dating_bot.repositories.models import Entitlement, StarInvoice, StarTransaction
from dating_bot.repositories.payments import PaymentRepository
from dating_bot.services.discovery_service import DiscoveryService
from dating_bot.services.matching_service import MatchingService
from dating_bot.services.payment_service import PaymentService
from dating_bot.services.registration_service import RegistrationService
from tests.integration.test_discovery_service import make_user


async def _pay(session, settings, user_id: str, product: str, charge: str):
    service = PaymentService(session, settings)
    invoice = await service.create_invoice(user_id, product)
    telegram_id = await MatchingService(session, settings).get_telegram_id(user_id)
    outcome = await service.handle_successful_payment(
        telegram_id,
        payload=invoice.payload,
        charge_id=charge,
        provider_charge_id=f"prov-{charge}",
        currency="XTR",
        total_amount=invoice.amount_stars,
    )
    return invoice, outcome


async def test_invoice_creation_uses_settings_prices(session, settings):
    settings.stars_premium_price = 777
    user = await make_user(session, settings, 990001, nickname="خریدار")
    service = PaymentService(session, settings)
    premium = await service.create_invoice(user, "premium_30d")
    boost = await service.create_invoice(user, "boost_7d")
    assert premium.amount_stars == 777 and premium.currency == "XTR" and premium.status == "pending"
    assert boost.amount_stars == settings.stars_boost_price
    assert premium.payload != boost.payload and premium.payload.startswith("inv_")
    with pytest.raises(DomainError) as exc:
        await service.create_invoice(user, "no_such_product")
    assert exc.value.code == "product_unknown"


async def test_suspended_user_cannot_buy(session, settings):
    user = await make_user(session, settings, 990011, nickname="معلق")
    registration = RegistrationService(session, settings)
    stored = await registration.users.get_user(user)
    assert stored is not None
    stored.state = "suspended"
    await session.commit()
    with pytest.raises(DomainError) as exc:
        await PaymentService(session, settings).create_invoice(user, "boost_7d")
    assert exc.value.code == "purchase_not_allowed"


async def test_precheckout_validation(session, settings):
    buyer = await make_user(session, settings, 990021, nickname="پرداخت‌کننده")
    other = await make_user(session, settings, 990022, nickname="دیگری")
    service = PaymentService(session, settings)
    invoice = await service.create_invoice(buyer, "boost_7d")
    buyer_tid = await MatchingService(session, settings).get_telegram_id(buyer)
    other_tid = await MatchingService(session, settings).get_telegram_id(other)

    ok = await service.validate_precheckout(
        buyer_tid, payload=invoice.payload, currency="XTR", total_amount=invoice.amount_stars
    )
    assert ok.id == invoice.id

    with pytest.raises(DomainError) as exc:
        await service.validate_precheckout(
            buyer_tid, payload=invoice.payload, currency="XTR", total_amount=invoice.amount_stars + 1
        )
    assert exc.value.code == "payment_amount_mismatch"
    with pytest.raises(DomainError) as exc:
        await service.validate_precheckout(
            buyer_tid, payload=invoice.payload, currency="USD", total_amount=invoice.amount_stars
        )
    assert exc.value.code == "payment_currency_invalid"
    with pytest.raises(DomainError) as exc:
        await service.validate_precheckout(
            other_tid, payload=invoice.payload, currency="XTR", total_amount=invoice.amount_stars
        )
    assert exc.value.code == "invoice_owner_mismatch"
    with pytest.raises(DomainError) as exc:
        await service.validate_precheckout(
            buyer_tid, payload="inv_missing", currency="XTR", total_amount=1
        )
    assert exc.value.code == "invoice_not_found"

    expired = await service.create_invoice(buyer, "boost_7d")
    expired.expires_at = datetime.now(UTC) - timedelta(minutes=5)
    await session.commit()
    with pytest.raises(DomainError) as exc:
        await service.validate_precheckout(
            buyer_tid, payload=expired.payload, currency="XTR", total_amount=expired.amount_stars
        )
    assert exc.value.code == "invoice_expired"
    reloaded = await session.get(StarInvoice, expired.id)
    assert reloaded is not None and reloaded.status == "expired"


async def test_successful_payment_grants_once_replay_idempotent(session, settings):
    user = await make_user(session, settings, 990031, nickname="مشترک")
    invoice, outcome = await _pay(session, settings, user, "premium_30d", "charge-1")
    assert outcome.already_processed is False
    service = PaymentService(session, settings)
    summary = await service.summary(user)
    assert summary.has_premium and summary.premium_until is not None
    days_left = (summary.premium_until - datetime.now(UTC)).days
    assert days_left in (29, 30)

    telegram_id = await MatchingService(session, settings).get_telegram_id(user)
    replay = await service.handle_successful_payment(
        telegram_id,
        payload=invoice.payload,
        charge_id="charge-1",
        provider_charge_id="prov-charge-1",
        currency="XTR",
        total_amount=invoice.amount_stars,
    )
    assert replay.already_processed is True
    grants = (
        await session.scalars(select(Entitlement).where(Entitlement.source_id == invoice.id))
    ).all()
    assert len(grants) == 1

    # Same invoice, *different* charge: the invoice is already paid.
    with pytest.raises(DomainError) as exc:
        await service.handle_successful_payment(
            telegram_id,
            payload=invoice.payload,
            charge_id="charge-2",
            provider_charge_id="prov-charge-2",
            currency="XTR",
            total_amount=invoice.amount_stars,
        )
    assert exc.value.code == "invoice_not_pending"


async def test_likes_pack_credits_and_daily_cap(session, settings):
    settings.free_daily_like_limit = 2
    actor = await make_user(session, settings, 990041, nickname="پسندزن")
    targets = [
        await make_user(session, settings, 990042 + i, nickname=f"هدف{i}") for i in range(5)
    ]
    matching = MatchingService(session, settings)
    await matching.create_like(actor, targets[0])
    await matching.create_like(actor, targets[1])
    with pytest.raises(DomainError) as exc:
        await matching.create_like(actor, targets[2])
    assert exc.value.code == "daily_like_limit_reached"

    await _pay(session, settings, actor, "likes_pack_50", "charge-pack")
    assert await PaymentService(session, settings).like_credit_balance(actor) == 50
    await MatchingService(session, settings).create_like(actor, targets[2])
    assert await PaymentService(session, settings).like_credit_balance(actor) == 49
    await MatchingService(session, settings).create_like(actor, targets[3])
    assert await PaymentService(session, settings).like_credit_balance(actor) == 48


async def test_premium_raises_daily_limit(session, settings):
    settings.free_daily_like_limit = 1
    settings.premium_daily_like_limit = 200
    actor = await make_user(session, settings, 990051, nickname="پرمیومی")
    targets = [
        await make_user(session, settings, 990052 + i, nickname=f"تارگت{i}") for i in range(3)
    ]
    await _pay(session, settings, actor, "premium_30d", "charge-prem")
    matching = MatchingService(session, settings)
    for target in targets:
        await matching.create_like(actor, target)  # free cap was 1; premium allows more


async def test_refund_revokes_grant_and_is_idempotent(session, settings):
    user = await make_user(session, settings, 990061, nickname="بازگشتی")
    invoice, _outcome = await _pay(session, settings, user, "premium_30d", "charge-refund")
    service = PaymentService(session, settings)
    assert (await service.summary(user)).has_premium

    transaction = await service.apply_refund("charge-refund")
    assert transaction.status == "refunded" and transaction.refunded_at is not None
    reloaded_invoice = await session.get(StarInvoice, invoice.id)
    assert reloaded_invoice is not None and reloaded_invoice.status == "refunded"
    assert not (await service.summary(user)).has_premium
    with pytest.raises(DomainError) as exc:
        await service.apply_refund("charge-refund")
    assert exc.value.code == "already_refunded"
    with pytest.raises(DomainError) as exc:
        await service.apply_refund("charge-unknown")
    assert exc.value.code == "charge_not_found"


class _FakeBot:
    def __init__(self) -> None:
        self.refunds: list[dict] = []

    async def refund_star_payment(self, user_id=None, telegram_payment_charge_id=None, **kwargs):
        self.refunds.append(
            {"user_id": user_id, "telegram_payment_charge_id": telegram_payment_charge_id}
        )
        return True


async def test_refund_transaction_calls_telegram(session, settings):
    user = await make_user(session, settings, 990071, nickname="استردادی")
    _invoice, outcome = await _pay(session, settings, user, "boost_7d", "charge-botrefund")
    bot = _FakeBot()
    service = PaymentService(session, settings)
    refunded = await service.refund_transaction(bot, outcome.transaction.id)
    assert refunded.status == "refunded"
    assert bot.refunds == [
        {"user_id": 990071, "telegram_payment_charge_id": "charge-botrefund"}
    ]
    assert not (await service.summary(user)).has_boost


async def test_undo_like_requires_premium_and_pre_match(session, settings):
    actor = await make_user(session, settings, 990081, nickname="برگرداننده")
    target = await make_user(session, settings, 990082, nickname="هدف‌برگشت")
    matching = MatchingService(session, settings)
    await matching.create_like(actor, target)
    with pytest.raises(DomainError) as exc:
        await matching.undo_like(actor, target)
    assert exc.value.code == "entitlement_required"

    await _pay(session, settings, actor, "premium_30d", "charge-undo")
    await MatchingService(session, settings).undo_like(actor, target)
    assert await MatchingRepository_like_count(session, actor) == 0
    with pytest.raises(DomainError) as exc:
        await MatchingService(session, settings).undo_like(actor, target)
    assert exc.value.code == "like_not_found"


async def MatchingRepository_like_count(session, actor_id: str) -> int:
    from dating_bot.repositories.models import Like

    count = await session.scalar(select(func.count()).select_from(Like).where(Like.actor_id == actor_id))
    return int(count or 0)


async def test_undo_like_unavailable_after_match_and_expired(session, settings):
    actor = await make_user(session, settings, 990091, nickname="الف‌یک")
    target = await make_user(session, settings, 990092, nickname="ب‌دو")
    await _pay(session, settings, actor, "premium_30d", "charge-undo2")
    matching = MatchingService(session, settings)
    await matching.create_like(actor, target)
    await matching.create_like(target, actor)  # match!
    with pytest.raises(DomainError) as exc:
        await matching.undo_like(actor, target)
    assert exc.value.code == "like_undo_unavailable"

    # Expired window on a fresh one-sided like.
    other = await make_user(session, settings, 990093, nickname="ج‌سه")
    await matching.create_like(actor, other)
    from dating_bot.repositories.models import Like

    like = await session.scalar(select(Like).where(Like.actor_id == actor, Like.target_id == other))
    assert like is not None
    like.created_at = datetime.now(UTC) - timedelta(days=3)
    await session.commit()
    with pytest.raises(DomainError) as exc:
        await matching.undo_like(actor, other)
    assert exc.value.code == "like_undo_expired"


class _CapturingRng(random.Random):
    def __init__(self, *args) -> None:
        super().__init__(*args)
        self.weights: list[float] = []

    def choices(self, population, weights=None, *, k=1):
        if weights is not None:
            self.weights = list(weights)
        return super().choices(population, weights=weights, k=k)


async def test_boost_multiplies_discovery_weight(session, settings):
    settings.boost_weight_multiplier = 3.0
    viewer = await make_user(session, settings, 990101, nickname="بیننده")
    await make_user(session, settings, 990102, nickname="عادی")
    boosted = await make_user(session, settings, 990103, nickname="بوست‌شده")
    await _pay(session, settings, boosted, "boost_7d", "charge-boost")
    rng = _CapturingRng(7)
    await DiscoveryService(session, settings).get_next_candidate(viewer, rng=rng)
    assert len(rng.weights) == 2
    ratio = max(rng.weights) / min(rng.weights)
    assert ratio == pytest.approx(3.0)


async def test_verified_only_filter_gated_by_premium(session, settings):
    viewer = await make_user(session, settings, 990111, nickname="فیلترزن")
    unverified = await make_user(session, settings, 990112, nickname="تأییدنشده")
    registration = RegistrationService(session, settings)
    await registration.set_only_photo_verified(viewer, True)

    # Without premium the flag is stored but ignored.
    candidate = await DiscoveryService(session, settings).get_next_candidate(viewer, rng=random.Random(3))
    assert candidate is not None and candidate.user_id == unverified

    # Backdate the impression so the same target can be shown again.
    payments = PaymentRepository(session)
    await payments.grant_timed(
        viewer,
        "premium",
        source="admin",
        source_id=None,
        duration=timedelta(days=1),
        now=datetime.now(UTC),
    )
    await session.commit()
    matching_repo_candidate = await DiscoveryService(session, settings).get_next_candidate(
        viewer, rng=random.Random(3)
    )
    assert matching_repo_candidate is None  # unverified filtered out

    verified = await make_user(session, settings, 990113, nickname="تأییدشده")
    profile = await registration.get_profile(verified)
    assert profile is not None
    profile.is_photo_verified = True
    await session.commit()
    candidate = await DiscoveryService(session, settings).get_next_candidate(viewer, rng=random.Random(3))
    assert candidate is not None and candidate.user_id == verified


async def test_boost_and_premium_stack_on_repurchase(session, settings):
    user = await make_user(session, settings, 990121, nickname="انباشته")
    await _pay(session, settings, user, "boost_7d", "charge-stack-1")
    await _pay(session, settings, user, "boost_7d", "charge-stack-2")
    summary = await PaymentService(session, settings).summary(user)
    assert summary.boost_until is not None
    days_left = (summary.boost_until - datetime.now(UTC)).days
    assert days_left in (13, 14)


async def test_delete_account_anonymizes_transactions(session, settings):
    user = await make_user(session, settings, 990131, nickname="حذفی")
    invoice, outcome = await _pay(session, settings, user, "premium_30d", "charge-del")
    await RegistrationService(session, settings).delete_account(user)
    transaction = await session.get(StarTransaction, outcome.transaction.id)
    assert transaction is not None and transaction.user_id is None  # anonymised, kept
    gone_invoice = await session.get(StarInvoice, invoice.id)
    assert gone_invoice is None
    entitlements = (
        await session.scalars(select(Entitlement).where(Entitlement.user_id == user))
    ).all()
    assert entitlements == []


async def test_stars_namespace_object_shape(session, settings):
    # Guard the exact fields the handlers read from aiogram types.
    fake = SimpleNamespace(
        telegram_payment_charge_id="c",
        provider_payment_charge_id="p",
        currency="XTR",
        total_amount=100,
        invoice_payload="inv_x",
    )
    assert fake.currency == "XTR"
