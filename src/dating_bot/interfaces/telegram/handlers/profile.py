"""Profile viewing/editing: /profile, field edits, photo, visibility,
gesture verification and full account deletion."""

from __future__ import annotations

import logging
from typing import Any

from aiogram import Bot, F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, ContentType, Message

from dating_bot.domain.errors import DomainError
from dating_bot.interfaces.telegram import keyboards
from dating_bot.interfaces.telegram.formatting import (
    answer_domain_error,
    build_profile_message,
    make_photo_service,
    make_registration_service,
    send_profile,
)
from dating_bot.interfaces.telegram.handlers.onboarding import _download_photo_bytes, send_step
from dating_bot.interfaces.telegram.states import ProfileEdit
from dating_bot.shared.locales import LocaleLoader

log = logging.getLogger(__name__)
router = Router(name="profile")
EDIT_STATES = (
    ProfileEdit.nickname,
    ProfileEdit.bio,
    ProfileEdit.interests,
    ProfileEdit.photo_upload,
    ProfileEdit.verification_upload,
)


async def _user(data: dict[str, Any], telegram_id: int):
    return await make_registration_service(data).users.get_user_by_telegram_id(telegram_id)


async def _callback_error(callback: CallbackQuery, exc: DomainError, data: dict[str, Any]) -> None:
    loader: LocaleLoader = data["locale_loader"]
    try:
        text = loader.t(exc.message_key, "fa", **exc.params)
    except (KeyError, IndexError, ValueError):
        text = loader.t("error.generic", "fa")
    await callback.answer(text, show_alert=True)


