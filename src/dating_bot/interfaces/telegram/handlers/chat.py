"""Anonymous relay chat (Phase 4).

Users write to the bot; the bot relays to the matched counterpart.
The counterpart's Telegram id/username is never shown — the only
exception is an accepted contact exchange.  Photos are blurred until
the receiver consents, and every relay passes the safety scanner and
rate limits in ChatService first.
"""

from __future__ import annotations

import io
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
    make_chat_service,
    make_matching_service,
    make_registration_service,
    recipient_telegram_id,
)
from dating_bot.interfaces.telegram.states import Chat
from dating_bot.services.matching_service import ReportService
from dating_bot.shared.locales import LocaleLoader

log = logging.getLogger(__name__)
router = Router(name="chat")


async def _current_user(data: dict[str, Any], telegram_id: int):
    return await make_registration_service(data).users.get_user_by_telegram_id(telegram_id)


async def _locale(data: dict[str, Any], user: Any) -> str:
    loader: LocaleLoader = data["locale_loader"]
    locale = getattr(user, "locale", None) or "fa"
    return locale if locale in loader.available_locales() else "fa"


async def _require_user(data: dict[str, Any], telegram_id: int, message: Message) -> Any | None:
    loader: LocaleLoader = data["locale_loader"]
    user = await _current_user(data, telegram_id)
    if user is None:
        await message.answer(loader.t("error.account_not_found"))
        return None
    if user.state in (UserState.SUSPENDED, UserState.BANNED, UserState.DELETED):
        await message.answer(loader.t("account.suspended", await _locale(data, user)))
        return None
    return user


async def _error_text(data: dict[str, Any], exc: DomainError, locale: str) -> str:
    loader: LocaleLoader = data["locale_loader"]
    try:
        return loader.t(exc.message_key, locale, **exc.params)
    except (KeyError, IndexError, ValueError):
        return loader.t("error.generic", locale)


async def _notify(bot: Bot, data: dict[str, Any], user_id: str, text: str, reply_markup: Any = None) -> None:
    """Best-effort direct message to a user by internal id (never raises)."""
    try:
        chat_id = await recipient_telegram_id(data, user_id)
        await bot.send_message(chat_id, text, reply_markup=reply_markup)
    except Exception as exc:  # noqa: BLE001 - recipient may have blocked the bot
        log.warning("recipient notification failed", extra={"fields": {"error_type": type(exc).__name__}})


async def _conversation_id(state: FSMContext) -> str | None:
    return (await state.get_data()).get("conversation_id")


async def _open_chat_view(
    message: Message, state: FSMContext, data: dict[str, Any], user: Any, conversation_id: str, locale: str
) -> None:
    loader: LocaleLoader = data["locale_loader"]
    service = make_chat_service(data)
    try:
        history = await service.list_history(conversation_id, user.id)
        prompts = await service.get_starter_prompts(conversation_id, user.id)
    except DomainError as exc:
        await answer_domain_error(message, exc, data, locale)
        return
    await state.set_state(Chat.in_chat)
    await state.update_data(conversation_id=conversation_id)

    lines = [loader.t("chat.title", locale), loader.t("chat.open_hint", locale), "", loader.t("chat.owner_notice", locale)]
    if history:
        lines += ["", loader.t("chat.history_title", locale)]
        users_repo = make_registration_service(data).users
        for item in history:
            who = loader.t("chat.history_mine", locale) if item.sender_id == user.id else loader.t("chat.history_other", locale)
            if item.content_type == "text" and item.body_enc:
                try:
                    cipher = await users_repo.user_cipher(item.sender_id)
                    lines.append(f"{who}: {cipher.decrypt(item.body_enc)}")
                except Exception:  # noqa: BLE001 - undecryptable history row, show placeholder
                    lines.append(f"{who}: …")
            elif item.content_type == "photo":
                lines.append(f"{who}: {loader.t('chat.history_photo', locale)}")
            elif item.content_type == "voice":
                lines.append(f"{who}: {loader.t('chat.history_voice', locale)}")
            elif item.content_type == "sticker":
                lines.append(f"{who}: {loader.t('chat.history_sticker', locale)}")
    else:
        lines += ["", loader.t("chat.empty", locale)]
    if prompts:
        lines += ["", loader.t("chat.starter_title", locale)]
        reference = None
        from dating_bot.interfaces.telegram.formatting import make_reference_repository, ref_label

        reference = make_reference_repository(data)
        tags = {tag.code: tag for tag in await reference.list_tags()}
        for kind, value in prompts:
            if kind == "common_interest" and value:
                tag = tags.get(value)
                label = ref_label(tag.label_fa, tag.label_en, locale) if tag else value
                lines.append(loader.t("chat.starter_common_interest", locale, item=label))
            else:
                lines.append(loader.t(f"chat.starter_{kind}", locale))
    await message.answer("\n".join(lines), reply_markup=keyboards.chat_keyboard(loader, locale))


