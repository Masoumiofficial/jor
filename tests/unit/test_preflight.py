"""Production preflight env validation (Phase 8) — pure checks only."""

from __future__ import annotations

import base64
import importlib.util
from pathlib import Path

from dating_bot.infrastructure.config import Settings


def _load_module():
    path = Path(__file__).resolve().parents[2] / "scripts" / "deploy" / "preflight.py"
    spec = importlib.util.spec_from_file_location("preflight_script", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = module  # dataclasses need the registered module
    spec.loader.exec_module(module)
    return module


def _by_name(checks, name):
    return [c for c in checks if c.name == name]


def _good_production() -> Settings:
    return Settings(
        app_env="production",
        bot_token="123456:fake-token-for-tests",
        bot_mode="webhook",
        webhook_url="https://bot.example.com/webhook",
        webhook_secret="s" * 32,
        database_url="postgresql+asyncpg://user:pass@db:5432/dating_bot",
        field_encryption_kek=base64.b64encode(b"k" * 32).decode(),
        blind_index_pepper="p" * 32,
        admin_owner_telegram_ids="111,222",
        use_redis_fsm=True,
        storage_provider="local",
        local_storage_path="/tmp/preflight-test-storage",
    )


def test_good_production_env_passes():
    preflight = _load_module()
    checks = preflight.validate_env(_good_production())
    assert all(c.status == "pass" for c in checks), [(c.name, c.status, c.detail) for c in checks]


def test_sqlite_and_single_owner_are_warnings():
    preflight = _load_module()
    settings = _good_production()
    settings.database_url = "sqlite+aiosqlite:///./dev.db"
    settings.admin_owner_telegram_ids = "111"
    checks = preflight.validate_env(settings)
    assert _by_name(checks, "database_url")[0].status == "fail"  # production: fail
    redundancy = _by_name(checks, "admin_owners_redundancy")
    assert redundancy and redundancy[0].status == "warn"


def test_bad_kek_fails_and_empty_token_fails():
    preflight = _load_module()
    settings = _good_production()
    settings.field_encryption_kek = "not!!base64!!"
    settings.bot_token = ""
    checks = preflight.validate_env(settings)
    assert _by_name(checks, "kek")[0].status == "fail"
    assert _by_name(checks, "bot_token")[0].status == "fail"
    # Secrets must never leak into check details.
    assert "not!!base64!!" not in " ".join(c.detail for c in checks)


def test_short_pepper_and_http_webhook_flagged():
    preflight = _load_module()
    settings = _good_production()
    settings.blind_index_pepper = "short"
    settings.webhook_url = "http://bot.example.com/webhook"
    checks = preflight.validate_env(settings)
    assert _by_name(checks, "pepper")[0].status == "fail"
    assert _by_name(checks, "webhook_url")[0].status == "fail"
