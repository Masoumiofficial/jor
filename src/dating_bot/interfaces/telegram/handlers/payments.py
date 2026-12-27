"""Stars shop, premium page, invite link and payment updates (Phase 6).

Handlers stay thin: invoices, pre-checkout validation, idempotent
settlement and refunds all live in PaymentService; referrals in
ReferralService. The same handlers serve /premium, /invite and the
profile shop button.
"""

from __future__ import annotations

import logging
from typing import Any

from aiogram import Bot, F, Router
from aiogram.filters import Command, StateFilter
from aiogram.types import CallbackQuery, LabeledPrice, Message, PreCheckoutQuery

from dating_bot.domain.enums import UserState
from dating_bot.domain.errors import DomainError
from dating_bot.interfaces.telegram import keyboards
from dating_bot.interfaces.telegram.formatting import (
    answer_domain_error,
    make_payment_service,
    make_referral_service,
    make_registration_service,
)
from dating_bot.services.payment_service import PRODUCTS
from dating_bot.shared.locales import LocaleLoader
from dating_bot.shared.persian import format_jalali_date, to_persian_digits

log = logging.getLogger(__name__)
router = Router(name="payments")


async def _user(data: dict[str, Any], telegram_id: int):
    return await make_registration_service(data).users.get_user_by_telegram_id(telegram_id)


def _locale(loader: LocaleLoader, user: Any) -> str:
    locale = getattr(user, "locale", None) or "fa"
    return locale if locale in loader.available_locales() else "fa"


def _num(value: Any, locale: str) -> Any:
    return to_persian_digits(value) if locale == "fa" else value


def _date_text(value: Any, locale: str) -> str:
    if value is None:
        return ""
    day = value.date() if hasattr(value, "date") else value
    formatted = format_jalali_date(day)
    return to_persian_digits(formatted) if locale == "fa" else formatted


async def _shop_payload(data: dict[str, Any], user: Any, locale: str) -> tuple[str, Any]:
    loader: LocaleLoader = data["locale_loader"]
    payments = make_payment_service(data)
    summary = await payments.summary(user.id)
    lines = [loader.t("shop.title", locale), loader.t("shop.intro", locale), ""]
    has_any = summary.has_premium or summary.has_boost or summary.like_credits > 0
    if summary.has_premium:
        lines.append(loader.t("shop.active_premium_until", locale, date=_date_text(summary.premium_until, locale)))
    if summary.has_boost:
        lines.append(loader.t("shop.active_boost_until", locale, date=_date_text(summary.boost_until, locale)))
    if summary.like_credits > 0:
        lines.append(loader.t("shop.credits_balance", locale, count=_num(summary.like_credits, locale)))
    if not has_any:
        lines.append(loader.t("shop.no_active_entitlements", locale))
    lines.append("")
    rows: list[list[tuple[str, str]]] = []
    for spec, price in payments.list_products():
        title = loader.t(spec.title_key, locale)
        lines.append(f"{title}\n{loader.t(spec.description_key, locale)}")
        buy_label = loader.t("shop.buy", locale, amount=_num(price, locale))
        rows.append([(f"{title}", f"pay:buy:{spec.code}"), (buy_label, f"pay:buy:{spec.code}")])
        lines.append("")
    preferences = await make_registration_service(data).get_preferences(user.id)
    verified_only = bool(getattr(preferences, "only_photo_verified", False)) if preferences else False
    if summary.has_premium:
        state_key = "shop.verified_only_on" if verified_only else "shop.verified_only_off"
        lines.append(f"{loader.t('shop.verified_only_label', locale)} — {loader.t(state_key, locale)}")
        rows.append([(loader.t("shop.verified_only_label", locale), "pay:verified_toggle")])
        lines.append("")
    lines.append(loader.t("shop.safety_note", locale))
    return "\n".join(lines), keyboards.make_keyboard(rows)


async def _require_usable_user(message: Message, data: dict[str, Any], telegram_id: int):
    loader: LocaleLoader = data["locale_loader"]
    user = await _user(data, telegram_id)
    if user is None:
        await message.answer(loader.t("error.account_not_found"))
        return None
    if user.state in (UserState.SUSPENDED.value, UserState.BANNED.value, UserState.DELETED.value):
        await message.answer(loader.t("account.suspended", _locale(loader, user)))
        return None
    return user


@router.message(Command("premium"))
async def cmd_premium(message: Message, data: dict[str, Any]) -> None:
    if message.from_user is None:
        return
    user = await _require_usable_user(message, data, message.from_user.id)
    if user is None:
        return
    loader: LocaleLoader = data["locale_loader"]
    locale = _locale(loader, user)
    text, keyboard = await _shop_payload(data, user, locale)
    await message.answer(text, reply_markup=keyboard)


@router.callback_query(F.data == "pay:open", StateFilter("*"))
async def pay_open(callback: CallbackQuery, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    user = await _user(data, callback.from_user.id)
    if user is None:
        await callback.answer("/start", show_alert=True)
        return
    loader: LocaleLoader = data["locale_loader"]
    locale = _locale(loader, user)
    await callback.answer()
    text, keyboard = await _shop_payload(data, user, locale)
    await callback.message.answer(text, reply_markup=keyboard)


@router.callback_query(F.data.startswith("pay:buy:"), StateFilter("*"))
async def pay_buy(callback: CallbackQuery, data: dict[str, Any], bot: Bot) -> None:
    if callback.from_user is None:
        return
    loader: LocaleLoader = data["locale_loader"]
    user = await _user(data, callback.from_user.id)
    if user is None:
        await callback.answer(loader.t("error.account_not_found"), show_alert=True)
        return
    locale = _locale(loader, user)
    product_code = (callback.data or "").split(":", 2)[-1]
    try:
        invoice = await make_payment_service(data).create_invoice(user.id, product_code)
    except DomainError as exc:
        await callback.answer(loader.t(exc.message_key, locale, **exc.params), show_alert=True)
        return
    spec = PRODUCTS[product_code]
    title = loader.t(spec.title_key, locale)
    await callback.answer()
    await bot.send_invoice(
        chat_id=callback.from_user.id,
        title=title,
        description=loader.t(spec.description_key, locale),
        payload=invoice.payload,
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=title, amount=invoice.amount_stars)],
    )