@router.message(Command("chats"))
async def cmd_chats(message: Message, data: dict[str, Any]) -> None:
    if message.from_user is None:
        return
    user = await _require_user(data, message.from_user.id, message)
    if user is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    conversations = await make_matching_service(data).list_conversations(user.id)
    if not conversations:
        await message.answer(loader.t("matches.empty", locale))
        return
    registration = make_registration_service(data)
    items: list[tuple[str, str]] = []
    for conversation in conversations[:20]:
        other_id = conversation.user_b_id if conversation.user_a_id == user.id else conversation.user_a_id
        profile = await registration.get_profile(other_id)
        nickname = profile.nickname if profile and profile.nickname else loader.t("common.empty", locale)
        items.append((conversation.id, nickname))
    await message.answer(
        loader.t("matches.title", locale),
        reply_markup=keyboards.conversations_keyboard(loader, items, locale),
    )


@router.callback_query(F.data.startswith("chat:open:"), StateFilter("*"))
async def chat_open(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message) or callback.data is None:
        return
    user = await _current_user(data, callback.from_user.id)
    if user is None:
        return
    conversation_id = callback.data.split(":", 2)[2]
    locale = await _locale(data, user)
    await callback.answer()
    await _open_chat_view(callback.message, state, data, user, conversation_id, locale)


@router.callback_query(F.data == "chat:photo_hint", Chat.in_chat)
async def chat_photo_hint(callback: CallbackQuery, data: dict[str, Any]) -> None:
    if callback.from_user is None:
        return
    user = await _current_user(data, callback.from_user.id)
    locale = await _locale(data, user) if user else "fa"
    await callback.answer(data["locale_loader"].t("chat.photo_explain", locale), show_alert=True)


