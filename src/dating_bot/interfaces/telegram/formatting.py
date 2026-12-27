"""Shared handler helpers: service factories, profile text, errors."""

from __future__ import annotations

from typing import Any

from aiogram.types import Message

from dating_bot.domain.errors import DomainError
from dating_bot.interfaces.telegram import keyboards
from dating_bot.repositories.reference import ReferenceRepository
from dating_bot.services.photo_service import PhotoService
from dating_bot.services.registration_service import ProfileProgress, RegistrationService
from dating_bot.shared.locales import LocaleLoader
from dating_bot.shared.persian import to_persian_digits


def make_registration_service(data: dict[str, Any]) -> RegistrationService:
    return RegistrationService(data["session"], data["settings"])


def make_photo_service(data: dict[str, Any]) -> PhotoService:
    return PhotoService(
        data["session"], data["settings"], data["photos_storage"], data["evidence_storage"]
    )


def make_reference_repository(data: dict[str, Any]) -> ReferenceRepository:
    return ReferenceRepository(data["session"])


def ref_label(fa: str, en: str | None, locale: str) -> str:
    return en if (locale == "en" and en) else fa


def gender_label(loader: LocaleLoader, value: str | None, locale: str = "fa") -> str:
    if not value:
        return loader.t("common.empty", locale)
    try:
        return loader.t(f"gender.{value}", locale)
    except KeyError:
        return value


def goal_label(loader: LocaleLoader, value: str | None, locale: str = "fa") -> str:
    if not value:
        return loader.t("common.empty", locale)
    try:
        return loader.t(f"goal.{value}", locale)
    except KeyError:
        return value


def progress_text(loader: LocaleLoader, progress: ProfileProgress, locale: str = "fa") -> str:
    filled = max(0, min(10, round(progress.percent / 10)))
    bar = "█" * filled + "░" * (10 - filled)
    percent: object = to_persian_digits(progress.percent) if locale == "fa" else progress.percent
    return loader.t("common.progress", locale, percent=percent, bar=bar)


async def build_profile_text(data: dict[str, Any], user_id: str, locale: str = "fa") -> str:
    loader: LocaleLoader = data["locale_loader"]
    service = make_registration_service(data)
    reference = make_reference_repository(data)
    profile = await service.get_profile(user_id)
    empty = loader.t("common.empty", locale)
    if profile is None:
        return loader.t("profile.title", locale)

    separator = "، " if locale == "fa" else ", "
    location = empty
    if profile.province_code:
        province = await reference.get_province(profile.province_code)
        city = await reference.get_city(profile.city_id) if profile.city_id else None
        province_label = ref_label(province.name_fa, province.name_en, locale) if province else profile.province_code
        city_label = ref_label(city.name_fa, city.name_en, locale) if city else ""
        location = f"{city_label}{separator}{province_label}" if city_label else province_label

    tags = await reference.list_tags()
    tag_labels = {tag.code: ref_label(tag.label_fa, tag.label_en, locale) for tag in tags}
    interest_codes = await service.list_interest_codes(user_id)
    interests = separator.join(tag_labels.get(code, code) for code in interest_codes) or empty

    photos = await service.users.list_photos(user_id)
    if any(p.status == "approved" for p in photos):
        photo_text = loader.t("profile.photo_approved", locale)
    elif photos:
        photo_text = loader.t("profile.photo_pending", locale)
    else:
        photo_text = loader.t("profile.photo_none", locale)
    if profile.is_photo_verified:
        photo_text = f"{photo_text} — {loader.t('profile.verified_badge', locale)}"

    preference = await service.get_preferences(user_id)
    if preference is None:
        preferences_text = empty
    else:
        seeking = (
            loader.t("common.any", locale)
            if preference.seeking_gender == "any"
            else gender_label(loader, preference.seeking_gender, locale)
        )
        goal_pref = (
            loader.t("common.any", locale)
            if not preference.seeking_goal
            else goal_label(loader, preference.seeking_goal, locale)
        )
        city_pref = loader.t(f"pref.city_{preference.city_mode}", locale)
        age_min = to_persian_digits(preference.age_min) if locale == "fa" else preference.age_min
        age_max = to_persian_digits(preference.age_max) if locale == "fa" else preference.age_max
        preferences_text = (
            f"{seeking} | {age_min}-{age_max} | {city_pref} | {goal_pref}"
        )

    birth_year = profile.birth_year if profile.birth_year is not None else empty
    if isinstance(birth_year, int) and locale == "fa":
        birth_year = to_persian_digits(birth_year)

    lines = [
        loader.t("profile.title", locale),
        f"{loader.t('profile.nickname_label', locale)}: {profile.nickname or empty}",
        f"{loader.t('profile.birth_year_label', locale)}: {birth_year}",
        f"{loader.t('profile.gender_label', locale)}: {gender_label(loader, profile.gender, locale)}",
        f"{loader.t('profile.location_label', locale)}: {location}",
        f"{loader.t('profile.goal_label', locale)}: {goal_label(loader, profile.goal, locale)}",
        f"{loader.t('profile.interests_label', locale)}: {interests}",
        f"{loader.t('profile.bio_label', locale)}: {profile.bio or empty}",
        f"{loader.t('profile.photo_label', locale)}: {photo_text}",
        f"{loader.t('profile.preferences_label', locale)}: {preferences_text}",
    ]
    return "\n\n".join([lines[0], *lines[1:]])


