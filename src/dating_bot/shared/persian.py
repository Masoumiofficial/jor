"""Persian text normalisation, digit handling and Jalali dates.

All user input passes through :func:`normalize_text` / :func:`parse_int`
before validation, so Persian (۰-۹) and Arabic-Indic (٠-٩) digits, Arabic
``ي/ك`` and tatweel are handled in exactly one place.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, timedelta

_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")
_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_AR_TO_FA = str.maketrans({"ي": "ی", "ك": "ک", "ة": "ه", "ؤ": "و", "إ": "ا", "أ": "ا"})
_ZWNJ = "\u200c"
_TATWEEL = "\u0640"

_INT_RE = re.compile(r"-?\d+")


def normalize_text(value: str) -> str:
    """Canonicalise Persian/Arabic input for storage and comparison."""
    text = unicodedata.normalize("NFC", value or "")
    text = text.translate(_AR_TO_FA).replace(_TATWEEL, "")
    text = text.translate(_FA_DIGITS).translate(_AR_DIGITS)
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\s*\n\s*", "\n", text)
    return text.strip()


def to_persian_digits(value: object) -> str:
    """Render Latin digits as Persian digits for display."""
    return str(value).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def parse_int(value: str) -> int | None:
    """Parse an integer written with Persian, Arabic or Latin digits."""
    text = normalize_text(value or "")
    match = _INT_RE.fullmatch(text.replace(",", "").replace("٬", ""))
    if match is None:
        return None
    try:
        return int(match.group(0))
    except ValueError:
        return None


def digit_count(value: str) -> int:
    return sum(ch.isdigit() for ch in normalize_text(value))


# --- Jalali (Shamsi) calendar -------------------------------------------------
# Arithmetic Jalali conversion anchored at 1400-01-01 == 2021-03-21.
# Leap years follow the 33-year cycle positions {1,5,9,13,17,22,26,30},
# which is exact for the modern era this service displays (Nowruz dates
# 1402..1406 are covered by tests). It is used for display and for the
# birth-year age gate only — never for legal timestamps (those stay UTC).

_EPOCH_JY = 1400
_EPOCH_GREGORIAN = date(2021, 3, 21)
_LEAP_POSITIONS = {1, 5, 9, 13, 17, 22, 26, 30}


def is_jalali_leap(jy: int) -> bool:
    return (jy % 33) in _LEAP_POSITIONS


def gregorian_to_jalali(g: date) -> tuple[int, int, int]:
    days = (g - _EPOCH_GREGORIAN).days
    if days < 0:
        # Walk backwards for completeness (birth years are not converted,
        # but keep the helper total over a sane range).
        jy = _EPOCH_JY
        while days < 0:
            jy -= 1
            days += 366 if is_jalali_leap(jy) else 365
    else:
        jy = _EPOCH_JY
        while True:
            year_len = 366 if is_jalali_leap(jy) else 365
            if days < year_len:
                break
            days -= year_len
            jy += 1
    jm = 1
    for month_len in (31, 31, 31, 31, 31, 31, 30, 30, 30, 30, 30):
        if days < month_len:
            break
        days -= month_len
        jm += 1
    return jy, jm, days + 1


def jalali_today(today_gregorian: date | None = None) -> tuple[int, int, int]:
    return gregorian_to_jalali(today_gregorian or date.today())


def jalali_year_now() -> int:
    return jalali_today()[0]


def format_jalali_date(g: date) -> str:
    jy, jm, jd = gregorian_to_jalali(g)
    return f"{to_persian_digits(jy)}/{to_persian_digits(jm):>2}/{to_persian_digits(jd):>2}".replace(" ", "۰")


__all__ = [
    "_ZWNJ",
    "digit_count",
    "format_jalali_date",
    "gregorian_to_jalali",
    "is_jalali_leap",
    "jalali_today",
    "jalali_year_now",
    "normalize_text",
    "parse_int",
    "timedelta",
    "to_persian_digits",
]
