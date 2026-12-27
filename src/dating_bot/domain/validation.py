"""Pure validation rules for onboarding/profile fields (no I/O)."""

from __future__ import annotations

import re

from dating_bot.domain.errors import UnderageError, ValidationError
from dating_bot.shared.persian import jalali_year_now, normalize_text, parse_int

_CONTACT_RE = re.compile(
    r"(https?://|www\.|t\.me/|@[A-Za-z0-9_]{4,}|\+?\d[\d\s\-]{8,}\d)",
    re.IGNORECASE,
)
_CARD_RE = re.compile(r"(?:\d[ \-]?){13,19}\d")
_NICKNAME_FORBIDDEN = ("http", "www.", "@", "t.me")


def validate_nickname(raw: str) -> str:
    text = normalize_text(raw)
    if len(text) < 2:
        raise ValidationError("nickname_too_short")
    if len(text) > 30:
        raise ValidationError("nickname_too_long")
    lowered = text.lower()
    if any(token in lowered for token in _NICKNAME_FORBIDDEN):
        raise ValidationError("nickname_has_contact")
    if _CONTACT_RE.search(text) or _CARD_RE.fullmatch(text.replace(" ", "")):
        raise ValidationError("nickname_has_contact")
    # Letters (incl. Persian), digits, space and ZWNJ only.
    if not re.fullmatch(r"[\w\u200c\- ]+", text, flags=re.UNICODE):
        raise ValidationError("nickname_invalid_chars")
    return text


def validate_birth_year(raw: str | int, *, current_jalali_year: int | None = None) -> int:
    """Validate a Jalali birth year and enforce the 18+ gate.

    Only the year is collected (no day/month, no identity documents —
    PHASE1 A2).  A year difference below 18 is rejected as underage;
    callers suspend the account (see RegistrationService).
    """
    year = parse_int(raw) if isinstance(raw, str) else raw
    if year is None:
        raise ValidationError("birth_year_not_number")
    now_jy = current_jalali_year or jalali_year_now()
    if year > now_jy:
        raise ValidationError("birth_year_future")
    if year < now_jy - 110:
        raise ValidationError("birth_year_implausible")
    if now_jy - year < 18:
        raise UnderageError()
    return year


def validate_bio(raw: str | None, *, max_length: int = 300) -> str | None:
    if raw is None:
        return None
    text = normalize_text(raw)
    if not text:
        return None
    if len(text) > max_length:
        raise ValidationError("bio_too_long", max=max_length)
    if _CONTACT_RE.search(text):
        raise ValidationError("bio_has_contact")
    compact = re.sub(r"[\s\-]", "", text)
    if _CARD_RE.search(compact):
        raise ValidationError("bio_has_contact")
    return text


def validate_intro_message(raw: str, *, max_length: int = 240) -> str:
    """Validate the optional message attached to a like.

    It is delivered only after a mutual match, but it must still meet the
    same no-contact-info bar as chat messages from the very first word.
    """
    text = normalize_text(raw or "")
    if not text:
        raise ValidationError("intro_empty")
    if len(text) > max_length:
        raise ValidationError("intro_too_long", max=max_length)
    if _CONTACT_RE.search(text):
        raise ValidationError("intro_has_contact")
    compact = re.sub(r"[\s\-]", "", text)
    if _CARD_RE.search(compact):
        raise ValidationError("intro_has_contact")
    return text


def validate_age_preference(age_min: int, age_max: int) -> tuple[int, int]:
    if age_min < 18 or age_max < 18:
        raise ValidationError("age_pref_under_18")
    if age_min > 100 or age_max > 100:
        raise ValidationError("age_pref_implausible")
    if age_min > age_max:
        raise ValidationError("age_pref_range")
    return age_min, age_max


GESTURES: tuple[str, ...] = (
    "peace_sign",       # علامت پیروزی کنار صورت
    "thumbs_up",        # شست رو به بالا
    "hand_on_chin",     # دست زیر چانه
    "open_palm",        # کف دست باز رو به دوربین
    "point_up",         # اشاره با انگشت به بالا
)
