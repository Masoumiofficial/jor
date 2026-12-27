"""Onboarding flow: consent -> birth year -> nickname -> gender ->
province -> city -> goal -> interests -> bio -> photo -> preferences ->
review.  Every step persists its draft value in PostgreSQL, so /start
resumes mid-flow after any disconnect."""

from __future__ import annotations

import logging
from typing import Any

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, ContentType, Message

from dating_bot.domain.enums import UserState
from dating_bot.domain.errors import DomainError, UnderageError
from dating_bot.interfaces.telegram import keyboards
from dating_bot.interfaces.telegram.formatting import (
    answer_domain_error,
    build_profile_text,
    make_photo_service,
    make_reference_repository,
    make_registration_service,
    progress_text,
    ref_label,
    send_profile,
)
from dating_bot.interfaces.telegram.states import Onboarding, ProfileEdit
from dating_bot.services.registration_service import (
    STEP_LOCATION,
)
from dating_bot.shared.locales import LocaleLoader

log = logging.getLogger(__name__)
router = Router(name="onboarding")

PAGE_SIZE = 8
STEP_TO_STATE = {
    "consents": Onboarding.consent,
    "birth_year": Onboarding.birth_year,
    "nickname": Onboarding.nickname,
    "gender": Onboarding.gender,
    "province": Onboarding.province,
    "city": Onboarding.city,
    "goal": Onboarding.goal,
    "interests": Onboarding.interests,
    "bio": Onboarding.bio,
    "photo_choice": Onboarding.photo_choice,
    "photo_upload": Onboarding.photo_upload,
    "verification_upload": Onboarding.verification_upload,
    "pref_age": Onboarding.pref_age,
    "pref_city": Onboarding.pref_city,
    "pref_gender": Onboarding.pref_gender,
    "pref_goal": Onboarding.pref_goal,
    "review": Onboarding.review,
}
PREVIOUS_STEP = {
    "birth_year": "consents",
    "nickname": "birth_year",
    "gender": "nickname",
    "province": "gender",
    "city": "province",
    "goal": "city",
    "interests": "goal",
    "bio": "interests",
    "photo_choice": "bio",
    "photo_upload": "photo_choice",
    "verification_upload": "photo_choice",
    "pref_age": "photo_choice",
    "pref_city": "pref_age",
    "pref_gender": "pref_city",
    "pref_goal": "pref_gender",
    "review": "pref_goal",
}
AGE_PRESETS = {
    "18_25": (18, 25),
    "26_35": (26, 35),
    "36_50": (36, 50),
    "50_plus": (50, 100),
    "any": (18, 100),
}
ALL_ONBOARDING_STATES = tuple(STEP_TO_STATE.values())


async def _locale(data: dict[str, Any], user_id: str | None) -> str:
    loader: LocaleLoader = data["locale_loader"]
    if user_id:
        user = await make_registration_service(data).users.get_user(user_id)
        if user is not None and user.locale in loader.available_locales():
            return user.locale
    return loader.default_locale


async def _current_user(data: dict[str, Any], telegram_id: int, *, create: bool = True):
    service = make_registration_service(data)
    if create:
        return await service.get_or_create_user(telegram_id)
    return await service.users.get_user_by_telegram_id(telegram_id)


async def _callback_error(callback: CallbackQuery, exc: DomainError, data: dict[str, Any]) -> None:
    loader: LocaleLoader = data["locale_loader"]
    try:
        text = loader.t(exc.message_key, "fa", **exc.params)
    except (KeyError, IndexError, ValueError):
        text = loader.t("error.generic", "fa")
    await callback.answer(text, show_alert=True)


def _ui_step_from_state_name(state_name: str | None) -> str | None:
    if not state_name:
        return None
    suffix = state_name.rsplit(":", 1)[-1]
    return suffix if suffix in STEP_TO_STATE else None


async def resume_step_for_user(data: dict[str, Any], user_id: str) -> str:
    service = make_registration_service(data)
    profile = await service.get_profile(user_id)
    progress = await service.progress(user_id)
    if profile is not None and profile.onboarding_step:
        stored = profile.onboarding_step
        if stored == STEP_LOCATION:
            return "province"
        if stored == "preferences":
            return "pref_age"
        if stored in STEP_TO_STATE:
            return stored
    if progress.next_required_step == STEP_LOCATION:
        return "province"
    if progress.next_required_step:
        return progress.next_required_step
    preference = await service.get_preferences(user_id)
    return "review" if preference is not None else "pref_age"


