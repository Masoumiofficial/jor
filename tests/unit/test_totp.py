"""TOTP implementation checks (RFC 4226/6238 vectors)."""

from __future__ import annotations

from dating_bot.services.admin_service import (
    current_totp_counter,
    generate_totp_secret,
    totp_code_for_counter,
    verify_totp_code,
)

# ASCII seed "12345678901234567890" in base32 (RFC 4226 test secret).
SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"


def test_rfc4226_vectors():
    expected = ["755224", "287082", "359152", "969429", "338314", "254676"]
    for counter, code in enumerate(expected):
        assert totp_code_for_counter(SECRET, counter) == code


def test_verify_window():
    now_ts = 30 * 100 + 15  # counter 100
    assert verify_totp_code(SECRET, totp_code_for_counter(SECRET, 100), now_ts=now_ts) == 100
    assert verify_totp_code(SECRET, totp_code_for_counter(SECRET, 99), now_ts=now_ts) == 99
    assert verify_totp_code(SECRET, totp_code_for_counter(SECRET, 101), now_ts=now_ts) == 101
    assert verify_totp_code(SECRET, totp_code_for_counter(SECRET, 102), now_ts=now_ts) is None
    assert verify_totp_code(SECRET, "000000", now_ts=now_ts) is None
    assert verify_totp_code(SECRET, "12345", now_ts=now_ts) is None


def test_verify_accepts_spaces():
    now_ts = 30 * 7
    code = totp_code_for_counter(SECRET, 7)
    assert verify_totp_code(SECRET, f"{code[:3]} {code[3:]}", window=0, now_ts=now_ts) == 7


def test_generated_secret_shape():
    secret = generate_totp_secret()
    assert len(secret) == 32
    assert secret == secret.upper()
    assert generate_totp_secret() != secret
    assert current_totp_counter(89) == 2
