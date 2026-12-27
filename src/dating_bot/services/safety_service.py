"""Deterministic pre-send safety scanner for relayed chat text (Phase 4).

Layered, explainable rules only — no opaque ML score: contact-info and
payment artefacts, links, money/crypto solicitation, official-role
impersonation, romance-scam patterns, explicit sexual content and threats.
Hard artefacts block the send; softer signals warn the sender (and repeat
warnings escalate in ChatService).  Every decision is stored on the
message row (codes + score) for the Phase-5 moderation queue; the raw
matched text is never logged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from dating_bot.shared.persian import normalize_text

_ZWNJ = "\u200c"

_LINK_RE = re.compile(
    r"(https?://|www\.|t\.me/|telegram\.me/|bit\.ly/|tinyurl\.com/|"
    r"\b[^\s]+\.(?:com|net|org|ir|io|xyz|top|info|site|online|cc)\b)",
    re.IGNORECASE,
)
_PHONE_RE = re.compile(r"(?:\+98|0098|0)?[\s\-]?\(?\d(?:[\s\-]?\d){9,14}")
_USERNAME_RE = re.compile(r"@[a-z0-9_]{4,}", re.IGNORECASE)
_DIGIT_SEQ_RE = re.compile(r"(?:\d[\s\-]?){12,}\d")


def _contains(haystack: str, term: str) -> bool:
    if term in haystack:
        return True
    return term.replace(_ZWNJ, "") in haystack.replace(_ZWNJ, "")


def _any(haystack: str, terms: list[str]) -> bool:
    return any(_contains(haystack, term) for term in terms)


def _luhn_ok(digits: str) -> bool:
    total = 0
    alt = False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


MONEY_TERMS = [
    "پول بفرست", "پول واریز", "واریز کن", "کارت به کارت", "شماره کارت", "شماره حساب",
    "پرداخت کن", "پول لازم دارم", "قرض بده", "وام فوری", "سرمایه گذاری", "سرمایه‌گذاری",
    "سود تضمینی", "پولدار شو", "درگاه پرداخت",
    "send money", "wire money", "bank account", "card number", "pay me",
]
CRYPTO_TERMS = [
    "بیت کوین", "بیت‌کوین", "تتر", "ارز دیجیتال", "کیف پول دیجیتال", "ترون", "اتریوم",
    "usdt", "bitcoin", "crypto wallet",
]
OFFICIAL_TERMS = [
    "پلیس فتا", "نیروی انتظامی", "مامور پلیس", "افسر پلیس", "بانک مرکزی",
    "قوه قضاییه", "سازمان اطلاعات", "بازپرس", "مامور", "پلیس هستم", "پلیس‌ام",
]
INTIMACY_TERMS = ["دوستت دارم", "عاشقتم", "عشقم", "عزیزم", "دلم برات تنگ"]
URGENCY_GIFT_TERMS = ["هدیه", "کادو", "پول", "سفر", "همین امروز", "فقط امروز", "فوری"]
CONTACT_TERMS = [
    "واتساپ", "واتس اپ", "اینستاگرام", "اینستا", "تلگرامم", "آیدی‌ام", "آیدی من",
    "شماره‌ام", "شماره من", "یوزرنیمم", "یوزرنیم من",
]
SEXUAL_TERMS = [
    "رابطه جنسی", "سکس", "پورن", "پورنو", "برهنه", "لخت شو", "خودارضایی",
    "onlyfans", "porn", "nude", "nudes",
]
THREAT_TERMS = [
    "می‌کشم", "میکشم", "اخاذی", "پخش می‌کنم", "پخش میکنم", "عکس‌هایت را پخش",
    "عکسهایت را پخش", "لو میدم", "آبرویت را می‌برم", "آبرویت را میبرم",
]

HARD_CODES = {"link", "contact_info", "payment_card", "sexual_content", "threat", "spam_repetition"}


@dataclass(frozen=True)
class SafetyDecision:
    action: str  # allow | warn | block
    risk_score: int
    codes: list[str] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return self.action == "block"


class SafetyScanner:
    def scan(self, raw_text: str) -> SafetyDecision:
        text = normalize_text(raw_text or "")
        lower = text.lower()
        scores: dict[str, int] = {}

        def add(code: str, score: int) -> None:
            scores[code] = max(scores.get(code, 0), score)

        if _LINK_RE.search(text):
            add("link", 60)
        if _USERNAME_RE.search(text) or _PHONE_RE.search(text) or _any(lower, CONTACT_TERMS):
            add("contact_info", 60)
        for match in _DIGIT_SEQ_RE.finditer(text):
            digits = re.sub(r"\D", "", match.group(0))
            if 13 <= len(digits) <= 19 and _luhn_ok(digits):
                add("payment_card", 60)
                break
        if _any(lower, MONEY_TERMS):
            add("money_request", 35)
            if _contains(lower, "درگاه"):
                add("gateway_scam", 25)
        if _any(lower, CRYPTO_TERMS):
            add("crypto_payment", 35)
        if _any(lower, OFFICIAL_TERMS):
            add("official_impersonation", 25)
        if _any(lower, INTIMACY_TERMS) and _any(lower, URGENCY_GIFT_TERMS):
            add("romance_scam", 35)
        if _any(lower, SEXUAL_TERMS):
            add("sexual_content", 60)
        if _any(lower, THREAT_TERMS):
            add("threat", 60)

        if not scores:
            return SafetyDecision(action="allow", risk_score=0, codes=[])
        risk = min(sum(scores.values()), 100)
        codes = sorted(scores)
        action = "block" if HARD_CODES.intersection(codes) else "warn"
        return SafetyDecision(action=action, risk_score=risk, codes=codes)