async def send_step(
    message: Message,
    state: FSMContext,
    step: str,
    data: dict[str, Any],
    *,
    user_id: str,
    edit: bool = False,
    province_page: int = 0,
    city_page: int = 0,
    province_code: str | None = None,
    selected_interests: set[str] | None = None,
    gesture_code: str | None = None,
    state_override: Any = None,
) -> None:
    loader: LocaleLoader = data["locale_loader"]
    service = make_registration_service(data)
    reference = make_reference_repository(data)
    locale = await _locale(data, user_id)

    profile = await service.get_profile(user_id)
    if profile is not None and profile.status == "draft":
        await service.set_onboarding_step(user_id, step)

    fsm_data = await state.get_data()
    progress = await service.progress(user_id)
    header = progress_text(loader, progress, locale)

    if step == "consents":
        disclosure = loader.t("consent.admin_access_disclosure", locale)
        text = (
            f"{loader.t('welcome.title', locale)}\n\n{loader.t('welcome.body', locale)}\n\n"
            f"{loader.t('consent.ask', locale, disclosure=disclosure)}"
        )
        keyboard = keyboards.consent_keyboard(loader, locale)
    elif step == "review":
        summary = await build_profile_text(data, user_id, locale)
        text = (
            f"{loader.t('review.title', locale)}\n\n{summary}\n\n"
            f"{loader.t('review.confirm_hint', locale)}"
        )
        keyboard = keyboards.review_keyboard(loader, locale)
    elif step in ("birth_year", "nickname", "bio", "photo_upload", "verification_upload"):
        settings = data["settings"]
        if step == "birth_year":
            prompt = loader.t("step.birth_year.ask", locale)
        elif step == "nickname":
            prompt = loader.t("step.nickname.ask", locale)
        elif step == "bio":
            prompt = loader.t("step.bio.ask", locale, max=settings.bio_max_length)
        elif step == "photo_upload":
            prompt = loader.t("step.photo.upload_prompt", locale)
        else:
            code = gesture_code or fsm_data.get("gesture")
            gesture_text = loader.t(f"gesture.{code}", locale) if code else ""
            prompt = (
                f"{loader.t('verification.gesture_instruction', locale, gesture=gesture_text)}\n\n"
                f"{loader.t('verification.upload_prompt', locale)}"
            )
        text = f"{header}\n\n{prompt}"
        if step == "photo_upload" or step == "verification_upload":
            keyboard = keyboards.back_keyboard(loader, locale)
        elif step == "bio":
            keyboard = keyboards.bio_keyboard(loader, locale)
        else:
            keyboard = keyboards.back_keyboard(loader, locale)
    elif step == "gender":
        text = f"{header}\n\n{loader.t('step.gender.ask', locale)}"
        keyboard = keyboards.gender_keyboard(loader, locale)
    elif step == "province":
        provinces = await reference.list_provinces()
        total_pages = max(1, (len(provinces) + PAGE_SIZE - 1) // PAGE_SIZE)
        page = max(0, min(province_page, total_pages - 1))
        items = [
            (p.code, ref_label(p.name_fa, p.name_en, locale))
            for p in provinces[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
        ]
        text = f"{header}\n\n{loader.t('step.province.ask', locale)}"
        keyboard = keyboards.paged_keyboard(
            loader, items, page=page, total_pages=total_pages,
            select_prefix="prov:select", page_prefix="prov:page", locale=locale,
        )
    elif step == "city":
        code = province_code or fsm_data.get("province_code") or (profile.province_code if profile else None)
        if not code:
            await send_step(message, state, "province", data, user_id=user_id, edit=edit)
            return
        cities, total = await reference.list_cities(code, offset=city_page * PAGE_SIZE, limit=PAGE_SIZE)
        total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        page = max(0, min(city_page, total_pages - 1))
        if page != city_page:
            cities, total = await reference.list_cities(code, offset=page * PAGE_SIZE, limit=PAGE_SIZE)
        items = [(str(c.id), ref_label(c.name_fa, c.name_en, locale)) for c in cities]
        text = f"{header}\n\n{loader.t('step.city.ask', locale)}"
        keyboard = keyboards.paged_keyboard(
            loader, items, page=page, total_pages=total_pages,
            select_prefix="city:select", page_prefix=f"city:page:{code}", locale=locale,
        )
        await state.update_data(province_code=code)
    elif step == "goal":
        text = f"{header}\n\n{loader.t('step.goal.ask', locale)}"
        keyboard = keyboards.goal_keyboard(loader, locale)
    elif step == "interests":
        tags = await reference.list_tags()
        items = [(tag.code, ref_label(tag.label_fa, tag.label_en, locale)) for tag in tags]
        if selected_interests is None:
            existing = fsm_data.get("selected_interests")
            selected_interests = set(existing) if existing else set(await service.list_interest_codes(user_id))
        text = (
            f"{header}\n\n{loader.t('step.interests.ask', locale, max=data['settings'].max_interests)}\n"
            f"{loader.t('step.interests.selected_count', locale, count=len(selected_interests))}"
        )
        keyboard = keyboards.interests_keyboard(loader, items, selected_interests, locale)
        await state.update_data(selected_interests=sorted(selected_interests))
    elif step == "photo_choice":
        text = f"{header}\n\n{loader.t('step.photo.ask', locale)}"
        keyboard = keyboards.photo_choice_keyboard(loader, locale)
    elif step == "pref_age":
        text = f"{header}\n\n{loader.t('pref.age_ask', locale)}"
        keyboard = keyboards.age_pref_keyboard(loader, locale)
    elif step == "pref_city":
        text = f"{header}\n\n{loader.t('pref.city_ask', locale)}"
        keyboard = keyboards.city_pref_keyboard(loader, locale)
    elif step == "pref_gender":
        text = f"{header}\n\n{loader.t('pref.seeking_gender_ask', locale)}"
        keyboard = keyboards.seeking_gender_keyboard(loader, locale)
    elif step == "pref_goal":
        text = f"{header}\n\n{loader.t('pref.goal_ask', locale)}"
        keyboard = keyboards.goal_pref_keyboard(loader, locale)
    else:  # pragma: no cover - defensive
        raise ValueError(f"unknown onboarding step: {step}")

    await state.set_state(state_override or STEP_TO_STATE[step])
    if edit:
        try:
            await message.edit_text(text, reply_markup=keyboard)
            return
        except TelegramBadRequest:
            pass
    await message.answer(text, reply_markup=keyboard)


# --- entry points -------------------------------------------------------------

@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, data: dict[str, Any]) -> None:
    if message.from_user is None:
        return
    service = make_registration_service(data)
    loader: LocaleLoader = data["locale_loader"]
    try:
        user = await _current_user(data, message.from_user.id)
    except DomainError as exc:
        await answer_domain_error(message, exc, data)
        return
    locale = await _locale(data, user.id)
    await service.touch(user)
    # Invite deep link: /start ref_<code> (Phase 6). Attachment is narrow
    # (new accounts only) and silent on any mismatch.
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) == 2 and parts[1].startswith("ref_"):
        try:
            from dating_bot.interfaces.telegram.formatting import make_referral_service

            await make_referral_service(data).attach_referral(user.id, parts[1][4:])
        except DomainError:
            pass
    if user.state in (UserState.SUSPENDED, UserState.BANNED, UserState.DELETED):
        await state.clear()
        await message.answer(loader.t("account.suspended", locale))
        return
    if not await service.has_required_consents(user.id):
        await state.set_state(Onboarding.consent)
        disclosure = loader.t("consent.admin_access_disclosure", locale)
        text = (
            f"{loader.t('welcome.title', locale)}\n\n{loader.t('welcome.body', locale)}\n\n"
            f"{loader.t('consent.ask', locale, disclosure=disclosure)}"
        )
        await message.answer(text, reply_markup=keyboards.consent_keyboard(loader, locale))
        return
    profile = await service.get_profile(user.id)
    if profile is not None and profile.status in ("active", "hidden"):
        await send_profile(message, data, user.id, locale)
        return
    step = await resume_step_for_user(data, user.id)
    await send_step(message, state, step, data, user_id=user.id)


