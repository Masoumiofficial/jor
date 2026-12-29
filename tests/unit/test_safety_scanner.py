"""Safety scanner rules (Phase 4)."""

from __future__ import annotations

import pytest

from dating_bot.services.safety_service import SafetyScanner


@pytest.fixture()
def scanner() -> SafetyScanner:
    return SafetyScanner()


@pytest.mark.parametrize(
    "text",
    [
        "سلام خوبی؟ امروز چه خبر؟",
        "از آشنایی با شما خوشحالم",
        "قهوه دوست داری یا چای؟",
    ],
)
def test_clean_messages_allowed(scanner: SafetyScanner, text: str):
    decision = scanner.scan(text)
    assert decision.action == "allow"
    assert decision.risk_score == 0
    assert decision.codes == []


@pytest.mark.parametrize(
    "text,code",
    [
        ("به من در https://example.com پیام بده", "link"),
        ("아이디 من @someuser1", "contact_info"),
        ("شماره‌ام 09123456789 است", "contact_info"),
        ("واتساپم را بفرست", "contact_info"),
        ("کارت من 4111 1111 1111 1111 است", "payment_card"),
        ("بیا رابطه جنسی داشته باشیم", "sexual_content"),
        ("عکس‌هایت را پخش می‌کنم اگر پول ندهی", "threat"),
    ],
)
def test_hard_artefacts_blocked(scanner: SafetyScanner, text: str, code: str):
    decision = scanner.scan(text)
    assert decision.action == "block"
    assert code in decision.codes
    assert decision.risk_score >= 60


@pytest.mark.parametrize(
    "text,code",
    [
        ("لطفاً پول لازم دارم قرض بده", "money_request"),
        ("با تتر پرداخت کن، کیف پول دیجیتال دارم", "crypto_payment"),
        ("من مامور پلیس هستم، اطلاعاتت را بفرست", "official_impersonation"),
        ("عشقم همین امروز برایت هدیه می‌فرستم فقط پول واریز کن", "romance_scam"),
    ],
)
def test_soft_signals_warn(scanner: SafetyScanner, text: str, code: str):
    decision = scanner.scan(text)
    assert decision.action == "warn"
    assert code in decision.codes


def test_persian_digits_card_detected(scanner: SafetyScanner):
    decision = scanner.scan("شماره کارت ۴۱۱۱۱۱۱۱۱۱۱۱۱۱۱۱")
    assert "payment_card" in decision.codes


def test_decision_never_echoes_matched_text(scanner: SafetyScanner):
    decision = scanner.scan("به https://secret-link.example.com برو")
    assert "secret-link" not in repr(decision)
