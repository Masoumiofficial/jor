"""Web admin panel authentication (Phase 11).

Login uses the Telegram Login Widget: Telegram signs the login payload
with a key derived from the bot token, and we verify that HMAC locally
(no network call). The verified Telegram id is then resolved through
AdminService.ensure_admin — the same env allowlists + DB role rows the
Telegram /admin commands use — so there is exactly one source of truth
for who is an admin and with which role.

Sessions are stateless signed cookies: ``base64url(JSON).hex-hmac``,
keyed by a key derived from FIELD_ENCRYPTION_KEK (no extra secret to
manage). Role and active state are re-read from the DB on every request
(AdminService.get_context), so disabling an admin in the panel takes
effect immediately even with a still-valid cookie.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING

from dating_bot.infrastructure.config import Settings

if TYPE_CHECKING:  # pragma: no cover - typing only
    from dating_bot.services.admin_service import AdminContext

SESSION_COOKIE = "jorsho_admin_session"
CSRF_COOKIE = "jorsho_admin_csrf"

_SESSION_KEY_INFO = b"jorsho-admin-panel-session-v1"


def verify_telegram_login(
    fields: Mapping[str, str],
    bot_token: str,
    *,
    max_age_seconds: int = 86_400,
    now_ts: float | None = None,
) -> int | None:
    """Verify a Telegram Login Widget payload; return the Telegram id.

    Follows Telegram's documented algorithm: build the data-check-string
    from every field except ``hash`` (sorted ``key=value`` lines), then
    HMAC-SHA256 with ``SHA256(bot_token)`` as the key. ``auth_date`` must
    be fresh (and not from the future beyond a small skew).
    """
    if not bot_token or "hash" not in fields or "id" not in fields:
        return None
    provided_hash = fields["hash"]
    check_pairs = [f"{k}={v}" for k, v in sorted(fields.items()) if k != "hash"]
    data_check_string = "\n".join(check_pairs)
    secret = hashlib.sha256(bot_token.encode()).digest()
    expected = hmac.new(secret, data_check_string.encode(), hashlib.sha256).hexdigest()
    if not secrets.compare_digest(expected, provided_hash):
        return None
    try:
        telegram_id = int(fields["id"])
        auth_date = int(fields.get("auth_date", "0"))
    except (TypeError, ValueError):
        return None
    now = int(time.time() if now_ts is None else now_ts)
    if auth_date > now + 300 or now - auth_date > max_age_seconds:
        return None
    return telegram_id


def _signing_key(settings: Settings) -> bytes:
    return hmac.new(settings.kek_bytes, _SESSION_KEY_INFO, hashlib.sha256).digest()


def create_session_token(settings: Settings, ctx: AdminContext) -> str:
    payload = {
        "admin_id": ctx.admin_id,
        "user_id": ctx.user_id,
        "telegram_id": ctx.telegram_id,
        "role": ctx.role,
        "exp": int(time.time()) + settings.admin_panel_session_ttl_seconds,
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    body = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    sig = hmac.new(_signing_key(settings), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def parse_session_token(settings: Settings, token: str) -> dict | None:
    """Return the session payload if the signature and expiry are valid."""
    if not token or "." not in token:
        return None
    body, _, sig = token.partition(".")
    expected = hmac.new(_signing_key(settings), body.encode(), hashlib.sha256).hexdigest()
    if not secrets.compare_digest(expected, sig):
        return None
    try:
        padded = body + "=" * (-len(body) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode()))
    except Exception:  # noqa: BLE001 - malformed cookie is just "no session"
        return None
    if not isinstance(payload, dict) or int(payload.get("exp", 0)) < int(time.time()):
        return None
    return payload


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)