@router.callback_query(F.data == "consent:accept", Onboarding.consent)
async def consent_accept(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or callback.message is None:
        return
    service = make_registration_service(data)
    loader: LocaleLoader = data["locale_loader"]
    user = await service.users.get_user_by_telegram_id(callback.from_user.id)
    if user is None:
        await callback.answer(loader.t("error.account_not_found"), show_alert=True)
        return
    try:
        await service.accept_consents(user.id)
    except DomainError as exc:
        await _callback_error(callback, exc, data)
        return
    await callback.answer(loader.t("consent.accepted"))
    msg = callback.message
    if isinstance(msg, Message):
        await send_step(msg, state, "birth_year", data, user_id=user.id, edit=True)


@router.callback_query(F.data == "nav:resume")
async def nav_resume(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or callback.message is None:
        return
    service = make_registration_service(data)
    user = await service.users.get_user_by_telegram_id(callback.from_user.id)
    if user is None:
        await callback.answer("⚠️ /start", show_alert=True)
        return
    profile = await service.get_profile(user.id)
    msg = callback.message
    if not isinstance(msg, Message):
        return
    if profile is not None and profile.status in ("active", "hidden"):
        await callback.answer()
        await send_profile(msg, data, user.id)
        return
    if not await service.has_required_consents(user.id):
        await state.set_state(Onboarding.consent)
        await send_step(msg, state, "consents", data, user_id=user.id, edit=True)
        return
    step = await resume_step_for_user(data, user.id)
    await callback.answer()
    await send_step(msg, state, step, data, user_id=user.id, edit=True)


@router.callback_query(F.data == "nav:back", StateFilter(*ALL_ONBOARDING_STATES))
async def nav_back(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or callback.message is None:
        return
    service = make_registration_service(data)
    user = await service.users.get_user_by_telegram_id(callback.from_user.id)
    if user is None:
        return
    fsm_data = await state.get_data()
    current_ui = _ui_step_from_state_name(await state.get_state())
    msg = callback.message
    if not isinstance(msg, Message):
        return
    # Editing preferences from the profile: back leaves the edit flow.
    if fsm_data.get("edit_mode") and current_ui and current_ui.startswith("pref_"):
        await state.clear()
        await callback.answer()
        await send_profile(msg, data, user.id)
        return
    previous = PREVIOUS_STEP.get(current_ui or "")
    if previous is None:
        await callback.answer()
        return
    await callback.answer()
    await send_step(msg, state, previous, data, user_id=user.id, edit=True)


# --- text steps ---------------------------------------------------------------

@router.message(Onboarding.birth_year, F.text)
async def birth_year_input(message: Message, state: FSMContext, data: dict[str, Any]) -> None:
    if message.from_user is None or message.text is None:
        return
    service = make_registration_service(data)
    user = await service.users.get_user_by_telegram_id(message.from_user.id)
    if user is None:
        await message.answer("/start")
        return
    try:
        await service.set_birth_year(user.id, message.text)
    except UnderageError:
        await state.clear()
        await message.answer(data["locale_loader"].t("account.underage_blocked"))
        return
    except DomainError as exc:
        await answer_domain_error(message, exc, data)
        return
    await send_step(message, state, "nickname", data, user_id=user.id)


@router.message(Onboarding.nickname, F.text)
async def nickname_input(message: Message, state: FSMContext, data: dict[str, Any]) -> None:
    if message.from_user is None or message.text is None:
        return
    service = make_registration_service(data)
    user = await service.users.get_user_by_telegram_id(message.from_user.id)
    if user is None:
        return
    try:
        await service.set_nickname(user.id, message.text)
    except DomainError as exc:
        await answer_domain_error(message, exc, data)
        return
    await send_step(message, state, "gender", data, user_id=user.id)


@router.message(Onboarding.bio, F.text)
async def bio_input(message: Message, state: FSMContext, data: dict[str, Any]) -> None:
    if message.from_user is None or message.text is None:
        return
    service = make_registration_service(data)
    user = await service.users.get_user_by_telegram_id(message.from_user.id)
    if user is None:
        return
    try:
        await service.set_bio(user.id, message.text)
    except DomainError as exc:
        await answer_domain_error(message, exc, data)
        return
    await send_step(message, state, "photo_choice", data, user_id=user.id)


# --- choice steps -------------------------------------------------------------

async def _user_and_message(callback: CallbackQuery, data: dict[str, Any]):
    if callback.from_user is None or callback.message is None:
        return None, None
    user = await make_registration_service(data).users.get_user_by_telegram_id(callback.from_user.id)
    return user, callback.message if isinstance(callback.message, Message) else None


@router.callback_query(F.data.startswith("gender:"), Onboarding.gender)
async def gender_chosen(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    user, msg = await _user_and_message(callback, data)
    if user is None or msg is None or callback.data is None:
        return
    value = callback.data.split(":", 1)[1]
    try:
        await make_registration_service(data).set_gender(user.id, value)
    except DomainError as exc:
        await _callback_error(callback, exc, data)
        return
    await callback.answer()
    await send_step(msg, state, "province", data, user_id=user.id, edit=True)


@router.callback_query(F.data.startswith("prov:page:"), Onboarding.province)
async def province_page(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    user, msg = await _user_and_message(callback, data)
    if user is None or msg is None or callback.data is None:
        return
    page = int(callback.data.rsplit(":", 1)[1])
    await callback.answer()
    await send_step(msg, state, "province", data, user_id=user.id, edit=True, province_page=page)


@router.callback_query(F.data.startswith("prov:select:"), Onboarding.province)
async def province_chosen(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    user, msg = await _user_and_message(callback, data)
    if user is None or msg is None or callback.data is None:
        return
    code = callback.data.split(":", 2)[2]
    try:
        await make_registration_service(data).set_province(user.id, code)
    except DomainError as exc:
        await _callback_error(callback, exc, data)
        return
    await state.update_data(province_code=code)
    await callback.answer()
    await send_step(msg, state, "city", data, user_id=user.id, edit=True, province_code=code)


@router.callback_query(F.data.startswith("city:page:"), Onboarding.city)
async def city_page(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    user, msg = await _user_and_message(callback, data)
    if user is None or msg is None or callback.data is None:
        return
    parts = callback.data.split(":")  # city:page:<province_code>:<page>
    page = int(parts[-1])
    await callback.answer()
    await send_step(msg, state, "city", data, user_id=user.id, edit=True, city_page=page)


@router.callback_query(F.data.startswith("city:select:"), Onboarding.city)
async def city_chosen(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    user, msg = await _user_and_message(callback, data)
    if user is None or msg is None or callback.data is None:
        return
    city_id = int(callback.data.rsplit(":", 1)[1])
    fsm_data = await state.get_data()
    profile = await make_registration_service(data).get_profile(user.id)
    province_code = fsm_data.get("province_code") or (profile.province_code if profile else None)
    if not province_code:
        await send_step(msg, state, "province", data, user_id=user.id, edit=True)
        return
    try:
        await make_registration_service(data).set_location(user.id, province_code, city_id)
    except DomainError as exc:
        await _callback_error(callback, exc, data)
        return
    await callback.answer()
    await send_step(msg, state, "goal", data, user_id=user.id, edit=True)


@router.callback_query(F.data.startswith("goal:"), Onboarding.goal)
async def goal_chosen(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    user, msg = await _user_and_message(callback, data)
    if user is None or msg is None or callback.data is None:
        return
    value = callback.data.split(":", 1)[1]
    try:
        await make_registration_service(data).set_goal(user.id, value)
    except DomainError as exc:
        await _callback_error(callback, exc, data)
        return
    await callback.answer()
    await send_step(msg, state, "interests", data, user_id=user.id, edit=True)


# --- interests (shared by onboarding and profile editing) ---------------------

@router.callback_query(
    F.data.startswith("interest:toggle:"),
    StateFilter(Onboarding.interests, ProfileEdit.interests),
)
async def interest_toggled(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    user, msg = await _user_and_message(callback, data)
    if user is None or msg is None or callback.data is None:
        return
    code = callback.data.rsplit(":", 1)[1]
    fsm_data = await state.get_data()
    selected = set(fsm_data.get("selected_interests") or [])
    if code in selected:
        selected.discard(code)
    elif len(selected) >= data["settings"].max_interests:
        loader: LocaleLoader = data["locale_loader"]
        await callback.answer(
            loader.t("error.interests_too_many", max=data["settings"].max_interests),
            show_alert=True,
        )
        return
    else:
        selected.add(code)
    await state.update_data(selected_interests=sorted(selected))
    current_state_name = await state.get_state() or ""
    override = ProfileEdit.interests if current_state_name.startswith("ProfileEdit") else None
    await callback.answer()
    await send_step(
        msg, state, "interests", data, user_id=user.id, edit=True,
        selected_interests=selected, state_override=override,
    )


@router.callback_query(
    F.data == "interest:done",
    StateFilter(Onboarding.interests, ProfileEdit.interests),
)
async def interests_done(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    user, msg = await _user_and_message(callback, data)
    if user is None or msg is None:
        return
    fsm_data = await state.get_data()
    selected = list(fsm_data.get("selected_interests") or [])
    loader: LocaleLoader = data["locale_loader"]
    if not selected:
        await callback.answer(loader.t("error.interests_required"), show_alert=True)
        return
    try:
        await make_registration_service(data).set_interests(user.id, selected)
    except DomainError as exc:
        await _callback_error(callback, exc, data)
        return
    current_state_name = await state.get_state() or ""
    await callback.answer()
    if current_state_name.startswith("ProfileEdit"):
        await state.clear()
        await send_profile(msg, data, user.id)
        return
    await send_step(msg, state, "bio", data, user_id=user.id, edit=True)


@router.callback_query(F.data == "bio:skip", Onboarding.bio)
async def bio_skipped(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    user, msg = await _user_and_message(callback, data)
    if user is None or msg is None:
        return
    await make_registration_service(data).set_bio(user.id, None)
    await callback.answer()
    await send_step(msg, state, "photo_choice", data, user_id=user.id, edit=True)


# --- photo steps --------------------------------------------------------------

async def _download_photo_bytes(bot: Bot, message: Message) -> bytes:
    if not message.photo:
        raise DomainError("photo_empty")
    downloaded = await bot.download(message.photo[-1].file_id)
    downloaded.seek(0)
    return downloaded.read()


@router.callback_query(F.data == "photo:upload", Onboarding.photo_choice)
async def photo_upload_start(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    user, msg = await _user_and_message(callback, data)
    if user is None or msg is None:
        return
    await callback.answer()
    await send_step(msg, state, "photo_upload", data, user_id=user.id, edit=True)


@router.callback_query(F.data == "photo:skip", Onboarding.photo_choice)
async def photo_skipped(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    user, msg = await _user_and_message(callback, data)
    if user is None or msg is None:
        return
    await callback.answer()
    await send_step(msg, state, "pref_age", data, user_id=user.id, edit=True)


@router.callback_query(F.data == "photo:verify", Onboarding.photo_choice)
async def photo_verify_start(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    user, msg = await _user_and_message(callback, data)
    if user is None or msg is None:
        return
    attempt = await make_photo_service(data).create_verification_attempt(user.id)
    await state.update_data(verification_attempt_id=attempt.id, gesture=attempt.gesture)
    await callback.answer()
    await send_step(
        msg, state, "verification_upload", data, user_id=user.id, edit=True, gesture_code=attempt.gesture
    )


@router.message(Onboarding.photo_upload, F.content_type == ContentType.PHOTO)
async def photo_received(message: Message, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    if message.from_user is None:
        return
    service = make_registration_service(data)
    user = await service.users.get_user_by_telegram_id(message.from_user.id)
    if user is None:
        return
    try:
        raw = await _download_photo_bytes(bot, message)
        await make_photo_service(data).upload_profile_photo(user.id, raw)
    except DomainError as exc:
        await answer_domain_error(message, exc, data)
        return
    loader: LocaleLoader = data["locale_loader"]
    await message.answer(loader.t("step.photo.received_pending"))
    await send_step(message, state, "pref_age", data, user_id=user.id)


@router.message(Onboarding.photo_upload, F.text)
async def photo_upload_text(message: Message, data: dict[str, Any]) -> None:
    await message.answer(data["locale_loader"].t("error.expected_photo"))


@router.message(Onboarding.verification_upload, F.content_type == ContentType.PHOTO)
async def verification_photo_received(
    message: Message, state: FSMContext, data: dict[str, Any], bot: Bot
) -> None:
    if message.from_user is None:
        return
    service = make_registration_service(data)
    user = await service.users.get_user_by_telegram_id(message.from_user.id)
    if user is None:
        return
    fsm_data = await state.get_data()
    attempt_id = fsm_data.get("verification_attempt_id")
    if not attempt_id:
        await answer_domain_error(message, DomainError("verification_not_found"), data)
        return
    try:
        raw = await _download_photo_bytes(bot, message)
        await make_photo_service(data).upload_verification_photo(user.id, attempt_id, raw)
    except DomainError as exc:
        await answer_domain_error(message, exc, data)
        return
    loader: LocaleLoader = data["locale_loader"]
    await message.answer(loader.t("verification.sent_pending"))
    await send_step(message, state, "pref_age", data, user_id=user.id)


@router.message(Onboarding.verification_upload, F.text)
async def verification_upload_text(message: Message, data: dict[str, Any]) -> None:
    await message.answer(data["locale_loader"].t("error.expected_photo"))


# --- preferences + review -------------------------------------------------------

@router.callback_query(F.data.startswith("prefage:"), Onboarding.pref_age)
async def pref_age_chosen(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    user, msg = await _user_and_message(callback, data)
    if user is None or msg is None or callback.data is None:
        return
    preset = callback.data.split(":", 1)[1]
    age_min, age_max = AGE_PRESETS[preset]
    try:
        await make_registration_service(data).set_preferences(user.id, age_min=age_min, age_max=age_max)
    except DomainError as exc:
        await _callback_error(callback, exc, data)
        return
    await callback.answer()
    await send_step(msg, state, "pref_city", data, user_id=user.id, edit=True)


@router.callback_query(F.data.startswith("prefcity:"), Onboarding.pref_city)
async def pref_city_chosen(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    user, msg = await _user_and_message(callback, data)
    if user is None or msg is None or callback.data is None:
        return
    value = callback.data.split(":", 1)[1]
    try:
        await make_registration_service(data).set_preferences(user.id, city_mode=value)
    except DomainError as exc:
        await _callback_error(callback, exc, data)
        return
    await callback.answer()
    await send_step(msg, state, "pref_gender", data, user_id=user.id, edit=True)


@router.callback_query(F.data.startswith("prefgender:"), Onboarding.pref_gender)
async def pref_gender_chosen(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    user, msg = await _user_and_message(callback, data)
    if user is None or msg is None or callback.data is None:
        return
    value = callback.data.split(":", 1)[1]
    try:
        await make_registration_service(data).set_preferences(user.id, seeking_gender=value)
    except DomainError as exc:
        await _callback_error(callback, exc, data)
        return
    await callback.answer()
    await send_step(msg, state, "pref_goal", data, user_id=user.id, edit=True)


@router.callback_query(F.data.startswith("prefgoal:"), Onboarding.pref_goal)
async def pref_goal_chosen(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    user, msg = await _user_and_message(callback, data)
    if user is None or msg is None or callback.data is None:
        return
    value = callback.data.split(":", 1)[1]
    service = make_registration_service(data)
    try:
        await service.set_preferences(user.id, seeking_goal=None if value == "any" else value)
    except DomainError as exc:
        await _callback_error(callback, exc, data)
        return
    fsm_data = await state.get_data()
    await callback.answer()
    if fsm_data.get("edit_mode"):
        await state.clear()
        await send_profile(msg, data, user.id)
        return
    await send_step(msg, state, "review", data, user_id=user.id, edit=True)


@router.callback_query(F.data == "review:confirm", Onboarding.review)
async def review_confirm(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    user, msg = await _user_and_message(callback, data)
    if user is None or msg is None:
        return
    service = make_registration_service(data)
    loader: LocaleLoader = data["locale_loader"]
    try:
        await service.complete_profile(user.id)
    except DomainError as exc:
        await _callback_error(callback, exc, data)
        return
    await state.clear()
    await callback.answer()
    await msg.answer(loader.t("profile.created"))
    await send_profile(msg, data, user.id)
