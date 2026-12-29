"""Discovery flow (Phase 3): /discover cards, like/pass/block/report,
like-with-message, and the /matches list."""

from __future__ import annotations

import logging
from typing import Any

from aiogram import Bot, F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from dating_bot.domain.enums import UserState
from dating_bot.domain.errors import DomainError
from dating_bot.interfaces.telegram import keyboards
from dating_bot.interfaces.telegram.formatting import (
    answer_domain_error,
    build_discovery_card,
    make_discovery_service,
    make_matching_service,
    make_payment_service,
    make_registration_service,
    send_profile,
)
from dating_bot.interfaces.telegram.notifications import deliver_pending_outbox
from dating_bot.interfaces.telegram.states import Discovery
from dating_bot.services.matching_service import LikeResult, ReportService
from dating_bot.shared.locales import LocaleLoader
from dating_bot.shared.persian import format_jalali_date

log = logging.getLogger(__name__)
router = Router(name="discovery")


async def _current_user(data: dict[str, Any], telegram_id: int):
    return await make_registration_service(data).users.get_user_by_telegram_id(telegram_id)


async def _locale(data: dict[str, Any], user: Any) -> str:
    loader: LocaleLoader = data["locale_loader"]
    locale = getattr(user, "locale", None) or "fa"
    return locale if locale in loader.available_locales() else "fa"


async def _show_next_candidate(
    message: Message, state: FSMContext, data: dict[str, Any], user: Any, locale: str
) -> None:
    loader: LocaleLoader = data["locale_loader"]
    registration = make_registration_service(data)
    await registration.touch(user)
    try:
        candidate = await make_discovery_service(data).get_next_candidate(user.id)
    except DomainError as exc:
        if exc.code == "profile_not_active":
            await send_profile(message, data, user.id, locale)
            return
        await answer_domain_error(message, exc, data, locale)
        return
    if candidate is None:
        await state.clear()
        await local_answer(message, loader.t("discover.empty", locale))
        return
    viewer_profile = await registration.get_profile(user.id)
    text = await build_discovery_card(data, candidate, viewer_profile, locale)
    await state.set_state(Discovery.browsing)
    await state.update_data(current_target_user_id=candidate.user_id)
    can_undo = await make_payment_service(data).has_feature(user.id, "undo_like")
    keyboard = keyboards.discovery_keyboard(loader, locale, can_undo=can_undo)
    if candidate.primary_photo_key:
        try:
            photo_bytes = await data["photos_storage"].get(candidate.primary_photo_key)
            await message.answer_photo(
                photo=BufferedInputFile(photo_bytes, filename="photo.jpg"),
                caption=text,
                reply_markup=keyboard,
            )
            return
        except Exception:  # noqa: BLE001 - fall back to the text card
            log.warning(
                "candidate photo unavailable; showing text card",
                extra={"fields": {"object_key": candidate.primary_photo_key}},
            )
    await local_answer(message, text, reply_markup=keyboard)


async def local_answer(message: Message, text: str, reply_markup: Any = None) -> None:
    if reply_markup is not None:
        await message.answer(text, reply_markup=reply_markup)
    else:
        await message.answer(text)


async def _require_active_user(data: dict[str, Any], telegram_id: int, message: Message) -> Any | None:
    """Return the user or send the right explanation; None means stop."""
    loader: LocaleLoader = data["locale_loader"]
    user = await _current_user(data, telegram_id)
    if user is None:
        await message.answer(loader.t("error.account_not_found"))
        return None
    if user.state in (UserState.SUSPENDED, UserState.BANNED, UserState.DELETED):
        await message.answer(loader.t("account.suspended", await _locale(data, user)))
        return None
    return user


@router.message(Command("discover"))
async def cmd_discover(message: Message, state: FSMContext, data: dict[str, Any]) -> None:
    if message.from_user is None:
        return
    user = await _require_active_user(data, message.from_user.id, message)
    if user is None:
        return
    locale = await _locale(data, user)
    profile = await make_registration_service(data).get_profile(user.id)
    if profile is None or profile.status != "active":
        await send_profile(message, data, user.id, locale)
        return
    await _show_next_candidate(message, state, data, user, locale)