@router.message(Command("profile"))
async def cmd_profile(message: Message, data: dict[str, Any]) -> None:
    if message.from_user is None:
        return
    user = await _user(data, message.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    if user is None:
        await message.answer(loader.t("error.account_not_found"))
        return
    await send_profile(message, data, user.id, user.locale or "fa")


@router.callback_query(F.data == "profile:open", StateFilter("*"))
async def profile_open(callback: CallbackQuery, data: dict[str, Any]) -> None:
    if callback.from_user is None or callback.message is None or not isinstance(callback.message, Message):
        return
    user = await _user(data, callback.from_user.id)
    if user is None:
        await callback.answer("/start", show_alert=True)
        return
    await callback.answer()
    await send_profile(callback.message, data, user.id)


@router.callback_query(F.data == "nav:back", StateFilter(*EDIT_STATES))
async def edit_back(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or callback.message is None or not isinstance(callback.message, Message):
        return
    user = await _user(data, callback.from_user.id)
    await state.clear()
    await callback.answer()
    if user is not None:
        await send_profile(callback.message, data, user.id)


@router.callback_query(F.data == "profile:edit_nickname")
async def edit_nickname_start(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.message is None or not isinstance(callback.message, Message):
        return
    await state.set_state(ProfileEdit.nickname)
    await state.update_data(edit_mode=True)
    loader: LocaleLoader = data["locale_loader"]
    await callback.answer()
    await callback.message.answer(
        loader.t("step.nickname.ask"), reply_markup=keyboards.back_keyboard(loader)
    )


@router.message(ProfileEdit.nickname, F.text)
async def edit_nickname_input(message: Message, state: FSMContext, data: dict[str, Any]) -> None:
    if message.from_user is None or message.text is None:
        return
    user = await _user(data, message.from_user.id)
    if user is None:
        return
    try:
        await make_registration_service(data).set_nickname(user.id, message.text)
    except DomainError as exc:
        await answer_domain_error(message, exc, data)
        return
    await state.clear()
    await send_profile(message, data, user.id)


@router.callback_query(F.data == "profile:edit_bio")
async def edit_bio_start(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.message is None or not isinstance(callback.message, Message):
        return
    await state.set_state(ProfileEdit.bio)
    await state.update_data(edit_mode=True)
    loader: LocaleLoader = data["locale_loader"]
    await callback.answer()
    await callback.message.answer(
        loader.t("step.bio.ask", max=data["settings"].bio_max_length),
        reply_markup=keyboards.back_keyboard(loader),
    )


@router.message(ProfileEdit.bio, F.text)
async def edit_bio_input(message: Message, state: FSMContext, data: dict[str, Any]) -> None:
    if message.from_user is None or message.text is None:
        return
    user = await _user(data, message.from_user.id)
    if user is None:
        return
    try:
        await make_registration_service(data).set_bio(user.id, message.text)
    except DomainError as exc:
        await answer_domain_error(message, exc, data)
        return
    await state.clear()
    await send_profile(message, data, user.id)


@router.callback_query(F.data == "profile:edit_interests")
async def edit_interests_start(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or callback.message is None or not isinstance(callback.message, Message):
        return
    user = await _user(data, callback.from_user.id)
    if user is None:
        return
    await state.update_data(edit_mode=True)
    await callback.answer()
    await send_step(
        callback.message, state, "interests", data, user_id=user.id,
        state_override=ProfileEdit.interests,
    )


@router.callback_query(F.data == "profile:edit_prefs")
async def edit_prefs_start(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or callback.message is None or not isinstance(callback.message, Message):
        return
    user = await _user(data, callback.from_user.id)
    if user is None:
        return
    await state.update_data(edit_mode=True)
    await callback.answer()
    await send_step(callback.message, state, "pref_age", data, user_id=user.id)


@router.callback_query(F.data == "profile:edit_photo")
async def edit_photo_start(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or callback.message is None or not isinstance(callback.message, Message):
        return
    user = await _user(data, callback.from_user.id)
    if user is None:
        return
    await state.update_data(edit_mode=True)
    await callback.answer()
    await send_step(
        callback.message, state, "photo_upload", data, user_id=user.id,
        state_override=ProfileEdit.photo_upload,
    )


@router.message(ProfileEdit.photo_upload, F.content_type == ContentType.PHOTO)
async def edit_photo_received(message: Message, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    if message.from_user is None:
        return
    user = await _user(data, message.from_user.id)
    if user is None:
        return
    try:
        raw = await _download_photo_bytes(bot, message)
        await make_photo_service(data).upload_profile_photo(user.id, raw)
    except DomainError as exc:
        await answer_domain_error(message, exc, data)
        return
    await state.clear()
    loader: LocaleLoader = data["locale_loader"]
    await message.answer(loader.t("step.photo.received_pending"))
    await send_profile(message, data, user.id)


@router.message(ProfileEdit.photo_upload, F.text)
async def edit_photo_text(message: Message, data: dict[str, Any]) -> None:
    await message.answer(data["locale_loader"].t("error.expected_photo"))


@router.callback_query(F.data == "profile:verify")
async def verify_start(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or callback.message is None or not isinstance(callback.message, Message):
        return
    user = await _user(data, callback.from_user.id)
    if user is None:
        return
    attempt = await make_photo_service(data).create_verification_attempt(user.id)
    await state.update_data(
        edit_mode=True, verification_attempt_id=attempt.id, gesture=attempt.gesture
    )
    await callback.answer()
    await send_step(
        callback.message, state, "verification_upload", data, user_id=user.id,
        gesture_code=attempt.gesture, state_override=ProfileEdit.verification_upload,
    )


@router.message(ProfileEdit.verification_upload, F.content_type == ContentType.PHOTO)
async def verify_photo_received(message: Message, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    if message.from_user is None:
        return
    user = await _user(data, message.from_user.id)
    if user is None:
        return
    attempt_id = (await state.get_data()).get("verification_attempt_id")
    if not attempt_id:
        await answer_domain_error(message, DomainError("verification_not_found"), data)
        return
    try:
        raw = await _download_photo_bytes(bot, message)
        await make_photo_service(data).upload_verification_photo(user.id, attempt_id, raw)
    except DomainError as exc:
        await answer_domain_error(message, exc, data)
        return
    await state.clear()
    loader: LocaleLoader = data["locale_loader"]
    await message.answer(loader.t("verification.sent_pending"))
    await send_profile(message, data, user.id)


@router.message(ProfileEdit.verification_upload, F.text)
async def verify_photo_text(message: Message, data: dict[str, Any]) -> None:
    await message.answer(data["locale_loader"].t("error.expected_photo"))


@router.callback_query(F.data == "profile:toggle_visibility")
async def toggle_visibility(callback: CallbackQuery, data: dict[str, Any]) -> None:
    if callback.from_user is None or callback.message is None or not isinstance(callback.message, Message):
        return
    user = await _user(data, callback.from_user.id)
    if user is None:
        return
    service = make_registration_service(data)
    profile = await service.get_profile(user.id)
    if profile is None:
        return
    loader: LocaleLoader = data["locale_loader"]
    try:
        updated = await service.set_profile_hidden(user.id, profile.status != "hidden")
    except DomainError as exc:
        await _callback_error(callback, exc, data)
        return
    notice_key = "profile.hidden_notice" if updated.status == "hidden" else "profile.shown_notice"
    await callback.answer(loader.t(notice_key))
    text, keyboard = await build_profile_message(data, user.id)
    try:
        await callback.message.edit_text(text, reply_markup=keyboard)
    except Exception:  # noqa: BLE001 - message may be too old to edit; a fresh one is fine
        await callback.message.answer(text, reply_markup=keyboard)


@router.callback_query(F.data == "profile:delete")
async def delete_start(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.message is None or not isinstance(callback.message, Message):
        return
    await state.set_state(ProfileEdit.delete_confirm)
    loader: LocaleLoader = data["locale_loader"]
    await callback.answer()
    await callback.message.answer(
        loader.t("profile.delete_confirm_question"),
        reply_markup=keyboards.delete_confirm_keyboard(loader),
    )


@router.callback_query(F.data == "profile:delete_no", ProfileEdit.delete_confirm)
async def delete_cancelled(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.message is None or not isinstance(callback.message, Message):
        return
    await state.clear()
    loader: LocaleLoader = data["locale_loader"]
    await callback.answer()
    await callback.message.answer(loader.t("profile.deleted_cancelled"))


@router.callback_query(F.data == "profile:delete_yes", ProfileEdit.delete_confirm)
async def delete_confirmed(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or callback.message is None or not isinstance(callback.message, Message):
        return
    user = await _user(data, callback.from_user.id)
    loader: LocaleLoader = data["locale_loader"]
    if user is None:
        await callback.answer(loader.t("error.account_not_found"), show_alert=True)
        return
    keys = await make_registration_service(data).delete_account(user.id)
    await state.clear()
    for key in keys:
        storages = [data["photos_storage"], data["evidence_storage"]]
        if data.get("media_storage") is not None:
            storages.append(data["media_storage"])
        for storage in storages:
            try:
                await storage.delete(key)
            except Exception:  # noqa: BLE001 - object cleanup is best-effort after DB deletion
                log.warning("storage cleanup failed", extra={"fields": {"object_key": key}})
    await callback.answer()
    await callback.message.answer(loader.t("profile.deleted"))