async def build_profile_message(data: dict[str, Any], user_id: str, locale: str = "fa"):
    loader: LocaleLoader = data["locale_loader"]
    service = make_registration_service(data)
    profile = await service.get_profile(user_id)
    text = await build_profile_text(data, user_id, locale)
    if profile is not None and profile.status in ("active", "hidden"):
        keyboard = keyboards.profile_keyboard(
            loader,
            profile_status=profile.status,
            is_photo_verified=profile.is_photo_verified,
            locale=locale,
        )
    else:
        hint = loader.t("profile.incomplete_hint", locale)
        progress = await service.progress(user_id)
        text = f"{hint}\n\n{progress_text(loader, progress, locale)}\n\n{text}"
        keyboard = keyboards.resume_keyboard(loader, locale)
    return text, keyboard


async def send_profile(message: Message, data: dict[str, Any], user_id: str, locale: str = "fa") -> None:
    text, keyboard = await build_profile_message(data, user_id, locale)
    await message.answer(text, reply_markup=keyboard)


async def answer_domain_error(
    message: Message, exc: DomainError, data: dict[str, Any], locale: str = "fa"
) -> None:
    loader: LocaleLoader = data["locale_loader"]
    try:
        text = loader.t(exc.message_key, locale, **exc.params)
    except (KeyError, IndexError, ValueError):
        text = loader.t("error.generic", locale)
    await message.answer(text)


def make_discovery_service(data: dict[str, Any]):
    from dating_bot.services.discovery_service import DiscoveryService

    return DiscoveryService(data["session"], data["settings"])


def make_matching_service(data: dict[str, Any]):
    from dating_bot.services.matching_service import MatchingService

    return MatchingService(data["session"], data["settings"])