@router.callback_query(F.data == "chat:contact", Chat.in_chat)
async def chat_contact(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    user = await _current_user(data, callback.from_user.id)
    if user is None:
        return
    locale = await _locale(data, user)
    await state.set_state(Chat.awaiting_contact)
    await callback.answer()
    await callback.message.answer(data["locale_loader"].t("chat.contact_prompt", locale))


@router.message(Chat.awaiting_contact, F.text)
async def contact_value_received(message: Message, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    if message.from_user is None or message.text is None:
        return
    user = await _current_user(data, message.from_user.id)
    conversation_id = await _conversation_id(state)
    if user is None or conversation_id is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    service = make_chat_service(data)
    try:
        exchange = await service.request_contact_exchange(conversation_id, user.id, message.text)
    except DomainError as exc:
        await answer_domain_error(message, exc, data, locale)
        return
    await state.set_state(Chat.in_chat)
    await message.answer(loader.t("chat.contact_sent", locale))
    conversation = await service.matching.get_conversation(conversation_id)
    if conversation is not None:
        other_id = conversation.user_b_id if conversation.user_a_id == user.id else conversation.user_a_id
        await _notify(
            bot,
            data,
            other_id,
            loader.t("chat.contact_received", locale),
            reply_markup=keyboards.contact_request_keyboard(loader, exchange.id, locale),
        )


@router.callback_query(F.data.startswith("contact:accept:"), StateFilter("*"))
async def contact_accept(callback: CallbackQuery, data: dict[str, Any], bot: Bot) -> None:
    await _contact_decide(callback, data, bot, accept=True)


@router.callback_query(F.data.startswith("contact:decline:"), StateFilter("*"))
async def contact_decline(callback: CallbackQuery, data: dict[str, Any], bot: Bot) -> None:
    await _contact_decide(callback, data, bot, accept=False)


async def _contact_decide(callback: CallbackQuery, data: dict[str, Any], bot: Bot, *, accept: bool) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message) or callback.data is None:
        return
    user = await _current_user(data, callback.from_user.id)
    if user is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    exchange_id = callback.data.rsplit(":", 1)[1]
    service = make_chat_service(data)
    try:
        result = await service.respond_contact_exchange(exchange_id, user.id, accept=accept)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    requester_id = result.exchange.requested_by
    if accept:
        await callback.answer(loader.t("chat.contact_accepted_value", locale, username=result.contact_value or ""), show_alert=True)
        await _notify(bot, data, requester_id, loader.t("chat.contact_accepted_self", locale))
    else:
        await callback.answer(loader.t("chat.contact_declined", locale))
        await _notify(bot, data, requester_id, loader.t("chat.contact_declined", locale))


@router.callback_query(F.data.startswith("photo:accept:"), StateFilter("*"))
async def photo_accept(callback: CallbackQuery, data: dict[str, Any], bot: Bot) -> None:
    await _photo_decide(callback, data, bot, accept=True)


@router.callback_query(F.data.startswith("photo:reject:"), StateFilter("*"))
async def photo_reject(callback: CallbackQuery, data: dict[str, Any], bot: Bot) -> None:
    await _photo_decide(callback, data, bot, accept=False)


async def _photo_decide(callback: CallbackQuery, data: dict[str, Any], bot: Bot, *, accept: bool) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message) or callback.data is None:
        return
    user = await _current_user(data, callback.from_user.id)
    if user is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    message_id = callback.data.rsplit(":", 1)[1]
    service = make_chat_service(data)
    try:
        result = await service.respond_photo_consent(message_id, user.id, accept=accept)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    if not accept:
        await callback.answer(loader.t("chat.photo_rejected_notice", locale))
        await _notify(bot, data, result.sender_id, loader.t("chat.photo_declined_for_sender", locale))
        return
    if not result.ready_to_deliver:
        await callback.answer(loader.t("chat.photo_held_review", locale), show_alert=True)
        return
    await callback.answer()
    if result.original_bytes:
        try:
            chat_id = await recipient_telegram_id(data, result.recipient_id)
            sent = await bot.send_photo(
                chat_id,
                photo=BufferedInputFile(result.original_bytes, filename="photo.jpg"),
                caption=loader.t("chat.photo_explain", locale),
                protect_content=True,
            )
            await service.record_delivery(message_id, result.recipient_id, int(getattr(sent, "message_id", 0) or 0))
        except Exception as exc:  # noqa: BLE001 - photo stays stored; user can retry via history
            log.warning("accepted photo delivery failed", extra={"fields": {"error_type": type(exc).__name__}})
    await _notify(bot, data, result.sender_id, loader.t("chat.sent", locale))


