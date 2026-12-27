"""Registration and profile service (Phase 2).

Owns the onboarding state machine persisted in ``profiles``: because the
draft lives in PostgreSQL (not only in Redis FSM), a user who loses
connectivity mid-flow resumes at the first missing required step.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from dating_bot.domain.enums import (
    REQUIRED_CONSENTS,
    CityMode,
    Gender,
    RelationshipGoal,
    SeekingGender,
    UserState,
)
from dating_bot.domain.errors import DomainError, UnderageError, ValidationError
from dating_bot.domain.validation import validate_age_preference, validate_bio, validate_birth_year, validate_nickname
from dating_bot.infrastructure.config import Settings
from dating_bot.repositories.models import AppUser, Preference, Profile
from dating_bot.repositories.reference import ReferenceRepository
from dating_bot.repositories.users import UserRepository

STEP_CONSENTS = "consents"
STEP_BIRTH_YEAR = "birth_year"
STEP_NICKNAME = "nickname"
STEP_GENDER = "gender"
STEP_LOCATION = "location"
STEP_GOAL = "goal"
STEP_INTERESTS = "interests"
STEP_BIO = "bio"
STEP_PHOTO = "photo"
STEP_PREFERENCES = "preferences"

ONBOARDING_STEPS: tuple[str, ...] = (
    STEP_CONSENTS,
    STEP_BIRTH_YEAR,
    STEP_NICKNAME,
    STEP_GENDER,
    STEP_LOCATION,
    STEP_GOAL,
    STEP_INTERESTS,
    STEP_BIO,
    STEP_PHOTO,
    STEP_PREFERENCES,
)

REQUIRED_STEPS: tuple[str, ...] = (
    STEP_CONSENTS,
    STEP_BIRTH_YEAR,
    STEP_NICKNAME,
    STEP_GENDER,
    STEP_LOCATION,
    STEP_GOAL,
    STEP_INTERESTS,
)


@dataclass(frozen=True)
class ProfileProgress:
    completed: tuple[str, ...]
    required_completed: tuple[str, ...]
    next_required_step: str | None
    percent: int  # required-step completion, for the progress bar


class RegistrationService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.users = UserRepository(session, settings)
        self.reference = ReferenceRepository(session)

    # --- account bootstrap -------------------------------------------------
    async def get_or_create_user(self, telegram_id: int) -> AppUser:
        existing = await self.users.get_user_by_telegram_id(telegram_id)
        if existing is not None:
            return existing
        user = await self.users.create_user_with_identity(telegram_id)
        await self.session.commit()
        await self.session.refresh(user)
        return user

    async def touch(self, user: AppUser) -> None:
        user.last_seen_at = datetime.now(UTC)
        await self.session.commit()

    async def _require_usable(self, user_id: str) -> AppUser:
        user = await self.users.get_user(user_id)
        if user is None:
            raise DomainError("account_not_found")
        if user.state in (UserState.SUSPENDED, UserState.BANNED, UserState.DELETED):
            raise DomainError("account_suspended")
        return user

    async def accept_consents(self, user_id: str) -> None:
        await self._require_usable(user_id)
        consents = {key.value: version for key, version in REQUIRED_CONSENTS.items()}
        await self.users.add_consents(user_id, consents)
        await self.session.commit()

    async def has_required_consents(self, user_id: str) -> bool:
        held = await self.users.consents_map(user_id)
        return all(
            version in held.get(consent_type.value, set())
            for consent_type, version in REQUIRED_CONSENTS.items()
        )

    # --- draft profile fields ---------------------------------------------
    async def _draft(self, user_id: str) -> Profile:
        await self._require_usable(user_id)
        return await self.users.get_or_create_profile(user_id)

    async def _save_profile(self, profile: Profile) -> Profile:
        await self.session.commit()
        await self.session.refresh(profile)
        return profile

    async def set_onboarding_step(self, user_id: str, step: str | None) -> Profile:
        """Persist current onboarding step so a dropped connection resumes
        exactly where the user left off (not only in Redis FSM)."""
        profile = await self.users.get_or_create_profile(user_id)
        profile.onboarding_step = step
        return await self._save_profile(profile)

    async def set_nickname(self, user_id: str, raw: str) -> Profile:
        profile = await self._draft(user_id)
        profile.nickname = validate_nickname(raw)
        return await self._save_profile(profile)

    async def set_birth_year(self, user_id: str, raw: str | int) -> Profile:
        await self._require_usable(user_id)
        try:
            year = validate_birth_year(raw)
        except UnderageError:
            await self.suspend_for_underage(user_id)
            raise
        profile = await self.users.get_or_create_profile(user_id)
        profile.birth_year = year
        return await self._save_profile(profile)

    async def suspend_for_underage(self, user_id: str) -> list[str]:
        """Zero-tolerance path: hide everything, suspend, queue for review."""
        user = await self.users.get_user(user_id)
        if user is None:
            return []
        user.state = UserState.SUSPENDED
        profile = await self.users.get_profile(user_id)
        keys: list[str] = []
        if profile is not None:
            profile.status = "suspended"
            profile.bio = None
        keys = await self._delete_photo_rows(user_id)
        await self.session.commit()
        return keys

    async def _delete_photo_rows(self, user_id: str) -> list[str]:
        from sqlalchemy import delete, select

        from dating_bot.repositories.models import PhotoVerification, ProfilePhoto

        photos = (await self.session.scalars(select(ProfilePhoto).where(ProfilePhoto.user_id == user_id))).all()
        verifications = (
            await self.session.scalars(select(PhotoVerification).where(PhotoVerification.user_id == user_id))
        ).all()
        keys = [p.object_key for p in photos] + [v.object_key for v in verifications if v.object_key]
        await self.session.execute(delete(ProfilePhoto).where(ProfilePhoto.user_id == user_id))
        await self.session.execute(delete(PhotoVerification).where(PhotoVerification.user_id == user_id))
        return keys

    async def set_gender(self, user_id: str, gender: Gender | str) -> Profile:
        profile = await self._draft(user_id)
        try:
            profile.gender = Gender(gender).value
        except ValueError:
            raise ValidationError("gender_invalid") from None
        return await self._save_profile(profile)

    async def set_province(self, user_id: str, province_code: str) -> Profile:
        """Persist the province choice before the city is picked, so a
        dropped connection resumes inside the same province list."""
        profile = await self._draft(user_id)
        if await self.reference.get_province(province_code) is None:
            raise ValidationError("province_unknown")
        profile.province_code = province_code
        profile.city_id = None
        return await self._save_profile(profile)

    async def set_location(self, user_id: str, province_code: str, city_id: int) -> Profile:
        profile = await self._draft(user_id)
        province = await self.reference.get_province(province_code)
        if province is None:
            raise ValidationError("province_unknown")
        city = await self.reference.get_city(city_id)
        if city is None or city.province_code != province_code:
            raise ValidationError("city_unknown")
        profile.province_code = province_code
        profile.city_id = city_id
        return await self._save_profile(profile)

    async def set_goal(self, user_id: str, goal: RelationshipGoal | str) -> Profile:
        profile = await self._draft(user_id)
        try:
            profile.goal = RelationshipGoal(goal).value
        except ValueError:
            raise ValidationError("goal_invalid") from None
        return await self._save_profile(profile)

    async def set_bio(self, user_id: str, raw: str | None) -> Profile:
        profile = await self._draft(user_id)
        profile.bio = validate_bio(raw, max_length=self.settings.bio_max_length)
        return await self._save_profile(profile)

    async def set_interests(self, user_id: str, tag_codes: list[str]) -> Profile:
        await self._require_usable(user_id)
        codes = list(dict.fromkeys(tag_codes))
        if len(codes) > self.settings.max_interests:
            raise ValidationError("interests_too_many", max=self.settings.max_interests)
        if codes and not await self.reference.tags_exist(codes):
            raise ValidationError("interest_unknown")
        await self.users.replace_interests(user_id, codes)
        await self.session.commit()
        return await self.users.get_or_create_profile(user_id)

    async def set_preferences(
        self,
        user_id: str,
        *,
        seeking_gender: SeekingGender | str | None = None,
        age_min: int | None = None,
        age_max: int | None = None,
        city_mode: CityMode | str | None = None,
        seeking_goal: RelationshipGoal | str | None | object = ...,
    ) -> Preference:
        await self._require_usable(user_id)
        pref = await self.users.get_or_create_preference(user_id)
        if seeking_gender is not None:
            try:
                pref.seeking_gender = SeekingGender(seeking_gender).value
            except ValueError:
                raise ValidationError("seeking_gender_invalid") from None
        if city_mode is not None:
            try:
                pref.city_mode = CityMode(city_mode).value
            except ValueError:
                raise ValidationError("city_mode_invalid") from None
        new_min = pref.age_min if age_min is None else age_min
        new_max = pref.age_max if age_max is None else age_max
        validate_age_preference(new_min, new_max)
        pref.age_min, pref.age_max = new_min, new_max
        if seeking_goal is not ...:
            if seeking_goal is None:
                pref.seeking_goal = None
            else:
                try:
                    pref.seeking_goal = RelationshipGoal(seeking_goal).value  # type: ignore[arg-type]
                except ValueError:
                    raise ValidationError("goal_invalid") from None
        await self.session.commit()
        await self.session.refresh(pref)
        return pref

    # --- completion / visibility ------------------------------------------
    async def progress(self, user_id: str) -> ProfileProgress:
        profile = await self.users.get_profile(user_id)
        interests = await self.users.list_interest_codes(user_id)
        photos = await self.users.list_photos(user_id)
        preference = await self.users.get_preference(user_id)
        consents_ok = await self.has_required_consents(user_id)

        done: dict[str, bool] = {
            STEP_CONSENTS: consents_ok,
            STEP_BIRTH_YEAR: bool(profile and profile.birth_year),
            STEP_NICKNAME: bool(profile and profile.nickname),
            STEP_GENDER: bool(profile and profile.gender),
            STEP_LOCATION: bool(profile and profile.province_code and profile.city_id),
            STEP_GOAL: bool(profile and profile.goal),
            STEP_INTERESTS: len(interests) >= 1,
            STEP_BIO: bool(profile and profile.bio),
            STEP_PHOTO: len(photos) >= 1,
            STEP_PREFERENCES: preference is not None,
        }
        completed = tuple(step for step in ONBOARDING_STEPS if done[step])
        required = tuple(step for step in REQUIRED_STEPS if done[step])
        next_step = next((s for s in REQUIRED_STEPS if not done[s]), None)
        percent = round(len(required) / len(REQUIRED_STEPS) * 100)
        return ProfileProgress(completed, required, next_step, percent)

    async def complete_profile(self, user_id: str) -> Profile:
        await self._require_usable(user_id)
        progress = await self.progress(user_id)
        if progress.next_required_step is not None:
            raise ValidationError("profile_incomplete", step=progress.next_required_step)
        profile = await self.users.get_or_create_profile(user_id)
        profile.status = "active"
        profile.onboarding_step = None
        user = await self.users.get_user(user_id)
        if user is not None and user.state in (UserState.DRAFT, UserState.HIDDEN):
            user.state = UserState.ACTIVE
        await self.session.commit()
        await self.session.refresh(profile)
        return profile

    async def set_profile_hidden(self, user_id: str, hidden: bool) -> Profile:
        profile = await self._draft(user_id)
        if profile.status not in ("active", "hidden"):
            raise ValidationError("profile_not_active")
        profile.status = "hidden" if hidden else "active"
        return await self._save_profile(profile)

    async def get_profile(self, user_id: str) -> Profile | None:
        return await self.users.get_profile(user_id)

    async def set_only_photo_verified(self, user_id: str, value: bool) -> Preference:
        """Premium advanced filter flag. Stored for everyone, but the
        discovery service only applies it while premium is active."""
        await self._require_usable(user_id)
        pref = await self.users.get_or_create_preference(user_id)
        pref.only_photo_verified = bool(value)
        await self.session.commit()
        await self.session.refresh(pref)
        return pref

    async def get_preferences(self, user_id: str) -> Preference | None:
        return await self.users.get_preference(user_id)

    async def list_interest_codes(self, user_id: str) -> list[str]:
        return await self.users.list_interest_codes(user_id)

    async def allowlisted_admin_ids(self) -> set[str]:  # Phase 5 seam (kept tiny)
        return set()

    # --- deletion -----------------------------------------------------------
    async def delete_account(self, user_id: str) -> list[str]:
        """Hard-delete the account; returns storage keys to unlink.

        Deleting the identity row destroys the wrapped DEK, so every field
        encrypted with it becomes unrecoverable (crypto-shredding).
        """
        keys = await self.users.delete_user_tree(user_id)
        await self.session.commit()
        return keys
