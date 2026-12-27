"""Profile photos and optional gesture verification.

Rules enforced here (Phase 2):
- every upload is re-encoded (EXIF stripped by construction),
- profile photos start as *pending* and are only public after an approval
  decision (the admin decision point is wired in Phase 5; the service
  method exists and is tested now),
- a verification attempt's photo lives in the restricted evidence bucket
  and is deleted immediately when the attempt is decided, and by the
  expiry purge otherwise; no biometric template is ever stored.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from dating_bot.domain.enums import PhotoStatus, VerificationStatus
from dating_bot.domain.errors import DomainError, ValidationError
from dating_bot.domain.validation import GESTURES
from dating_bot.infrastructure.config import Settings
from dating_bot.infrastructure.images import process_image_bytes
from dating_bot.infrastructure.storage import ObjectStorage
from dating_bot.repositories.models import PhotoVerification, ProfilePhoto
from dating_bot.repositories.users import UserRepository

log = logging.getLogger(__name__)


def _as_utc(value: datetime) -> datetime:
    """SQLite returns naive datetimes; normalise before comparing."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


class PhotoService:
    def __init__(
        self,
        session: AsyncSession,
        settings: Settings,
        photos_storage: ObjectStorage,
        evidence_storage: ObjectStorage,
    ) -> None:
        self.session = session
        self.settings = settings
        self.users = UserRepository(session, settings)
        self.photos = photos_storage
        self.evidence = evidence_storage

    # --- profile photos -----------------------------------------------------
    async def upload_profile_photo(self, user_id: str, raw: bytes) -> ProfilePhoto:
        processed = await asyncio.to_thread(process_image_bytes, raw)
        key = f"{user_id}/{uuid.uuid4()}.jpg"
        await self.photos.put(key, processed.data, processed.content_type)
        photo = ProfilePhoto(
            user_id=user_id,
            object_key=key,
            status=PhotoStatus.PENDING.value,
            is_primary=False,
            content_type=processed.content_type,
            size_bytes=len(processed.data),
            width=processed.width,
            height=processed.height,
            sha256=processed.sha256,
            perceptual_hash=processed.perceptual_hash,
        )
        self.session.add(photo)
        try:
            await self.session.commit()
            await self.session.refresh(photo)
        except Exception:
            await self.photos.delete(key)
            raise
        return photo

    async def list_photos(self, user_id: str) -> list[ProfilePhoto]:
        return await self.users.list_photos(user_id)

    async def decide_profile_photo(self, photo_id: str, *, approve: bool) -> ProfilePhoto | None:
        """Moderation decision (invoked by the admin panel in Phase 5)."""
        photo = await self.users.get_photo(photo_id)
        if photo is None:
            return None
        if approve:
            existing_primary = any(
                p.is_primary and p.status == PhotoStatus.APPROVED.value
                for p in await self.users.list_photos(photo.user_id)
            )
            photo.status = PhotoStatus.APPROVED.value
            photo.is_primary = not existing_primary
            await self.session.commit()
            await self.session.refresh(photo)
            return photo
        # Rejected: remove the object and the row entirely.
        key = photo.object_key
        await self.session.delete(photo)
        await self.session.commit()
        await self.photos.delete(key)
        return None

    # --- gesture verification ----------------------------------------------
    async def create_verification_attempt(self, user_id: str) -> PhotoVerification:
        attempt = PhotoVerification(
            user_id=user_id,
            gesture=secrets.choice(GESTURES),
            status=VerificationStatus.PENDING.value,
            expires_at=datetime.now(UTC) + timedelta(minutes=15),
        )
        self.session.add(attempt)
        await self.session.commit()
        await self.session.refresh(attempt)
        return attempt

    async def upload_verification_photo(self, user_id: str, attempt_id: str, raw: bytes) -> PhotoVerification:
        attempt = await self.users.get_verification(attempt_id)
        if attempt is None or attempt.user_id != user_id:
            raise DomainError("verification_not_found")
        if attempt.status != VerificationStatus.PENDING.value:
            raise ValidationError("verification_already_decided")
        if _as_utc(attempt.expires_at) < datetime.now(UTC):
            attempt.status = VerificationStatus.EXPIRED.value
            await self.session.commit()
            raise ValidationError("verification_expired")

        processed = await asyncio.to_thread(process_image_bytes, raw)
        key = f"verification/{user_id}/{uuid.uuid4()}.jpg"
        if attempt.object_key:
            await self.evidence.delete(attempt.object_key)
        await self.evidence.put(key, processed.data, processed.content_type)
        attempt.object_key = key
        await self.session.commit()
        await self.session.refresh(attempt)
        return attempt

    async def decide_verification(self, attempt_id: str, *, approve: bool) -> PhotoVerification:
        """Decide an attempt and delete its photo immediately afterwards."""
        attempt = await self.users.get_verification(attempt_id)
        if attempt is None:
            raise DomainError("verification_not_found")
        attempt.status = (
            VerificationStatus.VERIFIED.value if approve else VerificationStatus.REJECTED.value
        )
        attempt.decided_at = datetime.now(UTC)
        if approve:
            profile = await self.users.get_or_create_profile(attempt.user_id)
            profile.is_photo_verified = True
        key, attempt.object_key = attempt.object_key, None
        await self.session.commit()
        if key:
            await self.evidence.delete(key)
        await self.session.refresh(attempt)
        return attempt

    async def purge_expired_verifications(self, now: datetime | None = None) -> int:
        """Worker entry point: delete expired/leftover verification photos."""
        moment = now or datetime.now(UTC)
        attempts = await self.users.list_expired_verifications(moment)
        count = 0
        for attempt in attempts:
            if attempt.object_key:
                await self.evidence.delete(attempt.object_key)
                attempt.object_key = None
                count += 1
            if attempt.status == VerificationStatus.PENDING.value:
                attempt.status = VerificationStatus.EXPIRED.value
        if attempts:
            await self.session.commit()
        return count