@router.callback_query(F.data == "discover:open")
async def discover_open(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    user = await _require_active_user(data, callback.from_user.id, callback.message)
    if user is None:
        return
    locale = await _locale(data, user)
    profile = await make_registration_service(data).get_profile(user.id)
    await callback.answer()
    if profile is None or profile.status != "active":
        await send_profile(callback.message, data, user.id, locale)
        return
    await _show_next_candidate(callback.message, state, data, user, locale)


@router.callback_query(F.data == "discover:next", StateFilter("*"))
async def discover_next(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    user = await _current_user(data, callback.from_user.id)
    if user is None:
        return
    await callback.answer()
    await _show_next_candidate(callback.message, state, data, user, await _locale(data, user))


async def _target_id(state: FSMContext) -> str | None:
    return (await state.get_data()).get("current_target_user_id")


async def _handle_like_result(
    message: Message,
    state: FSMContext,
    data: dict[str, Any],
    user: Any,
    target_id: str,
    result: LikeResult,
    bot: Bot,
    locale: str,
) -> None:
    loader: LocaleLoader = data["locale_loader"]
    if result.match_created:
        target_profile = await make_registration_service(data).get_profile(target_id)
        nickname = target_profile.nickname if target_profile and target_profile.nickname else ""
        await message.answer(loader.t("discover.match_found", locale, nickname=nickname))
        try:
            await deliver_pending_outbox(
                data["settings"], data["session_factory"], bot, limit=5, recipient_user_id=target_id
            )
        except Exception as exc:  # noqa: BLE001 - worker cron is the fallback
            log.warning(
                "inline outbox delivery failed; worker will retry",
                extra={"fields": {"error_type": type(exc).__name__}},
            )
    else:
        await message.answer(loader.t("discover.liked", locale))
    await _show_next_candidate(message, state, data, user, locale)


async def _callback_like(
    callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot, *, with_message: bool
) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    user = await _current_user(data, callback.from_user.id)
    target_id = await _target_id(state)
    if user is None or target_id is None:
        await callback.answer(show_alert=True)
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    if with_message:
        await state.set_state(Discovery.awaiting_intro)
        await callback.answer()
        await callback.message.answer(
            loader.t("discover.intro_ask", locale, max=data["settings"].intro_message_max_length)
        )
        return
    try:
        result = await make_matching_service(data).create_like(user.id, target_id, kind="like")
    except DomainError as exc:
        try:
            text = loader.t(exc.message_key, locale, **exc.params)
        except (KeyError, IndexError, ValueError):
            text = loader.t("error.generic", locale)
        await callback.answer(text, show_alert=True)
        return
    await callback.answer()
    await _handle_like_result(callback.message, state, data, user, target_id, result, bot, locale)


@router.callback_query(F.data == "discover:like", Discovery.browsing)
async def discover_like(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    await _callback_like(callback, state, data, bot, with_message=False)


@router.callback_query(F.data == "discover:like_message", Discovery.browsing)
async def discover_like_message(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    await _callback_like(callback, state, data, bot, with_message=True)


@router.message(Discovery.awaiting_intro, F.text)
async def intro_received(message: Message, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    if message.from_user is None or message.text is None:
        return
    user = await _current_user(data, message.from_user.id)
    target_id = await _target_id(state)
    if user is None or target_id is None:
        return
    locale = await _locale(data, user)
    try:
        result = await make_matching_service(data).create_like(
            user.id, target_id, kind="like_with_message", intro_message=message.text
        )
    except DomainError as exc:
        await answer_domain_error(message, exc, data, locale)
        return
    await state.set_state(Discovery.browsing)
    await _handle_like_result(message, state, data, user, target_id, result, bot, locale)


@router.callback_query(F.data == "discover:undo", Discovery.browsing)
async def discover_undo(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    user = await _current_user(data, callback.from_user.id)
    if user is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    target_id = await _target_id(state)
    if target_id is None:
        await callback.answer(loader.t("error.like_not_found", locale), show_alert=True)
        return
    try:
        await make_matching_service(data).undo_like(user.id, target_id)
    except DomainError as exc:
        await callback.answer(loader.t(exc.message_key, locale, **exc.params), show_alert=True)
        return
    await callback.answer(loader.t("discover.undo_done", locale))
    await _show_next_candidate(callback.message, state, data, user, locale)


@router.callback_query(F.data == "discover:pass", Discovery.browsing)
async def discover_pass(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    user = await _current_user(data, callback.from_user.id)
    if user is None:
        return
    await callback.answer(data["locale_loader"].t("discover.passed", await _locale(data, user)))
    await _show_next_candidate(callback.message, state, data, user, await _locale(data, user))


@router.callback_query(F.data == "discover:block", Discovery.browsing)
async def discover_block(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    user = await _current_user(data, callback.from_user.id)
    target_id = await _target_id(state)
    if user is None or target_id is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    try:
        await make_matching_service(data).block_user(user.id, target_id)
    except DomainError as exc:
        try:
            text = loader.t(exc.message_key, locale, **exc.params)
        except (KeyError, IndexError, ValueError):
            text = loader.t("error.generic", locale)
        await callback.answer(text, show_alert=True)
        return
    await callback.answer()
    await callback.message.answer(loader.t("discover.blocked_notice", locale))
    await _show_next_candidate(callback.message, state, data, user, locale)


@router.callback_query(F.data == "discover:report", Discovery.browsing)
async def discover_report(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    user = await _current_user(data, callback.from_user.id)
    if user is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    await state.set_state(Discovery.report_reason)
    await callback.answer()
    await callback.message.answer(
        loader.t("report.reason_ask", locale),
        reply_markup=keyboards.report_reason_keyboard(loader, locale),
    )


@router.callback_query(F.data.startswith("report:"), Discovery.report_reason)
async def report_reason_chosen(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message) or callback.data is None:
        return
    user = await _current_user(data, callback.from_user.id)
    target_id = await _target_id(state)
    if user is None or target_id is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    reason = callback.data.split(":", 1)[1]
    try:
        await ReportService(data["session"], data["settings"]).create_report(user.id, target_id, reason)
    except DomainError as exc:
        try:
            text = loader.t(exc.message_key, locale, **exc.params)
        except (KeyError, IndexError, ValueError):
            text = loader.t("error.generic", locale)
        await callback.answer(text, show_alert=True)
        return
    await callback.answer(loader.t("report.thanks", locale))
    await callback.message.answer(loader.t("report.thanks", locale))
    await _show_next_candidate(callback.message, state, data, user, locale)


@router.message(Command("matches"))
async def cmd_matches(message: Message, data: dict[str, Any]) -> None:
    if message.from_user is None:
        return
    user = await _current_user(data, message.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    if user is None:
        await message.answer(loader.t("error.account_not_found"))
        return
    locale = await _locale(data, user)
    registration = make_registration_service(data)
    conversations = await make_matching_service(data).list_conversations(user.id)
    if not conversations:
        await message.answer(loader.t("matches.empty", locale))
        return
    lines = [loader.t("matches.title", locale)]
    items: list[tuple[str, str]] = []
    for conversation in conversations[:20]:
        other_id = conversation.user_b_id if conversation.user_a_id == user.id else conversation.user_a_id
        other = await registration.get_profile(other_id)
        nickname = other.nickname if other and other.nickname else loader.t("common.empty", locale)
        created = conversation.created_at.date() if conversation.created_at else None
        date_text = format_jalali_date(created) if (created and locale == "fa") else (created.isoformat() if created else "")
        lines.append(loader.t("matches.item", locale, nickname=nickname, date=date_text))
        items.append((conversation.id, nickname))
    await message.answer("\n".join(lines), reply_markup=keyboards.conversations_keyboard(loader, items, locale))
