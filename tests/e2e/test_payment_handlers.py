"""Premium shop / Stars payments / invite handler flows (Phase 6) with
simulated Telegram objects. Handlers are called directly, like the
Phase 3–5 handler suites."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message as TgMessage
from sqlalchemy import func, select

from dating_bot.infrastructure.storage import LocalObjectStorage
from dating_bot.interfaces.telegram.handlers import onboarding as onboarding_h
from dating_bot.interfaces.telegram.handlers import payments as pay_h
from dating_bot.repositories.models import Entitlement, Referral, StarInvoice
from dating_bot.repositories.payments import PaymentRepository
from dating_bot.services.matching_service import MatchingService
from dating_bot.services.payment_service import PaymentService
from dating_bot.services.referral_service import ReferralService
from tests.integration.test_discovery_service import make_user


class FakeMessage(TgMessage):
    def __init__(self, text: str | None = None, telegram_id: int = 992001):
        object.__setattr__(self, "from_user", SimpleNamespace(id=telegram_id))
        object.__setattr__(self, "chat", SimpleNamespace(type="private"))
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "answers", [])
        object.__setattr__(self, "successful_payment", None)
        object.__setattr__(self, "refunded_payment", None)

    async def answer(self, text, reply_markup=None, **kwargs):
        self.answers.append((text, reply_markup))
        return self


class FakeCallback:
    def __init__(self, data: str, message: FakeMessage):
        self.data = data
        self.from_user = message.from_user
        self.message = message
        self.answer_calls: list[tuple[object, bool]] = []

    async def answer(self, text=None, show_alert: bool = False, **kwargs):
        self.answer_calls.append((text, show_alert))


class FakeBot:
    def __init__(self, username: str = "dating_bot"):
        self._username = username
        self.invoices: list[dict] = []
        self.refunds: list[dict] = []

    async def send_invoice(self, chat_id=None, **kwargs):
        self.invoices.append({"chat_id": chat_id, **kwargs})
        return SimpleNamespace(message_id=777)

    async def refund_star_payment(self, user_id=None, telegram_payment_charge_id=None, **kwargs):
        self.refunds.append(
            {"user_id": user_id, "telegram_payment_charge_id": telegram_payment_charge_id}
        )
        return True

    async def me(self):
        return SimpleNamespace(username=self._username)


class FakePreCheckout:
    def __init__(self, telegram_id: int, payload: str, currency: str, total_amount: int):
        self.id = "pc-1"
        self.from_user = SimpleNamespace(id=telegram_id)
        self.invoice_payload = payload
        self.currency = currency
        self.total_amount = total_amount
        self.answers: list[tuple[bool, str | None]] = []

    async def answer(self, ok=False, error_message=None, **kwargs):
        self.answers.append((ok, error_message))


@pytest.fixture()
def fsm() -> FSMContext:
    storage = MemoryStorage()
    key = StorageKey(bot_id=0, chat_id=992001, user_id=992001)
    return FSMContext(storage=storage, key=key)


@pytest.fixture()
def media_storage(settings):
    return LocalObjectStorage(settings.local_storage_path + "/media")


def _data(session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage):
    return {
        "session": session,
        "settings": settings,
        "locale_loader": loader,
        "photos_storage": photos_storage,
        "evidence_storage": evidence_storage,
        "session_factory": session_factory,
        "media_storage": media_storage,
    }


def _all_text(message: FakeMessage) -> str:
    return "\n".join(str(text) for text, _ in message.answers)


async def _pay_via_service(session, settings, user_id: str, product: str, charge: str):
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


async def test_premium_page_and_buy_sends_stars_invoice(
    session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage
):
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage)
    user_id = await make_user(session, settings, 992001, nickname="مشتری")

    page = FakeMessage("/premium", telegram_id=992001)
    await pay_h.cmd_premium(page, data)
    joined = _all_text(page)
    assert "فروشگاه استارز" in joined
    assert "پرمیوم ۳۰ روزه" in joined
    assert "همیشه رایگان" in joined  # safety paths free reminder

    bot = FakeBot()
    callback = FakeCallback("pay:buy:premium_30d", FakeMessage(telegram_id=992001))
    await pay_h.pay_buy(callback, data, bot)
    assert len(bot.invoices) == 1
    sent = bot.invoices[0]
    assert sent["chat_id"] == 992001
    assert sent["currency"] == "XTR"
    assert sent["provider_token"] == ""
    assert sent["payload"].startswith("inv_")
    assert sent["prices"][0].amount == settings.stars_premium_price
    invoice = await session.scalar(select(StarInvoice).where(StarInvoice.payload == sent["payload"]))
    assert invoice is not None and invoice.user_id == user_id and invoice.status == "pending"


async def test_buy_unknown_product_alerts(
    session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage
):
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage)
    await make_user(session, settings, 992011, nickname="کنجکاو")
    bot = FakeBot()
    callback = FakeCallback("pay:buy:unknown_item", FakeMessage(telegram_id=992011))
    await pay_h.pay_buy(callback, data, bot)
    assert bot.invoices == []
    assert callback.answer_calls and callback.answer_calls[0][1] is True  # show_alert


async def test_precheckout_ok_and_rejected(
    session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage
):
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage)
    user_id = await make_user(session, settings, 992021, nickname="پردازنده")
    invoice = await PaymentService(session, settings).create_invoice(user_id, "boost_7d")

    good = FakePreCheckout(992021, invoice.payload, "XTR", invoice.amount_stars)
    await pay_h.pre_checkout(good, data)
    assert good.answers == [(True, None)]

    wrong_amount = FakePreCheckout(992021, invoice.payload, "XTR", invoice.amount_stars + 5)
    await pay_h.pre_checkout(wrong_amount, data)
    assert wrong_amount.answers[0][0] is False
    assert "قابل انجام نیست" in (wrong_amount.answers[0][1] or "")


async def test_successful_payment_handler_grants_with_receipt_once(
    session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage
):
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage)
    user_id = await make_user(session, settings, 992031, nickname="پرداخت‌کننده")
    invoice = await PaymentService(session, settings).create_invoice(user_id, "likes_pack_50")
    payment = SimpleNamespace(
        telegram_payment_charge_id="charge-e2e-1",
        provider_payment_charge_id="prov-e2e-1",
        currency="XTR",
        total_amount=invoice.amount_stars,
        invoice_payload=invoice.payload,
    )

    def _message() -> FakeMessage:
        msg = FakeMessage(telegram_id=992031)
        object.__setattr__(msg, "successful_payment", payment)
        return msg

    first = _message()
    await pay_h.successful_payment_received(first, data)
    assert "پرداخت" in _all_text(first) and "اعتبار" in _all_text(first) or "بستهٔ ۵۰ پسند" in _all_text(first)
    assert (await PaymentService(session, settings).summary(user_id)).like_credits == 50

    # Telegram retry of the same update must not grant twice.
    second = _message()
    await pay_h.successful_payment_received(second, data)
    count = await session.scalar(
        select(func.count())
        .select_from(Entitlement)
        .where(Entitlement.source_id == invoice.id)
    )
    assert int(count or 0) == 1
    assert (await PaymentService(session, settings).summary(user_id)).like_credits == 50


async def test_refunded_payment_handler_revokes(
    session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage
):
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage)
    user_id = await make_user(session, settings, 992041, nickname="برگشت‌خورده")
    _invoice, outcome = await _pay_via_service(session, settings, user_id, "boost_7d", "charge-e2e-ref")
    assert (await PaymentService(session, settings).summary(user_id)).has_boost

    msg = FakeMessage(telegram_id=992041)
    object.__setattr__(
        msg,
        "refunded_payment",
        SimpleNamespace(
            telegram_payment_charge_id="charge-e2e-ref",
            provider_payment_charge_id="prov-charge-e2e-ref",
            currency="XTR",
            total_amount=outcome.transaction.amount_stars,
            invoice_payload=_invoice.payload,
        ),
    )
    await pay_h.refunded_payment_received(msg, data)
    assert "برگشت داده شد" in _all_text(msg)
    assert not (await PaymentService(session, settings).summary(user_id)).has_boost


async def test_verified_toggle_requires_premium_then_works(
    session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage
):
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage)
    user_id = await make_user(session, settings, 992051, nickname="فیلتری")
    callback = FakeCallback("pay:verified_toggle", FakeMessage(telegram_id=992051))
    await pay_h.pay_verified_toggle(callback, data)
    assert callback.answer_calls and "پرمیوم" in str(callback.answer_calls[0][0])

    repo = PaymentRepository(session)
    from datetime import UTC, datetime, timedelta

    await repo.grant_timed(
        user_id, "premium", source="purchase", source_id="manual",
        duration=timedelta(days=1), now=datetime.now(UTC),
    )
    await session.commit()
    callback2 = FakeCallback("pay:verified_toggle", FakeMessage(telegram_id=992051))
    await pay_h.pay_verified_toggle(callback2, data)
    from dating_bot.services.registration_service import RegistrationService

    pref = await RegistrationService(session, settings).get_preferences(user_id)
    assert pref is not None and pref.only_photo_verified is True


async def test_invite_link_and_start_deep_link(
    session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage, fsm
):
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage)
    referrer_id = await make_user(session, settings, 992061, nickname="دعوت‌کننده")

    invite_msg = FakeMessage("/invite", telegram_id=992061)
    await pay_h.cmd_invite(invite_msg, data, FakeBot(username="dating_bot"))
    joined = _all_text(invite_msg)
    code = await ReferralService(session, settings).get_or_create_code(referrer_id)
    assert f"https://t.me/dating_bot?start=ref_{code}" in joined

    # A brand-new user arriving via the deep link gets attached.
    start_msg = FakeMessage(f"/start ref_{code}", telegram_id=992062)
    await onboarding_h.cmd_start(start_msg, fsm, data)
    invited_user = await session.scalar(
        select(Referral).where(Referral.referrer_user_id == referrer_id)
    )
    assert invited_user is not None and invited_user.status == "pending"


async def test_admin_refund_flow_owner_only(
    session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage, fsm
):
    import time
    from datetime import UTC, datetime  # noqa: F401  (kept for parity with other suites)

    from dating_bot.interfaces.telegram.handlers import admin as admin_h
    from dating_bot.repositories.models import AdminAuditLog, StarTransaction
    from dating_bot.services.admin_service import (
        AdminService,
        current_totp_counter,
        totp_code_for_counter,
    )

    settings.admin_owner_telegram_ids = "992071"
    settings.admin_moderator_telegram_ids = "992072"
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage)
    owner_user = await make_user(session, settings, 992071, nickname="مالک")
    moderator_user = await make_user(session, settings, 992072, nickname="ناظر")
    assert owner_user and moderator_user
    buyer = await make_user(session, settings, 992073, nickname="خریدار-بازپرداخت")
    _invoice, outcome = await _pay_via_service(session, settings, buyer, "premium_30d", "charge-admin-ref")
    assert (await PaymentService(session, settings).summary(buyer)).has_premium

    # Enrol the owner TOTP and open a verified panel session.
    admin_service = AdminService(session, settings)
    owner_ctx = await admin_service.ensure_admin(992071)
    assert owner_ctx is not None
    secret = await admin_service.start_totp_enrollment(owner_ctx)
    await admin_service.confirm_totp_enrollment(
        owner_ctx, totp_code_for_counter(secret, current_totp_counter())
    )
    await fsm.update_data(admin_verified_at=time.time())

    bot = FakeBot()
    # Moderator is refused at the handler layer (owner-only section).
    mod_fsm = FSMContext(
        storage=MemoryStorage(), key=StorageKey(bot_id=0, chat_id=992072, user_id=992072)
    )
    mod_ctx = await admin_service.ensure_admin(992072)
    assert mod_ctx is not None
    mod_secret = await admin_service.start_totp_enrollment(mod_ctx)
    await admin_service.confirm_totp_enrollment(
        mod_ctx, totp_code_for_counter(mod_secret, current_totp_counter())
    )
    await mod_fsm.update_data(admin_verified_at=time.time())
    mod_callback = FakeCallback("admin:payments", FakeMessage(telegram_id=992072))
    await admin_h.admin_payments(mod_callback, mod_fsm, data)
    assert mod_callback.answer_calls and mod_callback.answer_calls[0][1] is True
    assert bot.refunds == []

    # Owner lists payments, confirms, and the refund lands exactly once.
    list_callback = FakeCallback("admin:payments", FakeMessage(telegram_id=992071))
    await admin_h.admin_payments(list_callback, fsm, data)
    assert "پرداخت‌های اخیر" in _all_text(list_callback.message)

    confirm_callback = FakeCallback(
        f"admin:payrefund:{outcome.transaction.id}", FakeMessage(telegram_id=992071)
    )
    await admin_h.admin_payment_refund_confirm(confirm_callback, fsm, data)
    assert "تأیید شود" in _all_text(confirm_callback.message)

    done_callback = FakeCallback(
        f"admin:payrefund_yes:{outcome.transaction.id}", FakeMessage(telegram_id=992071)
    )
    await admin_h.admin_payment_refund_done(done_callback, fsm, data, bot)
    assert "بازپرداخت انجام شد" in _all_text(done_callback.message)
    assert bot.refunds == [
        {"user_id": 992073, "telegram_payment_charge_id": "charge-admin-ref"}
    ]
    reloaded = await session.get(StarTransaction, outcome.transaction.id)
    assert reloaded is not None and reloaded.status == "refunded"
    assert not (await PaymentService(session, settings).summary(buyer)).has_premium
    audits = (
        await session.scalars(
            select(AdminAuditLog).where(AdminAuditLog.action == "payment_refund")
        )
    ).all()
    assert len(audits) == 1 and audits[0].target_id == outcome.transaction.id
