import io

import pytest
from PIL import Image

from dating_bot.domain.errors import DomainError, UnderageError, ValidationError
from dating_bot.services.photo_service import PhotoService
from dating_bot.services.registration_service import RegistrationService


def _jpeg_bytes(size=(64, 48)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (120, 40, 200)).save(buffer, format="JPEG")
    return buffer.getvalue()


async def _complete(service: RegistrationService, user_id: str) -> None:
    await service.accept_consents(user_id)
    await service.set_birth_year(user_id, "۱۳۷۵")
    await service.set_nickname(user_id, "علي‌رضا")
    await service.set_gender(user_id, "female")
    cities, _ = await service.reference.list_cities("tehran")
    await service.set_location(user_id, "tehran", cities[0].id)
    await service.set_goal(user_id, "friendship")
    await service.set_interests(user_id, ["music", "travel"])
    await service.set_bio(user_id, "سلام! دوست دارم کتاب و سفر.")
    await service.set_preferences(
        user_id, seeking_gender="male", age_min=20, age_max=40, city_mode="same_province", seeking_goal=None
    )
    await service.complete_profile(user_id)


async def test_get_or_create_user_is_idempotent_and_encrypted(session, settings):
    service = RegistrationService(session, settings)
    first = await service.get_or_create_user(555_001)
    second = await service.get_or_create_user(555_001)
    assert first.id == second.id

    identity = await service.users.get_identity(first.id)
    assert identity is not None
    assert "555001" not in identity.telegram_id_enc
    assert len(identity.telegram_id_hmac) == 64
    cipher = await service.users.user_cipher(first.id)
    assert cipher.decrypt(identity.telegram_id_enc) == "555001"


async def test_full_registration_activation(session, settings):
    service = RegistrationService(session, settings)
    user = await service.get_or_create_user(555_002)
    assert not await service.has_required_consents(user.id)
    with pytest.raises(ValidationError):
        await service.complete_profile(user.id)

    await _complete(service, user.id)
    profile = await service.get_profile(user.id)
    assert profile is not None
    assert profile.status == "active"
    assert profile.nickname == "علی‌رضا"  # Arabic ي/ك normalised to Persian
    assert profile.birth_year == 1375
    assert profile.is_photo_verified is False
    refreshed = await service.users.get_user(user.id)
    assert refreshed is not None and refreshed.state == "active"
    progress = await service.progress(user.id)
    assert progress.percent == 100
    assert progress.next_required_step is None


async def test_draft_resume_progress(session, settings):
    service = RegistrationService(session, settings)
    user = await service.get_or_create_user(555_003)
    await service.accept_consents(user.id)
    await service.set_birth_year(user.id, 1370)
    await service.set_nickname(user.id, "سارا")
    await service.set_onboarding_step(user.id, "gender")
    profile = await service.get_profile(user.id)
    assert profile is not None and profile.onboarding_step == "gender" and profile.status == "draft"
    progress = await service.progress(user.id)
    assert progress.next_required_step == "gender"
    assert 0 < progress.percent < 100


async def test_underage_is_suspended(session, settings):
    service = RegistrationService(session, settings)
    user = await service.get_or_create_user(555_004)
    await service.accept_consents(user.id)
    with pytest.raises(UnderageError):
        await service.set_birth_year(user.id, 1395)
    refreshed = await service.users.get_user(user.id)
    assert refreshed is not None and refreshed.state == "suspended"
    with pytest.raises(DomainError):
        await service.set_nickname(user.id, "x")


async def test_location_and_interests_validation(session, settings):
    service = RegistrationService(session, settings)
    user = await service.get_or_create_user(555_005)
    cities, _ = await service.reference.list_cities("tehran")
    with pytest.raises(ValidationError):
        await service.set_location(user.id, "isfahan", cities[0].id)  # tehran city in isfahan
    with pytest.raises(ValidationError):
        await service.set_interests(user.id, ["not-a-real-tag"])
    with pytest.raises(ValidationError):
        await service.set_interests(user.id, [f"tag{i}" for i in range(20)])
    await service.set_interests(user.id, ["music"])
    await service.set_interests(user.id, ["travel", "books"])
    assert await service.list_interest_codes(user.id) == ["books", "travel"]


async def test_preferences_validation_and_partial_update(session, settings):
    service = RegistrationService(session, settings)
    user = await service.get_or_create_user(555_006)
    with pytest.raises(ValidationError):
        await service.set_preferences(user.id, age_min=17, age_max=30)
    pref = await service.set_preferences(user.id, age_min=22)
    assert pref.age_min == 22
    pref = await service.set_preferences(user.id, seeking_gender="male")
    assert pref.age_min == 22 and pref.seeking_gender == "male"  # partial keeps prior values


async def test_hide_and_show_profile(session, settings):
    service = RegistrationService(session, settings)
    user = await service.get_or_create_user(555_007)
    await _complete(service, user.id)
    hidden = await service.set_profile_hidden(user.id, True)
    assert hidden.status == "hidden"
    shown = await service.set_profile_hidden(user.id, False)
    assert shown.status == "active"


async def test_delete_account_hard_deletes_and_returns_keys(session, settings, photos_storage):
    service = RegistrationService(session, settings)
    user = await service.get_or_create_user(555_008)
    await _complete(service, user.id)
    photos = PhotoService(session, settings, photos_storage, photos_storage)
    photo = await photos.upload_profile_photo(user.id, _jpeg_bytes())
    assert await photos_storage.exists(photo.object_key)

    keys = await service.delete_account(user.id)
    assert photo.object_key in keys
    assert await service.users.get_user(user.id) is None
    assert await service.get_profile(user.id) is None
    assert await service.users.get_user_by_telegram_id(555_008) is None
    # Handler-side cleanup (as in profile.delete_confirmed):
    for key in keys:
        await photos_storage.delete(key)
    assert not await photos_storage.exists(photo.object_key)


async def test_processed_update_idempotency(session, settings):
    repo = RegistrationService(session, settings).users
    assert await repo.record_processed_update(987654321) is True
    assert await repo.record_processed_update(987654321) is False
    assert await repo.processed_update_exists(987654321) is True