@router.callback_query(F.data == "pay:verified_toggle", StateFilter("*"))
async def pay_verified_toggle(callback: CallbackQuery, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    loader: LocaleLoader = data["locale_loader"]
    user = await _user(data, callback.from_user.id)
    if user is None:
        await callback.answer(loader.t("error.account_not_found"), show_alert=True)
        return
    locale = _locale(loader, user)
    payments = make_payment_service(data)
    if not await payments.has_feature(user.id, "advanced_filters"):
        await callback.answer(loader.t("error.entitlement_required", locale), show_alert=True)
        return
    registration = make_registration_service(data)
    pref = await registration.get_preferences(user.id)
    current = bool(getattr(pref, "only_photo_verified", False)) if pref else False
    await registration.set_only_photo_verified(user.id, not current)
    await callback.answer()
    text, keyboard = await _shop_payload(data, user, locale)
    await callback.message.answer(text, reply_markup=keyboard)


@router.message(Command("invite"))
async def cmd_invite(message: Message, data: dict[str, Any], bot: Bot) -> None:
    if message.from_user is None:
        return
    loader: LocaleLoader = data["locale_loader"]
    user = await _user(data, message.from_user.id)
    if user is None:
        await message.answer(loader.t("error.account_not_found"))
        return
    locale = _locale(loader, user)
    referrals = make_referral_service(data)
    code = await referrals.get_or_create_code(user.id)
    username = data["settings"].bot_username or ""
    if not username:
        try:
            me = await bot.me()
            username = getattr(me, "username", "") or ""
        except Exception:  # noqa: BLE001 - link falls back to the raw code
            username = ""
    link = f"https://t.me/{username}?start=ref_{code}" if username else f"ref_{code}"
    stats = await referrals.stats(user.id)
    text = "\n".join(
        [
            loader.t("referral.title", locale),
            loader.t("referral.your_link", locale, link=link),
            loader.t("referral.stats_invited", locale, count=_num(stats.invited, locale)),
            loader.t("referral.stats_rewarded", locale, count=_num(stats.rewarded, locale)),
            loader.t("referral.rule_text", locale),
        ]
    )
    await message.answer(text)


@router.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery, data: dict[str, Any]) -> None:
    loader: LocaleLoader = data["locale_loader"]
    locale = "fa"
    try:
        user = await _user(data, query.from_user.id)
        if user is not None:
            locale = _locale(loader, user)
        await make_payment_service(data).validate_precheckout(
            query.from_user.id,
            payload=query.invoice_payload or "",
            currency=query.currency,
            total_amount=query.total_amount,
        )
        await query.answer(ok=True)
    except DomainError as exc:
        log.info("pre-checkout rejected", extra={"fields": {"error_code": exc.code}})
        await query.answer(ok=False, error_message=loader.t("payment.precheckout_failed", locale))
    except Exception:  # noqa: BLE001 - never leave a charge hanging without an answer
        log.warning("pre-checkout failed unexpectedly", extra={"fields": {}})
        await query.answer(ok=False, error_message=loader.t("payment.precheckout_failed", locale))


@router.message(F.successful_payment)
async def successful_payment_received(message: Message, data: dict[str, Any]) -> None:
    payment = message.successful_payment
    if payment is None or message.from_user is None:
        return
    loader: LocaleLoader = data["locale_loader"]
    user = await _user(data, message.from_user.id)
    locale = _locale(loader, user) if user is not None else "fa"
    try:
        outcome = await make_payment_service(data).handle_successful_payment(
            message.from_user.id,
            payload=payment.invoice_payload or "",
            charge_id=payment.telegram_payment_charge_id,
            provider_charge_id=payment.provider_payment_charge_id,
            currency=payment.currency,
            total_amount=payment.total_amount,
        )
    except DomainError as exc:
        await answer_domain_error(message, exc, data, locale)
        return
    spec = PRODUCTS.get(outcome.product_code)
    product_title = loader.t(spec.title_key, locale) if spec is not None else outcome.product_code
    await message.answer(
        loader.t("payment.success", locale, product=product_title, amount=_num(payment.total_amount, locale))
    )


@router.message(F.refunded_payment)
async def refunded_payment_received(message: Message, data: dict[str, Any]) -> None:
    refunded = message.refunded_payment
    if refunded is None or message.from_user is None:
        return
    loader: LocaleLoader = data["locale_loader"]
    user = await _user(data, message.from_user.id)
    locale = _locale(loader, user) if user is not None else "fa"
    try:
        transaction = await make_payment_service(data).apply_refund(
            refunded.telegram_payment_charge_id, telegram_id=message.from_user.id
        )
    except DomainError as exc:
        await answer_domain_error(message, exc, data, locale)
        return
    await message.answer(
        loader.t("payment.refunded_notice", locale, amount=_num(transaction.amount_stars, locale))
    )