@router.callback_query(F.data == "chat:games", Chat.in_chat)
async def chat_games(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    user = await _current_user(data, callback.from_user.id)
    if user is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    await callback.answer()
    await callback.message.answer(
        f"{loader.t('game.title', locale)}\n{loader.t('game.desc', locale)}",
        reply_markup=keyboards.game_menu_keyboard(loader, pair_available=True, locale=locale),
    )


@router.callback_query(F.data == "chat:report", Chat.in_chat)
async def chat_report(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    user = await _current_user(data, callback.from_user.id)
    if user is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    conversation_id = await _conversation_id(state)
    await state.set_state(Chat.report_reason)
    await callback.answer()
    await callback.message.answer(
        loader.t("report.reason_ask", locale),
        reply_markup=keyboards.report_reason_keyboard(
            loader, locale, back_callback=f"chat:open:{conversation_id}" if conversation_id else "chat:open:x"
        ),
    )


@router.callback_query(F.data.startswith("report:"), Chat.report_reason)
async def chat_report_reason(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message) or callback.data is None:
        return
    user = await _current_user(data, callback.from_user.id)
    conversation_id = await _conversation_id(state)
    if user is None or conversation_id is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    reason = callback.data.split(":", 1)[1]
    conversation = await make_matching_service(data).get_conversation_for_user(conversation_id, user.id)
    other_id = conversation.user_b_id if conversation.user_a_id == user.id else conversation.user_a_id
    try:
        await ReportService(data["session"], data["settings"]).create_report(
            user.id, other_id, reason, target_type="chat", conversation_id=conversation_id
        )
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer(loader.t("report.thanks", locale))
    await state.set_state(Chat.in_chat)
    await callback.message.answer(
        loader.t("report.thanks", locale), reply_markup=keyboards.chat_keyboard(loader, locale)
    )


@router.callback_query(F.data == "chat:end", Chat.in_chat)
async def chat_end(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    user = await _current_user(data, callback.from_user.id)
    conversation_id = await _conversation_id(state)
    if user is None or conversation_id is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    service = make_chat_service(data)
    try:
        conversation = await service.close_conversation(conversation_id, user.id)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    other_id = conversation.user_b_id if conversation.user_a_id == user.id else conversation.user_a_id
    await callback.answer()
    await state.clear()
    await callback.message.answer(loader.t("chat.ended", locale))
    await _notify(bot, data, other_id, loader.t("chat.ended", locale))


@router.callback_query(F.data == "chat:block", Chat.in_chat)
async def chat_block(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    user = await _current_user(data, callback.from_user.id)
    conversation_id = await _conversation_id(state)
    if user is None or conversation_id is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    service = make_chat_service(data)
    conversation = await service.matching.get_conversation(conversation_id)
    if conversation is None:
        return
    other_id = conversation.user_b_id if conversation.user_a_id == user.id else conversation.user_a_id
    try:
        await service.close_conversation(conversation_id, user.id)
        await make_matching_service(data).block_user(user.id, other_id)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer()
    await state.clear()
    await callback.message.answer(loader.t("chat.blocked_done", locale))
    await _notify(bot, data, other_id, loader.t("chat.ended", locale))


# --- relayed content while in chat ---------------------------------------------------


async def _relay_download(bot: Bot, file_id: str) -> bytes:
    downloaded = await bot.download(file_id)
    if isinstance(downloaded, io.BytesIO):
        return downloaded.getvalue()
    raw = await downloaded.read() if hasattr(downloaded, "read") else downloaded  # type: ignore[union-attr]
    return raw if isinstance(raw, bytes) else bytes(raw)


@router.message(Chat.in_chat, F.sticker)
async def sticker_relay(message: Message, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    if message.from_user is None or message.sticker is None:
        return
    user = await _current_user(data, message.from_user.id)
    conversation_id = await _conversation_id(state)
    if user is None or conversation_id is None:
        return
    locale = await _locale(data, user)
    try:
        result = await make_chat_service(data).send_sticker(
            conversation_id, user.id, message.sticker.file_id, message.sticker.emoji
        )
    except DomainError as exc:
        await answer_domain_error(message, exc, data, locale)
        return
    try:
        chat_id = await recipient_telegram_id(data, result.recipient_id)
        sent = await bot.send_sticker(chat_id, sticker=result.relay_file_id)
        await make_chat_service(data).record_delivery(result.message.id, result.recipient_id, int(getattr(sent, "message_id", 0) or 0))
    except Exception as exc:  # noqa: BLE001 - message is stored; delivery failure is logged only
        log.warning("sticker relay failed", extra={"fields": {"error_type": type(exc).__name__}})


@router.message(Chat.in_chat, F.voice)
async def voice_relay(message: Message, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    if message.from_user is None or message.voice is None:
        return
    user = await _current_user(data, message.from_user.id)
    conversation_id = await _conversation_id(state)
    if user is None or conversation_id is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    try:
        raw = await _relay_download(bot, message.voice.file_id)
        result = await make_chat_service(data).send_voice(
            conversation_id, user.id, raw, duration_sec=message.voice.duration
        )
    except DomainError as exc:
        await answer_domain_error(message, exc, data, locale)
        return
    try:
        chat_id = await recipient_telegram_id(data, result.recipient_id)
        sent = await bot.send_voice(
            chat_id,
            voice=BufferedInputFile(result.relay_bytes or raw, filename="voice.ogg"),
            caption=loader.t("chat.voice_notice", locale),
        )
        await make_chat_service(data).record_delivery(result.message.id, result.recipient_id, int(getattr(sent, "message_id", 0) or 0))
    except Exception as exc:  # noqa: BLE001
        log.warning("voice relay failed", extra={"fields": {"error_type": type(exc).__name__}})


@router.message(Chat.in_chat, F.photo)
async def photo_relay(message: Message, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    if message.from_user is None or not message.photo:
        return
    user = await _current_user(data, message.from_user.id)
    conversation_id = await _conversation_id(state)
    if user is None or conversation_id is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    largest = message.photo[-1]
    try:
        raw = await _relay_download(bot, largest.file_id)
        result = await make_chat_service(data).send_photo(conversation_id, user.id, raw)
    except DomainError as exc:
        await answer_domain_error(message, exc, data, locale)
        return
    if result.state == "held_review":
        await message.answer(loader.t("chat.photo_held_review", locale))
        return
    await message.answer(loader.t("chat.photo_waiting_consent", locale))
    if result.blurred_bytes:
        try:
            chat_id = await recipient_telegram_id(data, result.recipient_id)
            sent = await bot.send_photo(
                chat_id,
                photo=BufferedInputFile(result.blurred_bytes, filename="photo.jpg"),
                caption=loader.t("chat.photo_notice", locale),
                reply_markup=keyboards.photo_consent_keyboard(loader, result.message.id, locale),
                protect_content=True,
            )
            await make_chat_service(data).record_delivery(
                result.message.id, result.recipient_id, int(getattr(sent, "message_id", 0) or 0)
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("blurred photo relay failed", extra={"fields": {"error_type": type(exc).__name__}})


@router.message(Chat.in_chat, F.text & ~F.text.startswith("/"))
async def text_relay(message: Message, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    if message.from_user is None or message.text is None or message.text.startswith("/"):
        return
    user = await _current_user(data, message.from_user.id)
    conversation_id = await _conversation_id(state)
    if user is None or conversation_id is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    service = make_chat_service(data)
    try:
        result = await service.send_text(conversation_id, user.id, message.text)
    except DomainError as exc:
        await answer_domain_error(message, exc, data, locale)
        return
    if not result.delivered:
        await message.answer(loader.t("chat.safety_blocked", locale))
        return
    try:
        chat_id = await recipient_telegram_id(data, result.recipient_id)
        sent = await bot.send_message(chat_id, result.relay_text or "")
        await service.record_delivery(result.message.id, result.recipient_id, int(getattr(sent, "message_id", 0) or 0))
    except Exception as exc:  # noqa: BLE001
        log.warning("text relay failed", extra={"fields": {"error_type": type(exc).__name__}})
        return
    if result.safety.action == "warn":
        await message.answer(loader.t("chat.safety_warned", locale))
