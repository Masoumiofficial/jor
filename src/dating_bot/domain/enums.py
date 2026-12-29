"""Domain enumerations (stored as plain strings in the database)."""

from __future__ import annotations

from enum import StrEnum


class UserState(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    HIDDEN = "hidden"
    SUSPENDED = "suspended"
    BANNED = "banned"
    DELETED = "deleted"


class ProfileStatus(StrEnum):
    DRAFT = "draft"          # onboarding in progress (resumable)
    ACTIVE = "active"
    HIDDEN = "hidden"
    SUSPENDED = "suspended"


class Gender(StrEnum):
    FEMALE = "female"
    MALE = "male"
    OTHER = "other"
    UNDISCLOSED = "undisclosed"


class RelationshipGoal(StrEnum):
    FRIENDSHIP = "friendship"                  # دوستی
    SERIOUS = "serious"                        # آشنایی جدی
    MARRIAGE = "marriage"                      # ازدواج
    COMPANIONSHIP = "companionship"            # هم‌صحبتی


class SeekingGender(StrEnum):
    ANY = "any"
    FEMALE = "female"
    MALE = "male"
    OTHER = "other"


class CityMode(StrEnum):
    SAME_CITY = "same_city"
    ADJACENT = "adjacent"
    SAME_PROVINCE = "same_province"
    ANYWHERE = "anywhere"
    OUTSIDE_ONLY = "outside_only"


class PhotoStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class VerificationStatus(StrEnum):
    PENDING = "pending"
    VERIFIED = "verified"
    REJECTED = "rejected"
    EXPIRED = "expired"


class ConsentType(StrEnum):
    TERMS = "terms"
    PRIVACY = "privacy"
    AGE = "age"
    ADMIN_ACCESS = "admin_access"


# Current legal-text versions. Bumping a version forces re-consent.
CURRENT_TERMS_VERSION = "2026.1"
CURRENT_PRIVACY_VERSION = "2026.1"
CURRENT_AGE_VERSION = "2026.1"
CURRENT_ADMIN_ACCESS_VERSION = "2026.1"

REQUIRED_CONSENTS: dict[ConsentType, str] = {
    ConsentType.TERMS: CURRENT_TERMS_VERSION,
    ConsentType.PRIVACY: CURRENT_PRIVACY_VERSION,
    ConsentType.AGE: CURRENT_AGE_VERSION,
    ConsentType.ADMIN_ACCESS: CURRENT_ADMIN_ACCESS_VERSION,
}


class EntitlementKind(StrEnum):
    PREMIUM = "premium"                    # undo like, advanced filters, higher daily cap
    VISIBILITY_BOOST = "visibility_boost"  # temporary discovery ranking boost
    LIKE_CREDITS = "like_credits"          # consumable extra-like balance


class InvoiceStatus(StrEnum):
    PENDING = "pending"
    PAID = "paid"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    REFUNDED = "refunded"


class StarTransactionStatus(StrEnum):
    COMPLETED = "completed"
    REFUNDED = "refunded"


class ReferralStatus(StrEnum):
    PENDING = "pending"      # registered via link, no real activity yet
    QUALIFIED = "qualified"  # real activity seen; welcome bonus granted
    REWARDED = "rewarded"    # referrer reward granted after the delay
    REJECTED = "rejected"    # fraud/abuse before reward (e.g. ban)
    REVOKED = "revoked"      # reward clawed back after a ban
