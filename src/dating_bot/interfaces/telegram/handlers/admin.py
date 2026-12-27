"""Admin panel (Phase 5): TOTP-gated Telegram panel for moderators.

Every privileged action goes through AdminService/ModerationService,
which enforce the role matrix and write the audit log.  Support role
sees only aggregate stats here — message bodies and media are denied
at the service layer, not just hidden in the UI.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime
from typing import Any

from aiogram import Bot, F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from dating_bot.domain.errors import DomainError
from dating_bot.interfaces.telegram import keyboards
from dating_bot.interfaces.telegram.formatting import (
    make_admin_service,
    make_chat_service,
    make_moderation_service,
    make_registration_service,
    recipient_telegram_id,
)
from dating_bot.interfaces.telegram.states import AdminPanel
from dating_bot.services.admin_service import AdminContext
from dating_bot.shared.locales import LocaleLoader
from dating_bot.shared.persian import format_jalali_date, to_persian_digits

log = logging.getLogger(__name__)
router = Router(name="admin")


async def _locale(data: dict[str, Any], telegram_id: int) -> str:
    loader: LocaleLoader = data["locale_loader"]
    try:
        user = await make_registration_service(data).users.get_user_by_telegram_id(telegram_id)
    except Exception:  # noqa: BLE001
        return "fa"
    locale = getattr(user, "locale", None) or "fa"
    return locale if locale in loader.available_locales() else "fa"


async def _ctx(data: dict[str, Any], telegram_id: int) -> AdminContext | None:
    return await make_admin_service(data).ensure_admin(telegram_id)


async def _error_text(data: dict[str, Any], exc: DomainError, locale: str) -> str:
    loader: LocaleLoader = data["locale_loader"]
    try:
        return loader.t(exc.message_key, locale, **exc.params)
    except (KeyError, IndexError, ValueError):
        return loader.t("error.generic", locale)


async def _is_verified(state: FSMContext, data: dict[str, Any]) -> bool:
    ts = (await state.get_data()).get("admin_verified_at")
    if not ts:
        return False
    return (time.time() - float(ts)) < data["settings"].admin_session_ttl_seconds


async def _mark_verified(state: FSMContext) -> None:
    await state.update_data(admin_verified_at=time.time())


async def _totp_enabled(data: dict[str, Any], ctx: AdminContext) -> bool:
    admin = await make_admin_service(data).admins.get_admin(ctx.admin_id)
    return bool(admin and admin.totp_enabled_at is not None)


async def _menu_text(data: dict[str, Any], ctx: AdminContext, locale: str) -> tuple[str, Any]:
    loader: LocaleLoader = data["locale_loader"]
    text = f"{loader.t('admin.title', locale)}\n{loader.t('admin.menu_hint', locale)}"
    return text, keyboards.admin_main_keyboard(loader, role=ctx.role, locale=locale)


async def _gate_message(
    message: Message, state: FSMContext, data: dict[str, Any], ctx: AdminContext, locale: str
) -> bool:
    loader: LocaleLoader = data["locale_loader"]
    if not await _totp_enabled(data, ctx):
        await message.answer(
            loader.t("admin.totp_setup_needed", locale),
            reply_markup=keyboards.make_keyboard([[(loader.t("admin.totp_start", locale), "admin:totp")]]),
        )
        return False
    if not await _is_verified(state, data):
        await state.set_state(AdminPanel.awaiting_totp_code)
        await message.answer(loader.t("admin.totp_prompt", locale))
        return False
    return True


async def _gate_callback(
    callback: CallbackQuery, state: FSMContext, data: dict[str, Any], ctx: AdminContext, locale: str
) -> bool:
    loader: LocaleLoader = data["locale_loader"]
    if not isinstance(callback.message, Message):
        return False
    if not await _totp_enabled(data, ctx):
        await callback.answer(loader.t("admin.totp_setup_needed", locale), show_alert=True)
        await callback.message.answer(
            loader.t("admin.totp_setup_needed", locale),
            reply_markup=keyboards.make_keyboard([[(loader.t("admin.totp_start", locale), "admin:totp")]]),
        )
        return False
    if not await _is_verified(state, data):
        await state.set_state(AdminPanel.awaiting_totp_code)
        await callback.message.answer(loader.t("admin.totp_prompt", locale))
        await callback.answer()
        return False
    return True


async def _notify_user(bot: Bot, data: dict[str, Any], user_id: str, text: str, reply_markup: Any = None) -> None:
    try:
        chat_id = await recipient_telegram_id(data, user_id)
        await bot.send_message(chat_id, text, reply_markup=reply_markup)
    except Exception as exc:  # noqa: BLE001 - user may have blocked the bot
        log.warning("admin notification failed", extra={"fields": {"error_type": type(exc).__name__}})


async def _alert_owners(bot: Bot, data: dict[str, Any], ctx: AdminContext, locale: str) -> None:
    loader: LocaleLoader = data["locale_loader"]
    admins = await make_admin_service(data).admins.list_admins()
    text = loader.t(
        "admin.anomaly_alert",
        locale,
        admin=f"{ctx.role}:{ctx.user_id[:6]}",
        count=data["settings"].admin_audit_anomaly_threshold_per_hour,
    )
    for admin in admins:
        if admin.role == "owner" and admin.is_active and admin.user_id != ctx.user_id:
            await _notify_user(bot, data, admin.user_id, text)


def _date_text(value: datetime | None, locale: str) -> str:
    if value is None:
        return ""
    created = value.date() if value.tzinfo else value.replace(tzinfo=UTC).date()
    return format_jalali_date(created) if locale == "fa" else created.isoformat()


async def _nickname(data: dict[str, Any], user_id: str, locale: str) -> str:
    registration = make_registration_service(data)
    profile = await registration.get_profile(user_id)
    return (profile.nickname if profile and profile.nickname else "") or data["locale_loader"].t("common.empty", locale)


# --- entry / TOTP ---------------------------------------------------------------------


@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext, data: dict[str, Any]) -> None:
    if message.from_user is None:
        return
    loader: LocaleLoader = data["locale_loader"]
    locale = await _locale(data, message.from_user.id)
    try:
        ctx = await _ctx(data, message.from_user.id)
    except DomainError as exc:
        await message.answer(await _error_text(data, exc, locale))
        return
    if ctx is None:
        await message.answer(loader.t("admin.not_authorized", locale))
        return
    if not await _totp_enabled(data, ctx):
        await message.answer(
            loader.t("admin.totp_setup_needed", locale),
            reply_markup=keyboards.make_keyboard([[(loader.t("admin.totp_start", locale), "admin:totp")]]),
        )
        return
    if not await _is_verified(state, data):
        await state.set_state(AdminPanel.awaiting_totp_code)
        await message.answer(loader.t("admin.totp_prompt", locale))
        return
    text, keyboard = await _menu_text(data, ctx, locale)
    await message.answer(text, reply_markup=keyboard)


@router.callback_query(F.data == "admin:totp", StateFilter("*"))
async def admin_totp_start(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    locale = await _locale(data, callback.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    chat_type = getattr(getattr(callback.message, "chat", None), "type", "private")
    if chat_type not in ("private", None):
        await callback.answer(loader.t("admin.totp_private_only", locale), show_alert=True)
        return
    try:
        ctx = await _ctx(data, callback.from_user.id)
        if ctx is None:
            await callback.answer(loader.t("admin.not_authorized", locale), show_alert=True)
            return
        secret = await make_admin_service(data).start_totp_enrollment(ctx)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await state.set_state(AdminPanel.awaiting_totp_enroll_code)
    await callback.answer()
    await callback.message.answer(loader.t("admin.totp_secret_shown", locale, secret=secret))


@router.message(AdminPanel.awaiting_totp_enroll_code, F.text & ~F.text.startswith("/"))
async def totp_enroll_code(message: Message, state: FSMContext, data: dict[str, Any]) -> None:
    if message.from_user is None or message.text is None:
        return
    locale = await _locale(data, message.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    try:
        ctx = await _ctx(data, message.from_user.id)
        if ctx is None:
            return
        await make_admin_service(data).confirm_totp_enrollment(ctx, message.text)
    except DomainError as exc:
        await message.answer(await _error_text(data, exc, locale))
        return
    await _mark_verified(state)
    await state.set_state(None)
    text, keyboard = await _menu_text(data, ctx, locale)
    await message.answer(loader.t("admin.totp_enroll_done", locale))
    await message.answer(text, reply_markup=keyboard)


@router.message(AdminPanel.awaiting_totp_code, F.text & ~F.text.startswith("/"))
async def totp_code_received(message: Message, state: FSMContext, data: dict[str, Any]) -> None:
    if message.from_user is None or message.text is None:
        return
    locale = await _locale(data, message.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    try:
        ctx = await _ctx(data, message.from_user.id)
        if ctx is None:
            return
        await make_admin_service(data).verify_totp(ctx, message.text)
    except DomainError as exc:
        await message.answer(await _error_text(data, exc, locale))
        return
    await _mark_verified(state)
    await state.set_state(None)
    text, keyboard = await _menu_text(data, ctx, locale)
    await message.answer(loader.t("admin.totp_verified", locale))
    await message.answer(text, reply_markup=keyboard)


@router.callback_query(F.data == "admin:menu", StateFilter("*"))
async def admin_menu(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    locale = await _locale(data, callback.from_user.id)
    try:
        ctx = await _ctx(data, callback.from_user.id)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    if ctx is None:
        await callback.answer(data["locale_loader"].t("admin.not_authorized", locale), show_alert=True)
        return
    if not await _gate_callback(callback, state, data, ctx, locale):
        return
    await callback.answer()
    text, keyboard = await _menu_text(data, ctx, locale)
    await callback.message.answer(text, reply_markup=keyboard)


# --- report queue ---------------------------------------------------------------------


async def _show_queue(message: Message, data: dict[str, Any], ctx: AdminContext, locale: str) -> None:
    loader: LocaleLoader = data["locale_loader"]
    try:
        views = await make_moderation_service(data).list_queue(ctx, limit=15)
    except DomainError as exc:
        await message.answer(await _error_text(data, exc, locale))
        return
    if not views:
        await message.answer(loader.t("admin.queue_empty", locale))
        return
    lines = [loader.t("admin.queue_title", locale)]
    rows: list[list[tuple[str, str]]] = []
    for rank, view in enumerate(views, start=1):
        reason = loader.t(f"report.reason_{view.report.reason_code}", locale)
        lines.append(
            loader.t(
                "admin.queue_item",
                locale,
                rank=rank,
                reason=reason,
                priority=view.priority_score,
                target=view.target_nickname,
            )
        )
        rows.append([(f"#{rank} {view.target_nickname}", f"admin:report:{view.report.id}")])
    rows.append([(loader.t("admin.back_menu", locale), "admin:menu")])
    await message.answer("\n".join(lines), reply_markup=keyboards.make_keyboard(rows))


@router.callback_query(F.data == "admin:queue", StateFilter("*"))
async def admin_queue(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    locale = await _locale(data, callback.from_user.id)
    ctx = await _ctx(data, callback.from_user.id)
    if ctx is None or not await _gate_callback(callback, state, data, ctx, locale):
        return
    await callback.answer()
    await _show_queue(callback.message, data, ctx, locale)


@router.callback_query(F.data.startswith("admin:report:"), StateFilter("*"))
async def admin_report(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message) or callback.data is None:
        return
    locale = await _locale(data, callback.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    ctx = await _ctx(data, callback.from_user.id)
    if ctx is None or not await _gate_callback(callback, state, data, ctx, locale):
        return
    report_id = callback.data.rsplit(":", 1)[1]
    service = make_moderation_service(data)
    try:
        view = await service.get_report(ctx, report_id)
        details = await service.report_details_text(ctx, view.report)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer()
    lines = [
        loader.t(
            "admin.report_detail",
            locale,
            reason=loader.t(f"report.reason_{view.report.reason_code}", locale),
            target=view.target_nickname,
            reporter=view.reporter_nickname,
            priority=view.priority_score,
            risk=view.report.risk_score,
            prior=view.prior_reports_24h,
            flagged=view.target_flagged_risk_7d,
        ),
        loader.t("admin.report_details", locale, text=details) if details else loader.t("admin.report_no_details", locale),
    ]
    if view.report.conversation_id:
        try:
            conversation_view, _alerted = await make_admin_service(data).view_conversation(
                ctx, view.report.conversation_id, limit=10
            )
            for item in conversation_view.messages:
                who = await _nickname(data, item.sender_id, locale)
                body = conversation_view.texts.get(item.id, f"[{item.content_type}]")
                lines.append(f"{who}: {body[:200]}")
        except DomainError:
            pass
    keyboard = keyboards.admin_report_actions_keyboard(loader, report_id, locale)
    await callback.message.answer("\n".join(lines), reply_markup=keyboard)
    if ctx.is_owner:
        await callback.message.answer(
            loader.t("admin.export_button", locale),
            reply_markup=keyboards.make_keyboard(
                [[(loader.t("admin.export_button", locale), f"admin:export:{view.report.target_user_id}")]]
            ),
        )


@router.callback_query(F.data.startswith("admin:act:"), StateFilter("*"))
async def admin_act_start(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message) or callback.data is None:
        return
    locale = await _locale(data, callback.from_user.id)
    ctx = await _ctx(data, callback.from_user.id)
    if ctx is None or not await _gate_callback(callback, state, data, ctx, locale):
        return
    parts = callback.data.split(":")
    decision, report_id = parts[2], parts[3]
    await state.set_state(AdminPanel.awaiting_action_reason)
    await state.update_data(pending_decision=decision, pending_report_id=report_id)
    await callback.answer()
    await callback.message.answer(data["locale_loader"].t("admin.reason_prompt", locale))


@router.message(AdminPanel.awaiting_action_reason, F.text & ~F.text.startswith("/"))
async def admin_act_reason(message: Message, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    if message.from_user is None or message.text is None:
        return
    locale = await _locale(data, message.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    ctx = await _ctx(data, message.from_user.id)
    if ctx is None or not await _gate_message(message, state, data, ctx, locale):
        return
    pending = await state.get_data()
    decision = pending.get("pending_decision")
    report_id = pending.get("pending_report_id")
    if not decision or not report_id:
        return
    service = make_moderation_service(data)
    try:
        report, _action = await service.decide_report(ctx, report_id, decision, message.text)
    except DomainError as exc:
        await message.answer(await _error_text(data, exc, locale))
        return
    await state.set_state(None)
    notice_map = {
        "warned": "admin.notice_warn",
        "suspended": "admin.notice_suspend",
        "banned": "admin.notice_ban",
    }
    if decision in notice_map:
        await _notify_user(bot, data, report.target_user_id, loader.t(notice_map[decision], locale))
    label_key = {"warned": "admin.act_warn", "suspended": "admin.act_suspend", "banned": "admin.act_ban", "dismissed": "admin.act_dismiss", "no_action": "admin.act_dismiss"}.get(decision, "admin.act_dismiss")
    await _notify_user(
        bot,
        data,
        report.reporter_id,
        loader.t("admin.report_decided", locale, decision=loader.t(label_key, locale)),
    )
    await message.answer(loader.t("admin.action_done", locale))
    await _show_queue(message, data, ctx, locale)


# --- photo review ---------------------------------------------------------------------


async def _show_next_photo(message: Message, data: dict[str, Any], ctx: AdminContext, locale: str) -> None:
    loader: LocaleLoader = data["locale_loader"]
    moderation = make_moderation_service(data)
    admin_service = make_admin_service(data)
    try:
        chat_photos = await moderation.pending_chat_photos(ctx, limit=1)
        if chat_photos:
            item = chat_photos[0]
            raw = await admin_service.get_chat_photo_bytes(ctx, item.id)
            caption = loader.t(
                "admin.photo_caption",
                locale,
                kind=loader.t("admin.photo_chat", locale),
                nickname=await _nickname(data, item.sender_id, locale),
                date=_date_text(item.created_at, locale),
            )
            await message.answer_photo(
                photo=BufferedInputFile(raw, filename="photo.jpg"),
                caption=caption,
                reply_markup=keyboards.admin_photo_keyboard(loader, "c", item.id, locale),
            )
            return
        verifications = await moderation.pending_verifications(ctx, limit=1)
        if verifications:
            item = verifications[0]
            raw = await admin_service.get_verification_photo_bytes(ctx, item.id)
            caption = loader.t(
                "admin.photo_caption",
                locale,
                kind=loader.t("admin.photo_verification", locale),
                nickname=await _nickname(data, item.user_id, locale),
                date=_date_text(item.created_at, locale),
            )
            await message.answer_photo(
                photo=BufferedInputFile(raw, filename="photo.jpg"),
                caption=caption,
                reply_markup=keyboards.admin_photo_keyboard(loader, "v", item.id, locale),
            )
            return
        profile_photos = await moderation.pending_profile_photos(ctx, limit=1)
        if profile_photos:
            item = profile_photos[0]
            raw = await admin_service.get_profile_photo_bytes(ctx, item.id)
            caption = loader.t(
                "admin.photo_caption",
                locale,
                kind=loader.t("admin.photo_profile", locale),
                nickname=await _nickname(data, item.user_id, locale),
                date=_date_text(item.created_at, locale),
            )
            await message.answer_photo(
                photo=BufferedInputFile(raw, filename="photo.jpg"),
                caption=caption,
                reply_markup=keyboards.admin_photo_keyboard(loader, "p", item.id, locale),
            )
            return
    except DomainError as exc:
        await message.answer(await _error_text(data, exc, locale))
        return
    await message.answer(loader.t("admin.photos_empty", locale))


@router.callback_query(F.data == "admin:photos", StateFilter("*"))
async def admin_photos(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    locale = await _locale(data, callback.from_user.id)
    ctx = await _ctx(data, callback.from_user.id)
    if ctx is None or not await _gate_callback(callback, state, data, ctx, locale):
        return
    await callback.answer()
    await _show_next_photo(callback.message, data, ctx, locale)


@router.callback_query(F.data.startswith("admin:ph:"), StateFilter("*"))
async def admin_photo_decide(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message) or callback.data is None:
        return
    locale = await _locale(data, callback.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    ctx = await _ctx(data, callback.from_user.id)
    if ctx is None or not await _gate_callback(callback, state, data, ctx, locale):
        return
    parts = callback.data.split(":")
    kind_code, approve_raw, item_id = parts[2], parts[3], parts[4]
    approve = approve_raw == "1"
    moderation = make_moderation_service(data)
    try:
        if kind_code == "c":
            result = await moderation.decide_chat_photo(ctx, item_id, approve=approve)
            target_user_id = result.sender_id
            if approve and result.message.status == "held_consent":
                blurred = await make_chat_service(data).get_blurred_photo_bytes(item_id)
                if blurred:
                    try:
                        chat_id = await recipient_telegram_id(data, result.recipient_id)
                        await bot.send_photo(
                            chat_id,
                            photo=BufferedInputFile(blurred, filename="photo.jpg"),
                            caption=loader.t("chat.photo_notice", locale),
                            reply_markup=keyboards.photo_consent_keyboard(loader, item_id, locale),
                            protect_content=True,
                        )
                    except Exception as exc:  # noqa: BLE001
                        log.warning("review-approved blurred photo failed", extra={"fields": {"error_type": type(exc).__name__}})
            notice_key = "admin.photo_decided_approved" if approve else "admin.photo_decided_rejected"
            await _notify_user(bot, data, target_user_id, loader.t(notice_key, locale))
        elif kind_code == "v":
            attempt = await moderation.decide_verification(ctx, item_id, approve=approve)
            notice_key = "admin.photo_decided_approved" if approve else "admin.photo_decided_rejected"
            await _notify_user(bot, data, attempt.user_id, loader.t(notice_key, locale))
        elif kind_code == "p":
            photo = await make_registration_service(data).users.get_photo(item_id)
            target_user_id = photo.user_id if photo else None
            await moderation.decide_profile_photo(ctx, item_id, approve=approve)
            if target_user_id:
                notice_key = "admin.photo_decided_approved" if approve else "admin.photo_decided_rejected"
                await _notify_user(bot, data, target_user_id, loader.t(notice_key, locale))
        else:
            raise DomainError("photo_no_longer_available")
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer()
    await _show_next_photo(callback.message, data, ctx, locale)


# --- appeals (admin side) ----------------------------------------------------------------


async def _show_appeals(message: Message, data: dict[str, Any], ctx: AdminContext, locale: str) -> None:
    loader: LocaleLoader = data["locale_loader"]
    try:
        views = await make_moderation_service(data).list_appeals(ctx, limit=15)
    except DomainError as exc:
        await message.answer(await _error_text(data, exc, locale))
        return
    if not views:
        await message.answer(loader.t("admin.appeals_empty", locale))
        return
    lines = [loader.t("admin.appeals_title", locale)]
    rows: list[list[tuple[str, str]]] = []
    for rank, view in enumerate(views, start=1):
        lines.append(f"#{rank} — {view.appellant_nickname}")
        rows.append([(f"#{rank} {view.appellant_nickname}", f"admin:appeal:{view.appeal.id}")])
    rows.append([(loader.t("admin.back_menu", locale), "admin:menu")])
    await message.answer("\n".join(lines), reply_markup=keyboards.make_keyboard(rows))


@router.callback_query(F.data == "admin:appeals", StateFilter("*"))
async def admin_appeals(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    locale = await _locale(data, callback.from_user.id)
    ctx = await _ctx(data, callback.from_user.id)
    if ctx is None or not await _gate_callback(callback, state, data, ctx, locale):
        return
    await callback.answer()
    await _show_appeals(callback.message, data, ctx, locale)


@router.callback_query(F.data.startswith("admin:appeal:"), StateFilter("*"))
async def admin_appeal_detail(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message) or callback.data is None:
        return
    locale = await _locale(data, callback.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    ctx = await _ctx(data, callback.from_user.id)
    if ctx is None or not await _gate_callback(callback, state, data, ctx, locale):
        return
    appeal_id = callback.data.rsplit(":", 1)[1]
    moderation = make_moderation_service(data)
    appeal = await moderation.admins.get_appeal(appeal_id)
    if appeal is None:
        await callback.answer(loader.t("error.appeal_not_found", locale), show_alert=True)
        return
    reason = await moderation._decrypt_for_owner(appeal.user_id, appeal.reason_enc)
    lines = [
        loader.t("admin.appeal_from", locale, name=await _nickname(data, appeal.user_id, locale)),
        loader.t("admin.appeal_reason", locale, text=reason or ""),
    ]
    await callback.answer()
    await callback.message.answer(
        "\n".join(lines),
        reply_markup=keyboards.admin_appeal_keyboard(loader, appeal_id, locale),
    )


@router.callback_query(F.data.startswith("admin:apd:"), StateFilter("*"))
async def admin_appeal_decide(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message) or callback.data is None:
        return
    locale = await _locale(data, callback.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    ctx = await _ctx(data, callback.from_user.id)
    if ctx is None or not await _gate_callback(callback, state, data, ctx, locale):
        return
    parts = callback.data.split(":")
    accept = parts[2] == "1"
    appeal_id = parts[3]
    try:
        appeal = await make_moderation_service(data).decide_appeal(ctx, appeal_id, accept=accept)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer()
    notice_key = "admin.notice_restored" if accept else "admin.notice_appeal_rejected"
    await _notify_user(bot, data, appeal.user_id, loader.t(notice_key, locale))
    await callback.message.answer(loader.t("admin.appeal_decided", locale))
    await _show_appeals(callback.message, data, ctx, locale)


# --- search / stats / broadcast / audit / admins / export ---------------------------------------


@router.callback_query(F.data == "admin:search", StateFilter("*"))
async def admin_search_start(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    locale = await _locale(data, callback.from_user.id)
    ctx = await _ctx(data, callback.from_user.id)
    if ctx is None or not await _gate_callback(callback, state, data, ctx, locale):
        return
    await state.set_state(AdminPanel.awaiting_message_search)
    await callback.answer()
    await callback.message.answer(data["locale_loader"].t("admin.search_prompt", locale))


@router.message(AdminPanel.awaiting_message_search, F.text & ~F.text.startswith("/"))
async def admin_search_query(message: Message, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    if message.from_user is None or message.text is None:
        return
    locale = await _locale(data, message.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    ctx = await _ctx(data, message.from_user.id)
    if ctx is None or not await _gate_message(message, state, data, ctx, locale):
        return
    try:
        hits, alerted = await make_admin_service(data).search_messages(ctx, message.text)
    except DomainError as exc:
        await message.answer(await _error_text(data, exc, locale))
        return
    await state.set_state(None)
    if not hits:
        await message.answer(loader.t("admin.search_none", locale))
    else:
        lines = [loader.t("admin.search_results", locale, count=len(hits))]
        for hit in hits:
            lines.append(
                loader.t(
                    "admin.search_hit",
                    locale,
                    nickname=hit.sender_nickname,
                    date=_date_text(hit.message.created_at, locale),
                    snippet=hit.snippet,
                )
            )
        await message.answer("\n".join(lines))
    if alerted:
        await _alert_owners(bot, data, ctx, locale)


@router.callback_query(F.data == "admin:stats", StateFilter("*"))
async def admin_stats(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    locale = await _locale(data, callback.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    ctx = await _ctx(data, callback.from_user.id)
    if ctx is None or not await _gate_callback(callback, state, data, ctx, locale):
        return
    try:
        stats = await make_admin_service(data).stats(ctx)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer()

    def num(value: int) -> object:
        return to_persian_digits(value) if locale == "fa" else value

    keys = [
        "admin.stats_total_users",
        "admin.stats_active_users",
        "admin.stats_active_profiles",
        "admin.stats_new_reports",
        "admin.stats_pending_appeals",
        "admin.stats_pending_photos",
        "admin.stats_flagged_24h",
        "admin.stats_active_conversations",
        "admin.stats_audit_24h",
    ]
    stat_keys = [
        "total_users",
        "active_users",
        "active_profiles",
        "new_reports",
        "pending_appeals",
        "pending_photos",
        "flagged_messages_24h",
        "active_conversations",
        "audit_actions_24h",
    ]
    lines = [loader.t("admin.stats_title", locale)]
    for label_key, stat_key in zip(keys, stat_keys, strict=True):
        lines.append(loader.t(label_key, locale, value=num(stats.get(stat_key, 0))))
    await callback.message.answer("\n".join(lines))


@router.callback_query(F.data == "admin:broadcast", StateFilter("*"))
async def admin_broadcast_start(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    locale = await _locale(data, callback.from_user.id)
    ctx = await _ctx(data, callback.from_user.id)
    if ctx is None or not await _gate_callback(callback, state, data, ctx, locale):
        return
    await state.set_state(AdminPanel.awaiting_broadcast_text)
    await callback.answer()
    await callback.message.answer(data["locale_loader"].t("admin.broadcast_prompt", locale))


@router.message(AdminPanel.awaiting_broadcast_text, F.text & ~F.text.startswith("/"))
async def admin_broadcast_text(message: Message, state: FSMContext, data: dict[str, Any]) -> None:
    if message.from_user is None or message.text is None:
        return
    locale = await _locale(data, message.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    ctx = await _ctx(data, message.from_user.id)
    if ctx is None or not await _gate_message(message, state, data, ctx, locale):
        return
    try:
        broadcast = await make_admin_service(data).create_broadcast(ctx, message.text)
    except DomainError as exc:
        await message.answer(await _error_text(data, exc, locale))
        return
    await state.set_state(None)
    await message.answer(
        loader.t("admin.broadcast_queued", locale, count=len(broadcast.recipient_user_ids or []))
    )


@router.callback_query(F.data == "admin:audit", StateFilter("*"))
async def admin_audit(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    locale = await _locale(data, callback.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    ctx = await _ctx(data, callback.from_user.id)
    if ctx is None or not await _gate_callback(callback, state, data, ctx, locale):
        return
    try:
        entries = await make_admin_service(data).list_audit(ctx, limit=15)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer()
    if not entries:
        await callback.message.answer(loader.t("admin.audit_empty", locale))
        return
    lines = [loader.t("admin.audit_title", locale)]
    for entry in entries:
        lines.append(
            loader.t(
                "admin.audit_line",
                locale,
                date=_date_text(entry.created_at, locale),
                action=entry.action,
                role=entry.actor_role,
            )
        )
    await callback.message.answer("\n".join(lines))


@router.callback_query(F.data == "admin:admins", StateFilter("*"))
async def admin_admins(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    locale = await _locale(data, callback.from_user.id)
    ctx = await _ctx(data, callback.from_user.id)
    if ctx is None or not await _gate_callback(callback, state, data, ctx, locale):
        return
    await callback.answer()
    await _show_admins(callback.message, data, ctx, locale)


async def _show_admins(message: Message, data: dict[str, Any], ctx: AdminContext, locale: str) -> None:
    loader: LocaleLoader = data["locale_loader"]
    try:
        admins = await make_admin_service(data).list_admins(ctx)
    except DomainError as exc:
        await message.answer(await _error_text(data, exc, locale))
        return
    if not admins:
        await message.answer(loader.t("admin.admins_empty", locale))
        return
    lines = [loader.t("admin.admins_title", locale)]
    rows: list[list[tuple[str, str]]] = []
    for admin in admins:
        state_text = "active" if admin.is_active else "disabled"
        lines.append(
            loader.t(
                "admin.admin_line",
                locale,
                role=admin.role,
                state=state_text,
                user=await _nickname(data, admin.user_id, locale),
            )
        )
        toggle_key = "admin.admin_enable" if not admin.is_active else "admin.admin_disable"
        toggle_code = "e" if not admin.is_active else "d"
        rows.append(
            [
                (loader.t(toggle_key, locale), f"admin:adm:{toggle_code}:{admin.id}"),
                (loader.t("admin.admin_reset_totp", locale), f"admin:adm:r:{admin.id}"),
            ]
        )
    await message.answer("\n".join(lines), reply_markup=keyboards.make_keyboard(rows))


@router.callback_query(F.data.startswith("admin:adm:"), StateFilter("*"))
async def admin_admin_action(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message) or callback.data is None:
        return
    locale = await _locale(data, callback.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    ctx = await _ctx(data, callback.from_user.id)
    if ctx is None or not await _gate_callback(callback, state, data, ctx, locale):
        return
    parts = callback.data.split(":")
    code, target_admin_id = parts[2], parts[3]
    service = make_admin_service(data)
    try:
        if code == "r":
            await service.reset_totp(ctx, target_admin_id)
        else:
            await service.set_admin_active(ctx, target_admin_id, active=(code == "e"))
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer(loader.t("admin.admin_action_done", locale))
    await _show_admins(callback.message, data, ctx, locale)


@router.callback_query(F.data.startswith("admin:export:"), StateFilter("*"))
async def admin_export_start(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message) or callback.data is None:
        return
    locale = await _locale(data, callback.from_user.id)
    ctx = await _ctx(data, callback.from_user.id)
    if ctx is None or not await _gate_callback(callback, state, data, ctx, locale):
        return
    await state.set_state(AdminPanel.awaiting_export_reason)
    await state.update_data(export_target_user_id=callback.data.rsplit(":", 1)[1])
    await callback.answer()
    await callback.message.answer(data["locale_loader"].t("admin.export_reason_prompt", locale))


@router.message(AdminPanel.awaiting_export_reason, F.text & ~F.text.startswith("/"))
async def admin_export_reason(message: Message, state: FSMContext, data: dict[str, Any]) -> None:
    if message.from_user is None or message.text is None:
        return
    locale = await _locale(data, message.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    ctx = await _ctx(data, message.from_user.id)
    if ctx is None or not await _gate_message(message, state, data, ctx, locale):
        return
    target_user_id = (await state.get_data()).get("export_target_user_id")
    if not target_user_id:
        return
    try:
        exported = await make_admin_service(data).export_user_data(ctx, target_user_id, message.text)
    except DomainError as exc:
        await message.answer(await _error_text(data, exc, locale))
        return
    await state.set_state(None)
    raw = json.dumps(exported, ensure_ascii=False, indent=2).encode()
    await message.answer_document(
        document=BufferedInputFile(raw, filename="user-export.json"),
        caption=loader.t("admin.export_caption", locale),
    )



# --- Stars payments & refunds (Phase 6; owner only, TOTP session gate) ------


def _payment_date(value: datetime, locale: str) -> str:
    day = value.date()
    formatted = format_jalali_date(day)
    return to_persian_digits(formatted) if locale == "fa" else formatted


@router.callback_query(F.data == "admin:payments", StateFilter("*"))
async def admin_payments(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    locale = await _locale(data, callback.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    ctx = await _ctx(data, callback.from_user.id)
    if ctx is None or not await _gate_callback(callback, state, data, ctx, locale):
        return
    if ctx.role != "owner":
        await callback.answer(loader.t("error.admin_forbidden", locale), show_alert=True)
        return
    from dating_bot.interfaces.telegram.formatting import make_payment_service

    transactions = await make_payment_service(data).payments.list_recent_transactions(limit=10)
    await callback.answer()
    if not transactions:
        await callback.message.answer(loader.t("admin.payments_empty", locale))
        return
    lines = [loader.t("admin.payments_title", locale)]
    rows: list[list[tuple[str, str]]] = []
    for transaction in transactions:
        amount = to_persian_digits(transaction.amount_stars) if locale == "fa" else transaction.amount_stars
        status_text = loader.t(f"admin.payment_status_{transaction.status}", locale)
        lines.append(
            loader.t(
                "admin.payment_line",
                locale,
                amount=amount,
                status=status_text,
                date=_payment_date(transaction.created_at, locale),
            )
        )
        if transaction.status == "completed":
            rows.append(
                [
                    (
                        loader.t("admin.payment_refund_button", locale, amount=amount),
                        f"admin:payrefund:{transaction.id}",
                    )
                ]
            )
    rows.append([(loader.t("admin.back_menu", locale), "admin:menu")])
    await callback.message.answer("\n".join(lines), reply_markup=keyboards.make_keyboard(rows))


@router.callback_query(F.data.startswith("admin:payrefund:"), StateFilter("*"))
async def admin_payment_refund_confirm(
    callback: CallbackQuery, state: FSMContext, data: dict[str, Any]
) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    locale = await _locale(data, callback.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    ctx = await _ctx(data, callback.from_user.id)
    if ctx is None or not await _gate_callback(callback, state, data, ctx, locale):
        return
    if ctx.role != "owner":
        await callback.answer(loader.t("error.admin_forbidden", locale), show_alert=True)
        return
    transaction_id = (callback.data or "").rsplit(":", 1)[1]
    from dating_bot.interfaces.telegram.formatting import make_payment_service

    transaction = await make_payment_service(data).payments.get_transaction(transaction_id)
    if transaction is None or transaction.status != "completed":
        await callback.answer(loader.t("error.transaction_not_found", locale), show_alert=True)
        return
    amount = to_persian_digits(transaction.amount_stars) if locale == "fa" else transaction.amount_stars
    keyboard = keyboards.make_keyboard(
        [
            [
                (
                    loader.t("admin.payment_refund_button", locale, amount=amount),
                    f"admin:payrefund_yes:{transaction.id}",
                )
            ],
            [(loader.t("admin.back_menu", locale), "admin:menu")],
        ]
    )
    await callback.answer()
    await callback.message.answer(
        loader.t("admin.payment_refund_confirm", locale, amount=amount), reply_markup=keyboard
    )


@router.callback_query(F.data.startswith("admin:payrefund_yes:"), StateFilter("*"))
async def admin_payment_refund_done(
    callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot
) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    locale = await _locale(data, callback.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    ctx = await _ctx(data, callback.from_user.id)
    if ctx is None or not await _gate_callback(callback, state, data, ctx, locale):
        return
    if ctx.role != "owner":
        await callback.answer(loader.t("error.admin_forbidden", locale), show_alert=True)
        return
    transaction_id = (callback.data or "").rsplit(":", 1)[1]
    from dating_bot.interfaces.telegram.formatting import make_payment_service

    payments = make_payment_service(data)
    try:
        transaction = await payments.refund_transaction(bot, transaction_id)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    admin_service = make_admin_service(data)
    await admin_service.audit(
        ctx,
        "payment_refund",
        target_type="transaction",
        target_id=transaction.id,
        details={"amount_stars": transaction.amount_stars, "charge_id": transaction.telegram_payment_charge_id},
    )
    await data["session"].commit()
    await callback.answer()
    await callback.message.answer(loader.t("admin.payment_refunded_done", locale))