async def build_discovery_card(data: dict[str, Any], candidate: Any, viewer_profile: Any, locale: str = "fa") -> str:
    """Render a discovery card.  Only public (in-service) profile fields and
    transparent match reasons are shown — never the target's preferences,
    exact age beyond the year-derived age, or any contact identifier."""
    from datetime import UTC, datetime

    loader: LocaleLoader = data["locale_loader"]
    reference = make_reference_repository(data)
    profile = candidate.profile
    empty = loader.t("common.empty", locale)
    separator = "، " if locale == "fa" else ", "

    province = await reference.get_province(profile.province_code) if profile.province_code else None
    city = await reference.get_city(profile.city_id) if profile.city_id else None
    province_label = ref_label(province.name_fa, province.name_en, locale) if province else empty
    city_label = ref_label(city.name_fa, city.name_en, locale) if city else empty
    location = f"{city_label}{separator}{province_label}" if city else province_label

    tags = await reference.list_tags()
    tag_labels = {tag.code: ref_label(tag.label_fa, tag.label_en, locale) for tag in tags}
    interests_text = separator.join(tag_labels.get(code, code) for code in candidate.target_interest_codes) or empty

    score_value = to_persian_digits(candidate.score.total) if locale == "fa" else candidate.score.total
    age_value = loader.t(
        "discover.age_value", locale,
        age=to_persian_digits(candidate.age) if (locale == "fa" and candidate.age is not None) else candidate.age,
    )
    lines = [
        f"👤 {profile.nickname or empty}",
        loader.t("discover.match_score", locale, score=score_value),
        "",
        f"{loader.t('profile.gender_label', locale)}: {gender_label(loader, profile.gender, locale)}",
        f"{loader.t('discover.age_label', locale)}: {age_value}",
        f"{loader.t('profile.location_label', locale)}: {location}",
        f"{loader.t('profile.goal_label', locale)}: {goal_label(loader, profile.goal, locale)}",
        f"{loader.t('profile.interests_label', locale)}: {interests_text}",
    ]
    if candidate.common_interest_codes:
        common_items = separator.join(tag_labels.get(code, code) for code in candidate.common_interest_codes)
        lines.append(loader.t("discover.reason_interests", locale, items=common_items))
    if profile.goal and viewer_profile is not None and profile.goal == viewer_profile.goal:
        lines.append(loader.t("discover.reason_same_goal", locale, goal=goal_label(loader, profile.goal, locale)))
    if viewer_profile is not None and profile.city_id is not None and profile.city_id == viewer_profile.city_id:
        lines.append(loader.t("discover.reason_city_same", locale))
    elif viewer_profile is not None and profile.province_code and profile.province_code == viewer_profile.province_code:
        lines.append(loader.t("discover.reason_city_province", locale))

    last_seen = candidate.target_user.last_seen_at
    if last_seen is not None:
        seen = last_seen if last_seen.tzinfo is not None else last_seen.replace(tzinfo=UTC)
        days = (datetime.now(UTC) - seen).days
        activity_key = (
            "discover.active_today" if days <= 1 else
            "discover.active_week" if days <= 7 else
            "discover.active_month" if days <= 30 else
            "discover.active_inactive"
        )
        lines.append(f"{loader.t('discover.activity_label', locale)}: {loader.t(activity_key, locale)}")
    if profile.bio:
        lines += ["", f"{loader.t('profile.bio_label', locale)}:\n{profile.bio}"]
    if profile.is_photo_verified:
        lines.append(loader.t("profile.verified_badge", locale))
    return "\n".join(lines)


def make_chat_service(data: dict[str, Any]):
    from dating_bot.infrastructure.storage import make_storage
    from dating_bot.services.chat_service import ChatService

    media = data.get("media_storage") or make_storage(data["settings"], "media")
    return ChatService(data["session"], data["settings"], media)


def make_game_service(data: dict[str, Any]):
    from dating_bot.services.game_service import GameService

    return GameService(data["session"], data["settings"])


async def recipient_telegram_id(data: dict[str, Any], user_id: str) -> int:
    return await make_matching_service(data).get_telegram_id(user_id)


def make_admin_service(data: dict[str, Any]):
    from dating_bot.infrastructure.storage import make_storage
    from dating_bot.services.admin_service import AdminService

    media = data.get("media_storage") or make_storage(data["settings"], "media")
    return AdminService(
        data["session"],
        data["settings"],
        media,
        data.get("photos_storage"),
        data.get("evidence_storage"),
    )


def make_moderation_service(data: dict[str, Any]):
    from dating_bot.infrastructure.storage import make_storage
    from dating_bot.services.moderation_service import ModerationService

    media = data.get("media_storage") or make_storage(data["settings"], "media")
    return ModerationService(
        data["session"],
        data["settings"],
        media,
        data.get("photos_storage"),
        data.get("evidence_storage"),
    )


def make_payment_service(data: dict[str, Any]):
    from dating_bot.services.payment_service import PaymentService

    return PaymentService(data["session"], data["settings"])


def make_referral_service(data: dict[str, Any]):
    from dating_bot.services.referral_service import ReferralService

    return ReferralService(data["session"], data["settings"])
