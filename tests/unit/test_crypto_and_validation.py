import pytest
from cryptography.exceptions import InvalidTag

from dating_bot.domain.errors import UnderageError, ValidationError
from dating_bot.domain.validation import (
    validate_age_preference,
    validate_bio,
    validate_birth_year,
    validate_nickname,
)
from dating_bot.infrastructure.crypto import BlindIndex, FieldCipher, KeyWrapper


def test_field_cipher_roundtrip_and_random_nonce():
    cipher = FieldCipher.generate()
    a = cipher.encrypt("123456789")
    b = cipher.encrypt("123456789")
    assert a != b  # random nonce per value
    assert "123456789" not in a
    assert cipher.decrypt(a) == "123456789"


def test_field_cipher_wrong_key_fails():
    token = FieldCipher.generate().encrypt("secret")
    with pytest.raises(InvalidTag):
        FieldCipher.generate().decrypt(token)


def test_key_wrapper_roundtrip():
    wrapper = KeyWrapper(b"k" * 32)
    cipher = FieldCipher.generate()
    wrapped = wrapper.wrap(cipher.key_bytes)
    assert FieldCipher(wrapper.unwrap(wrapped)).decrypt(cipher.encrypt("x")) == "x"


def test_blind_index_stable_and_pepper_separated():
    a = BlindIndex(b"pepper-a")
    b = BlindIndex(b"pepper-b")
    assert a.index("42") == a.index("42")
    assert a.index("42") != b.index("42")
    assert len(a.index("42")) == 64


def test_nickname_normalizes_arabic_and_rejects_contact():
    assert validate_nickname("علي‌رضا") == "علی‌رضا"
    for bad in ("a", "x" * 31, "call @someone", "t.me/foo", "091234567890"):
        with pytest.raises(ValidationError):
            validate_nickname(bad)


def test_birth_year_gate():
    assert validate_birth_year("۱۳۷۵", current_jalali_year=1405) == 1375
    assert validate_birth_year(1387, current_jalali_year=1405) == 1387  # exactly 18 by year
    with pytest.raises(UnderageError):
        validate_birth_year(1388, current_jalali_year=1405)
    with pytest.raises(ValidationError):
        validate_birth_year("not-a-year", current_jalali_year=1405)
    with pytest.raises(ValidationError):
        validate_birth_year(1406, current_jalali_year=1405)


def test_bio_rejects_links_and_cards():
    assert validate_bio("  سلام   دنیا  ") == "سلام دنیا"
    assert validate_bio("") is None
    with pytest.raises(ValidationError):
        validate_bio("see https://example.com")
    with pytest.raises(ValidationError):
        validate_bio("6037 9911 1234 5678")
    with pytest.raises(ValidationError):
        validate_bio("x" * 301)


def test_age_preference_validation():
    assert validate_age_preference(18, 30) == (18, 30)
    with pytest.raises(ValidationError):
        validate_age_preference(17, 30)
    with pytest.raises(ValidationError):
        validate_age_preference(40, 30)
