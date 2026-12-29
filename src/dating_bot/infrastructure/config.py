"""Application settings.

Secrets must come from the environment (or, in production, from the
provider's KMS / Secrets Manager injected as env vars).  The deterministic
development key below is accepted only when APP_ENV=development; production
refuses to start without a real key.
"""

from __future__ import annotations

import hashlib
import os
from functools import lru_cache
from typing import Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def normalize_database_url(url: str) -> str:
    """Rewrite bare ``postgres://``/``postgresql://`` URLs to the async driver.

    PaaS providers (Railway, Render, Heroku-style) hand out ``DATABASE_URL``
    with the ``postgresql://`` scheme, but this app always talks to the
    database through SQLAlchemy's asyncpg dialect.
    """
    cleaned = url.strip()
    for prefix in ("postgresql://", "postgres://", "postgresql+psycopg2://"):
        if cleaned.startswith(prefix):
            return "postgresql+asyncpg://" + cleaned[len(prefix) :]
    return cleaned


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    app_env: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"

    # Telegram
    bot_token: str = ""
    bot_mode: Literal["webhook", "polling"] = "polling"
    webhook_url: str | None = None
    webhook_secret: str = ""
    webhook_host: str = "0.0.0.0"
    webhook_port: int = 8080
    webhook_path: str = "/webhook"
    use_redis_fsm: bool = False

    # Infrastructure
    database_url: str = "postgresql+asyncpg://dating_bot:dating_bot@postgres:5432/dating_bot"
    redis_url: str = "redis://redis:6379/0"

    # Crypto (base64 32-byte KEK; pepper is any long random string)
    field_encryption_kek: str = ""
    blind_index_pepper: str = ""

    # Storage
    storage_provider: Literal["local", "s3"] = "local"
    local_storage_path: str = "./data/storage"
    s3_endpoint_url: str | None = None
    s3_bucket_photos: str = "dating-bot-photos"
    s3_bucket_evidence: str = "dating-bot-evidence"
    s3_bucket_media: str = "dating-bot-media"
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_region: str = "eu-central-1"

    # Retention (owner decision, PHASE1 §10.1: until conversation end + 30 days)
    message_body_ttl_seconds: int = 2_592_000
    conversation_idle_close_seconds: int = 2_592_000
    message_metadata_ttl_seconds: int = 2_592_000
    verification_photo_ttl_seconds: int = 86_400
    report_evidence_ttl_seconds: int = 7_776_000

    # Behaviour limits (Phase 2 onboarding)
    max_interests: int = 12
    bio_max_length: int = 300

    # Matching weights (Phase 3; components are scaled to these maxima)
    match_weight_interests: int = 35
    match_weight_goal: int = 25
    match_weight_age: int = 15
    match_weight_city: int = 15
    match_weight_activity: int = 5
    match_weight_profile_quality: int = 5

    # Discovery (Phase 3)
    discovery_impression_ttl_days: int = 30
    discovery_shortlist_limit: int = 500
    intro_message_max_length: int = 240

    # Anonymous chat + games (Phase 4)
    chat_rate_limit_per_minute: int = 20
    like_rate_limit_per_minute: int = 30
    game_round_choice_seconds: int = 60
    game_round_response_seconds: int = 120

    # Admin panel (Phase 5). Telegram ids are comma-separated; the DB role
    # row (admin_users) is what handlers actually check after bootstrap.
    admin_owner_telegram_ids: str = ""
    admin_moderator_telegram_ids: str = ""
    admin_support_telegram_ids: str = ""
    admin_totp_window_steps: int = 1
    admin_session_ttl_seconds: int = 1800
    admin_audit_anomaly_threshold_per_hour: int = 100
    admin_message_search_limit: int = 50
    broadcast_rate_per_second: int = 20
    auto_suspend_blocked_messages_per_day: int = 10

    # Payments & referrals (Phase 6). Prices are Telegram Stars (XTR);
    # defaults are placeholders the owner can tune via env before launch.
    bot_username: str = ""
    stars_premium_price: int = 100
    stars_boost_price: int = 50
    stars_likes_pack_price: int = 30
    premium_duration_days: int = 30
    boost_duration_days: int = 7
    likes_pack_credits: int = 50
    free_daily_like_limit: int = 50
    premium_daily_like_limit: int = 200
    boost_weight_multiplier: float = 3.0
    undo_like_window_hours: int = 24
    invoice_ttl_hours: int = 24
    referral_welcome_credits: int = 10
    referral_reward_premium_days: int = 3
    referral_reward_delay_hours: int = 24
    referral_monthly_reward_cap: int = 10
    referral_attach_window_hours: int = 72

    # Operations (Phase 7): DB pooling, alerting, health endpoints.
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_timeout_seconds: int = 30
    alert_webhook_url: str = ""
    alert_timeout_seconds: float = 5.0

    # Web admin panel (Phase 11). Separate process/port, published by Caddy
    # at /admin*. Login is the Telegram Login Widget (BotFather /setdomain);
    # the session signing key is derived from FIELD_ENCRYPTION_KEK, so the
    # panel needs no extra secret beyond BOT_TOKEN + BOT_USERNAME.
    admin_panel_host: str = "0.0.0.0"
    admin_panel_port: int = 8090
    admin_panel_session_ttl_seconds: int = 28_800
    admin_panel_auth_max_age_seconds: int = 86_400

    @field_validator("bot_token", "webhook_secret", mode="before")
    @classmethod
    def _strip(cls, v: object) -> object:
        return v.strip() if isinstance(v, str) else v

    @field_validator("database_url", mode="before")
    @classmethod
    def _normalize_database_url(cls, v: object) -> object:
        return normalize_database_url(v) if isinstance(v, str) else v

    @model_validator(mode="after")
    def _check_secrets(self) -> Settings:
        # PaaS providers inject the listening port as $PORT (Railway, Render,
        # Fly...). Honour it only when the service-specific port variable was
        # not set explicitly, so local/compose defaults (8080/8090) are kept.
        paas_port = os.getenv("PORT", "").strip()
        if paas_port.isdigit():
            if "webhook_port" not in self.model_fields_set:
                self.webhook_port = int(paas_port)
            if "admin_panel_port" not in self.model_fields_set:
                self.admin_panel_port = int(paas_port)
        if self.app_env == "production":
            if not self.field_encryption_kek:
                raise ValueError("FIELD_ENCRYPTION_KEK is required in production")
            if not self.blind_index_pepper:
                raise ValueError("BLIND_INDEX_PEPPER is required in production")
            if self.bot_mode == "webhook" and not self.webhook_secret:
                raise ValueError("WEBHOOK_SECRET is required in production webhook mode")
            if not self.admin_owner_telegram_ids.strip():
                raise ValueError("ADMIN_OWNER_TELEGRAM_IDS is required in production")
        return self

    @staticmethod
    def _parse_id_list(raw: str) -> set[int]:
        result: set[int] = set()
        for part in (raw or "").replace(";", ",").split(","):
            part = part.strip()
            if part.isdigit():
                result.add(int(part))
        return result

    @property
    def owner_admin_ids(self) -> set[int]:
        return self._parse_id_list(self.admin_owner_telegram_ids)

    @property
    def moderator_admin_ids(self) -> set[int]:
        return self._parse_id_list(self.admin_moderator_telegram_ids)

    @property
    def support_admin_ids(self) -> set[int]:
        return self._parse_id_list(self.admin_support_telegram_ids)

    @property
    def kek_bytes(self) -> bytes:
        if not self.field_encryption_kek:
            # Development/test only (guarded above for production).
            return hashlib.sha256(b"dev-only-kek-change-me").digest()
        import base64

        raw = base64.b64decode(self.field_encryption_kek, validate=True)
        if len(raw) != 32:
            raise ValueError("FIELD_ENCRYPTION_KEK must decode to 32 bytes")
        return raw

    @property
    def pepper_bytes(self) -> bytes:
        if self.blind_index_pepper:
            return self.blind_index_pepper.encode()
        return b"dev-only-pepper-change-me"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
