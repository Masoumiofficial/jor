from datetime import date

from dating_bot.shared.persian import (
    format_jalali_date,
    gregorian_to_jalali,
    normalize_text,
    parse_int,
    to_persian_digits,
)


def test_normalize_arabic_letters_and_digits():
    assert normalize_text("علي كتاب ١٢٣") == "علی کتاب 123"
    assert normalize_text("عدد ۴۵۶") == "عدد 456"
    assert normalize_text("كـتاب") == "کتاب"  # tatweel removed, ك -> ک


def test_parse_int_accepts_persian_and_arabic_digits():
    assert parse_int("۱۳۷۵") == 1375
    assert parse_int("١٣٧٥") == 1375
    assert parse_int("1375") == 1375
    assert parse_int("abc") is None
    assert parse_int("13.5") is None


def test_to_persian_digits():
    assert to_persian_digits(1405) == "۱۴۰۵"
    assert to_persian_digits("a12") == "a۱۲"


def test_jalali_anchors():
    assert gregorian_to_jalali(date(2021, 3, 21)) == (1400, 1, 1)
    assert gregorian_to_jalali(date(2024, 3, 20)) == (1403, 1, 1)  # 1403 leap
    assert gregorian_to_jalali(date(2025, 3, 21)) == (1404, 1, 1)
    assert gregorian_to_jalali(date(2026, 3, 21)) == (1405, 1, 1)
    assert gregorian_to_jalali(date(2026, 12, 24)) == (1405, 10, 3)


def test_format_jalali_date_uses_persian_digits():
    assert format_jalali_date(date(2026, 12, 24)) == "۱۴۰۵/۱۰/۰۳"
