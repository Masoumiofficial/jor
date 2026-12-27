"""User/profile repository.

Sensitive Telegram ids never touch the database in raw form: lookups go
through the HMAC blind index and values are stored AES-GCM encrypted with
a per-user data key wrapped by the KEK (see infrastructure/crypto.py).
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from dating_bot.infrastructure.config import Settings
from dating_bot.infrastructure.crypto import BlindIndex, FieldCipher, KeyWrapper
from dating_bot.repositories.models import (
    AppUser,
    Block,
    ConsentRecord,
    ContactExchange,
    Conversation,
    Entitlement,
    GameParticipant,
    GameSession,
    Like,
    Message,
    MessageDelivery,
    PhotoVerification,
    Preference,
    ProcessedUpdate,
    Profile,
    ProfileInterest,
    ProfilePhoto,
    Referral,
    StarInvoice,
    StarTransaction,
    UserBadge,
    UserIdentity,
)


class UserRepository:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self._blind = BlindIndex(settings.pepper_bytes)
        self._wrapper = KeyWrapper(settings.kek_bytes)

    # --- identity ---------------------------------------------------------
    def telegram_hmac(self, telegram_id: int) -> str:
        return self._blind.index(str(telegram_id))

    async def get_user_by_telegram_id(self, telegram_id: int) -> AppUser | None:
        hmac_value = self.telegram_hmac(telegram_id)
        result = await self.session.scalars(
            select(AppUser)
            .join(UserIdentity, UserIdentity.user_id == AppUser.id)
            .where(UserIdentity.telegram_id_hmac == hmac_value)
        )
        return result.first()

    async def create_user_with_identity(self, telegram_id: int) -> AppUser:
        cipher = FieldCipher.generate()
        user = AppUser(state="draft")
        self.session.add(user)
        await self.session.flush()  # assigns user.id default via mapper flush
        identity = UserIdentity(
            user_id=user.id,
            telegram_id_enc=cipher.encrypt(str(telegram_id)),
            telegram_id_hmac=self.telegram_hmac(telegram_id),
            wrapped_dek=self._wrapper.wrap(cipher.key_bytes),
        )
        self.session.add(identity)
        await self.session.flush()
        return user

    async def get_user(self, user_id: str) -> AppUser | None:
        return await self.session.get(AppUser, user_id)

    async def get_identity(self, user_id: str) -> UserIdentity | None:
        result = await self.session.scalars(
            select(UserIdentity).where(UserIdentity.user_id == user_id)
        )
        return result.first()

    async def user_cipher(self, user_id: str) -> FieldCipher:
        identity = await self.get_identity(user_id)
        if identity is None:
            raise LookupError(f"no identity for user {user_id}")
        return FieldCipher(self._wrapper.unwrap(identity.wrapped_dek))

    # --- consents ---------------------------------------------------------
    async def add_consents(self, user_id: str, consents: dict[str, str]) -> None:
        existing = (
            await self.session.scalars(
                select(ConsentRecord).where(ConsentRecord.user_id == user_id)
            )
        ).all()
        have = {(row.consent_type, row.version) for row in existing}
        for consent_type, version in consents.items():
            if (consent_type, version) not in have:
                self.session.add(
                    ConsentRecord(user_id=user_id, consent_type=consent_type, version=version)
                )
        await self.session.flush()

    async def consents_map(self, user_id: str) -> dict[str, set[str]]:
        rows = (
            await self.session.scalars(
                select(ConsentRecord).where(ConsentRecord.user_id == user_id)
            )
        ).all()
        result: dict[str, set[str]] = {}
        for row in rows:
            result.setdefault(row.consent_type, set()).add(row.version)
        return result

    # --- profile ----------------------------------------------------------
    async def get_profile(self, user_id: str) -> Profile | None:
        result = await self.session.scalars(select(Profile).where(Profile.user_id == user_id))
        return result.first()

    async def get_or_create_profile(self, user_id: str) -> Profile:
        profile = await self.get_profile(user_id)
        if profile is None:
            profile = Profile(user_id=user_id, status="draft")
            self.session.add(profile)
            await self.session.flush()
        return profile

    async def replace_interests(self, user_id: str, tag_codes: list[str]) -> None:
        await self.session.execute(
            delete(ProfileInterest).where(ProfileInterest.user_id == user_id)
        )
        for code in tag_codes:
            self.session.add(ProfileInterest(user_id=user_id, tag_code=code))
        await self.session.flush()

    async def list_interest_codes(self, user_id: str) -> list[str]:
        result = await self.session.scalars(
            select(ProfileInterest.tag_code)
            .where(ProfileInterest.user_id == user_id)
            .order_by(ProfileInterest.tag_code)
        )
        return list(result.all())

    async def get_preference(self, user_id: str) -> Preference | None:
        result = await self.session.scalars(select(Preference).where(Preference.user_id == user_id))
        return result.first()

    async def get_or_create_preference(self, user_id: str) -> Preference:
        pref = await self.get_preference(user_id)
        if pref is None:
            pref = Preference(user_id=user_id)
            self.session.add(pref)
            await self.session.flush()
        return pref

    # --- photos -----------------------------------------------------------
    async def add_photo(self, photo: ProfilePhoto) -> ProfilePhoto:
        self.session.add(photo)
        await self.session.flush()
        return photo

    async def list_photos(self, user_id: str) -> list[ProfilePhoto]:
        result = await self.session.scalars(
            select(ProfilePhoto)
            .where(ProfilePhoto.user_id == user_id)
            .order_by(ProfilePhoto.created_at)
        )
        return list(result.all())

    async def get_photo(self, photo_id: str) -> ProfilePhoto | None:
        return await self.session.get(ProfilePhoto, photo_id)

    async def add_verification(self, attempt: PhotoVerification) -> PhotoVerification:
        self.session.add(attempt)
        await self.session.flush()
        return attempt

    async def get_verification(self, attempt_id: str) -> PhotoVerification | None:
        return await self.session.get(PhotoVerification, attempt_id)

    async def list_expired_verifications(self, now: datetime) -> list[PhotoVerification]:
        result = await self.session.scalars(
            select(PhotoVerification).where(
                ((PhotoVerification.status == "pending") & (PhotoVerification.expires_at < now))
                | (
                    PhotoVerification.status.in_(["verified", "rejected"])
                    & (PhotoVerification.object_key.is_not(None))
                )
            )
        )
        return list(result.all())

    # --- deletion / idempotency ------------------------------------------
    async def delete_user_tree(self, user_id: str) -> list[str]:
        """Hard-delete every row of a user; returns storage object keys.

        Deleting the UserIdentity row also destroys the wrapped DEK, which
        crypto-shreds every field encrypted with it (PHASE1 §6).
        """
        photos = await self.list_photos(user_id)
        verifications = (
            await self.session.scalars(
                select(PhotoVerification).where(PhotoVerification.user_id == user_id)
            )
        ).all()
        keys = [p.object_key for p in photos]
        keys += [v.object_key for v in verifications if v.object_key]

        # Chat/game tree (Phase 4): collect media objects first, then remove
        # rows explicitly so deletion also holds where FK cascades are off.
        conversations = (
            await self.session.scalars(
                select(Conversation).where(
                    (Conversation.user_a_id == user_id) | (Conversation.user_b_id == user_id)
                )
            )
        ).all()
        conversation_ids = [c.id for c in conversations]
        if conversation_ids:
            messages = (
                await self.session.scalars(
                    select(Message).where(Message.conversation_id.in_(conversation_ids))
                )
            ).all()
            for message in messages:
                if message.object_key:
                    keys.append(message.object_key)
                if message.blur_object_key:
                    keys.append(message.blur_object_key)
            message_ids = [m.id for m in messages]
            if message_ids:
                await self.session.execute(
                    delete(MessageDelivery).where(MessageDelivery.message_id.in_(message_ids))
                )
            await self.session.execute(delete(Message).where(Message.conversation_id.in_(conversation_ids)))
            await self.session.execute(
                delete(ContactExchange).where(ContactExchange.conversation_id.in_(conversation_ids))
            )
            await self.session.execute(
                delete(GameSession).where(GameSession.conversation_id.in_(conversation_ids))
            )
            await self.session.execute(delete(Conversation).where(Conversation.id.in_(conversation_ids)))
        await self.session.execute(delete(MessageDelivery).where(MessageDelivery.recipient_id == user_id))
        await self.session.execute(delete(ContactExchange).where(ContactExchange.requested_by == user_id))
        await self.session.execute(delete(GameParticipant).where(GameParticipant.user_id == user_id))
        await self.session.execute(delete(GameSession).where(GameSession.host_user_id == user_id))
        await self.session.execute(delete(UserBadge).where(UserBadge.user_id == user_id))
        await self.session.execute(delete(Like).where((Like.actor_id == user_id) | (Like.target_id == user_id)))
        await self.session.execute(delete(Block).where((Block.blocker_id == user_id) | (Block.blocked_id == user_id)))

        await self.session.execute(delete(ProfileInterest).where(ProfileInterest.user_id == user_id))
        await self.session.execute(delete(Preference).where(Preference.user_id == user_id))
        await self.session.execute(delete(ProfilePhoto).where(ProfilePhoto.user_id == user_id))
        await self.session.execute(
            delete(PhotoVerification).where(PhotoVerification.user_id == user_id)
        )
        # Payments & referrals (Phase 6): entitlements and invoices are
        # personal and die with the account; transactions keep their
        # financial row but lose the user link (anonymised, PHASE1 §4.2).
        rewarded_as_referred = (
            await self.session.scalars(
                select(Referral).where(
                    Referral.referred_user_id == user_id,
                    Referral.reward_entitlement_id.is_not(None),
                )
            )
        ).all()
        for ref in rewarded_as_referred:
            await self.session.execute(
                update(Entitlement)
                .where(Entitlement.id == ref.reward_entitlement_id, Entitlement.revoked_at.is_(None))
                .values(revoked_at=datetime.now(UTC))
            )
        await self.session.execute(
            delete(Referral).where(
                (Referral.referrer_user_id == user_id) | (Referral.referred_user_id == user_id)
            )
        )
        await self.session.execute(delete(Entitlement).where(Entitlement.user_id == user_id))
        await self.session.execute(delete(StarInvoice).where(StarInvoice.user_id == user_id))
        await self.session.execute(
            update(StarTransaction)
            .where(StarTransaction.user_id == user_id)
            .values(user_id=None)
        )
        await self.session.execute(delete(ConsentRecord).where(ConsentRecord.user_id == user_id))
        await self.session.execute(delete(Profile).where(Profile.user_id == user_id))
        await self.session.execute(delete(UserIdentity).where(UserIdentity.user_id == user_id))
        await self.session.execute(delete(AppUser).where(AppUser.id == user_id))
        await self.session.flush()
        return keys

    async def processed_update_exists(self, update_id: int) -> bool:
        row = await self.session.get(ProcessedUpdate, update_id)
        return row is not None

    async def record_processed_update(self, update_id: int) -> bool:
        self.session.add(ProcessedUpdate(update_id=update_id))
        try:
            await self.session.commit()
            return True
        except IntegrityError:
            await self.session.rollback()
            return False

    async def purge_processed_updates(self, older_than: datetime) -> int:
        result = await self.session.execute(
            delete(ProcessedUpdate).where(ProcessedUpdate.processed_at < older_than)
        )
        await self.session.commit()
        return int(result.rowcount or 0)
