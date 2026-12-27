import io
from datetime import UTC, datetime, timedelta

import pytest
from PIL import Image

from dating_bot.domain.errors import ValidationError
from dating_bot.domain.validation import GESTURES
from dating_bot.services.photo_service import PhotoService
from dating_bot.services.registration_service import RegistrationService


def _image_bytes(fmt="PNG", size=(2200, 1100)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (30, 90, 160)).save(buffer, format=fmt)
    return buffer.getvalue()


async def _user(session, settings, telegram_id=777001):
    service = RegistrationService(session, settings)
    return await service.get_or_create_user(telegram_id)


async def test_profile_photo_upload_reencodes_and_resizes(session, settings, photos_storage):
    user = await _user(session, settings)
    photos = PhotoService(session, settings, photos_storage, photos_storage)
    photo = await photos.upload_profile_photo(user.id, _image_bytes())
    assert photo.status == "pending"
    assert photo.is_primary is False
    assert photo.width == 1600 and photo.height == 800
    assert len(photo.sha256) == 64 and len(photo.perceptual_hash) == 16
    stored = await photos_storage.get(photo.object_key)
    assert stored[:2] == b"\xff\xd8"  # always re-encoded JPEG


async def test_profile_photo_rejects_non_images(session, settings, photos_storage):
    user = await _user(session, settings)
    photos = PhotoService(session, settings, photos_storage, photos_storage)
    with pytest.raises(ValidationError):
        await photos.upload_profile_photo(user.id, b"not an image")
    with pytest.raises(ValidationError):
        await photos.upload_profile_photo(user.id, b"")


async def test_photo_decision_primary_and_reject_deletes(session, settings, photos_storage):
    user = await _user(session, settings)
    photos = PhotoService(session, settings, photos_storage, photos_storage)
    first = await photos.upload_profile_photo(user.id, _image_bytes(size=(100, 80)))
    second = await photos.upload_profile_photo(user.id, _image_bytes(size=(100, 80)))
    approved = await photos.decide_profile_photo(first.id, approve=True)
    assert approved is not None and approved.is_primary is True and approved.status == "approved"
    approved2 = await photos.decide_profile_photo(second.id, approve=True)
    assert approved2 is not None and approved2.is_primary is False

    rejected = await photos.upload_profile_photo(user.id, _image_bytes(size=(100, 80)))
    rejected_key = rejected.object_key
    assert await photos.decide_profile_photo(rejected.id, approve=False) is None
    assert not await photos_storage.exists(rejected_key)
    assert await photos.users.get_photo(rejected.id) is None


async def test_verification_happy_path_deletes_photo(session, settings, photos_storage, evidence_storage):
    user = await _user(session, settings)
    service = RegistrationService(session, settings)
    await service.users.get_or_create_profile(user.id)
    await session.commit()
    photos = PhotoService(session, settings, photos_storage, evidence_storage)
    attempt = await photos.create_verification_attempt(user.id)
    assert attempt.gesture in GESTURES
    attempt = await photos.upload_verification_photo(user.id, attempt.id, _image_bytes(size=(120, 90)))
    assert attempt.object_key is not None
    assert await evidence_storage.exists(attempt.object_key)

    decided = await photos.decide_verification(attempt.id, approve=True)
    assert decided.status == "verified"
    assert decided.object_key is None
    profile = await service.get_profile(user.id)
    assert profile is not None and profile.is_photo_verified is True


async def test_verification_expiry_purge(session, settings, photos_storage, evidence_storage):
    user = await _user(session, settings)
    photos = PhotoService(session, settings, photos_storage, evidence_storage)
    attempt = await photos.create_verification_attempt(user.id)
    attempt = await photos.upload_verification_photo(user.id, attempt.id, _image_bytes(size=(120, 90)))
    key = attempt.object_key
    attempt.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await session.commit()

    purged = await photos.purge_expired_verifications()
    assert purged == 1
    assert key is not None and not await evidence_storage.exists(key)
    refreshed = await photos.users.get_verification(attempt.id)
    assert refreshed is not None and refreshed.status == "expired" and refreshed.object_key is None
