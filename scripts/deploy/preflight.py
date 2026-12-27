"""Production preflight (Phase 8): validate env, DB, Redis, storage and
(optionally) the live BotFather/webhook state before first deploy.

Usage:
  .venv/bin/python scripts/deploy/preflight.py [--json] [--strict]

Exit code 1 when any check FAILs (or any WARN with --strict).
Output never contains secrets: connection targets are shown by scheme
and database name only, tokens are never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

_SRC = Path(__file__).resolve().parents[2] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

REQUIRED_WEBHOOK_UPDATES = {"message", "callback_query", "pre_checkout_query"}


@dataclass(frozen=True)
class Check:
    name: str
    status: str  # pass | warn | fail
    detail: str


def _db_label(url: str) -> str:
    parsed = urlparse(url.replace("+asyncpg", ""))
    return f"{parsed.scheme} db={parsed.path.lstrip('/') or '?'} host={parsed.hostname or '?'}"


def validate_env(settings) -> list[Check]:
    """Pure environment checks (unit-testable without any I/O)."""
    checks: list[Check] = []
    production = settings.app_env == "production"
    level_fail = "fail" if production else "warn"

    # Encryption keys.
    try:
        _ = settings.kek_bytes  # validates decode + length
        checks.append(Check("kek", "pass", "KEK present and valid (32 bytes)"))
    except Exception:  # noqa: BLE001 - report type only, never the value
        checks.append(Check("kek", level_fail, "FIELD_ENCRYPTION_KEK missing or not base64(32 bytes)"))
    if len(settings.blind_index_pepper or "") >= 16:
        checks.append(Check("pepper", "pass", "blind-index pepper length ok"))
    else:
        checks.append(Check("pepper", level_fail, "BLIND_INDEX_PEPPER missing or shorter than 16 chars"))

    # Telegram / webhook.
    if settings.bot_token:
        checks.append(Check("bot_token", "pass", "BOT_TOKEN set"))
    else:
        checks.append(Check("bot_token", "fail", "BOT_TOKEN is empty"))
    if settings.bot_mode == "webhook":
        url = settings.webhook_url or ""
        if url.startswith("https://"):
            checks.append(Check("webhook_url", "pass", "WEBHOOK_URL is https"))
        else:
            checks.append(Check("webhook_url", level_fail, "WEBHOOK_URL must be a public https URL in webhook mode"))
        if len(settings.webhook_secret or "") >= 16:
            checks.append(Check("webhook_secret", "pass", "WEBHOOK_SECRET length ok"))
        else:
            checks.append(Check("webhook_secret", level_fail, "WEBHOOK_SECRET missing or shorter than 16 chars"))
    else:
        checks.append(Check("webhook_url", "warn", "polling mode (development only; production must use webhook)"))

    # Database / Redis posture.
    if settings.database_url.startswith("postgresql"):
        checks.append(Check("database_url", "pass", _db_label(settings.database_url)))
    else:
        checks.append(Check("database_url", level_fail, "production requires PostgreSQL (current: sqlite)"))
    if settings.use_redis_fsm:
        checks.append(Check("redis_fsm", "pass", "Redis FSM enabled"))
    elif production:
        checks.append(Check("redis_fsm", "warn", "USE_REDIS_FSM=false: bot instances cannot scale horizontally"))

    # Admin bootstrap.
    owners = settings.owner_admin_ids
    if owners:
        checks.append(Check("admin_owners", "pass", f"{len(owners)} owner id(s) configured"))
        if len(owners) < 2:
            checks.append(Check("admin_owners_redundancy", "warn", "only one owner configured (single point of failure)"))
    else:
        checks.append(Check("admin_owners", level_fail, "ADMIN_OWNER_TELEGRAM_IDS is empty"))

    if not production:
        checks.append(Check("app_env", "warn", f"APP_ENV={settings.app_env} (production checks downgraded to warnings)"))
    return checks


async def _check_database(settings) -> Check:
    from sqlalchemy import text

    from dating_bot.infrastructure.database import dispose_engine, make_session_factory

    factory = make_session_factory(settings.database_url)
    try:
        async with factory() as session:
            await session.execute(text("SELECT 1"))
        return Check("database_connectivity", "pass", _db_label(settings.database_url))
    except Exception as exc:  # noqa: BLE001
        return Check("database_connectivity", "fail", f"SELECT 1 failed ({type(exc).__name__})")
    finally:
        await dispose_engine(factory)


async def _check_redis(settings) -> Check:
    if not settings.redis_url:
        return Check("redis_connectivity", "warn", "REDIS_URL empty; skipped")
    try:
        import redis.asyncio as aioredis

        client = aioredis.from_url(settings.redis_url)
        try:
            ok = await client.ping()
        finally:
            await client.aclose()
        return Check("redis_connectivity", "pass" if ok else "fail", "PING ok" if ok else "PING returned false")
    except Exception as exc:  # noqa: BLE001
        return Check("redis_connectivity", "fail", f"PING failed ({type(exc).__name__})")


def _check_storage(settings) -> Check:
    if settings.storage_provider == "local":
        root = Path(settings.local_storage_path)
        try:
            root.mkdir(parents=True, exist_ok=True)
            probe = root / ".preflight-probe"
            probe.write_text("ok")
            probe.unlink()
            return Check("storage", "pass", f"local storage writable: {root}")
        except OSError as exc:
            return Check("storage", "fail", f"local storage not writable ({type(exc).__name__})")
    try:
        import boto3

        client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url or None,
            aws_access_key_id=settings.s3_access_key_id or None,
            aws_secret_access_key=settings.s3_secret_access_key or None,
            region_name=settings.s3_region,
        )
        client.head_bucket(Bucket=settings.s3_bucket_photos)
        return Check("storage", "pass", f"s3 bucket reachable: {settings.s3_bucket_photos}")
    except Exception as exc:  # noqa: BLE001
        return Check("storage", "fail", f"s3 head_bucket failed ({type(exc).__name__})")


async def _check_telegram(settings) -> list[Check]:
    if not settings.bot_token:
        return [Check("telegram_api", "warn", "BOT_TOKEN empty; live checks skipped")]
    from aiogram import Bot

    checks: list[Check] = []
    bot = Bot(token=settings.bot_token)
    try:
        me = await bot.me()
        checks.append(Check("telegram_api", "pass", f"getMe ok: @{me.username}"))
    except Exception as exc:  # noqa: BLE001
        checks.append(Check("telegram_api", "fail", f"getMe failed ({type(exc).__name__})"))
        return checks
    if settings.bot_mode == "webhook":
        try:
            info = await bot.get_webhook_info()
            expected = (settings.webhook_url or "").rstrip("/")
            if not expected.endswith(settings.webhook_path):
                expected = f"{expected}{settings.webhook_path}"
            if (info.url or "") == expected:
                checks.append(Check("webhook_registration", "pass", "webhook URL matches WEBHOOK_URL"))
            else:
                checks.append(
                    Check(
                        "webhook_registration",
                        "warn",
                        f"webhook URL differs (registered host hidden; pending={info.pending_update_count})",
                    )
                )
            allowed = set(info.allowed_updates or [])
            if allowed and not REQUIRED_WEBHOOK_UPDATES.issubset(allowed):
                checks.append(
                    Check(
                        "webhook_allowed_updates",
                        "fail",
                        f"missing update types: {sorted(REQUIRED_WEBHOOK_UPDATES - allowed)}",
                    )
                )
            else:
                checks.append(Check("webhook_allowed_updates", "pass", "message/callback/pre_checkout covered"))
        except Exception as exc:  # noqa: BLE001
            checks.append(Check("webhook_registration", "warn", f"getWebhookInfo failed ({type(exc).__name__})"))
    return checks


async def run_checks(settings) -> list[Check]:
    checks = validate_env(settings)
    checks.append(await _check_database(settings))
    checks.append(await _check_redis(settings))
    checks.append(_check_storage(settings))
    checks.extend(await _check_telegram(settings))
    return checks


def render_text(checks: list[Check]) -> str:
    lines = [f"[{check.status.upper():4}] {check.name}: {check.detail}" for check in checks]
    failed = sum(1 for c in checks if c.status == "fail")
    warned = sum(1 for c in checks if c.status == "warn")
    lines.append(f"preflight: {failed} fail, {warned} warn, {len(checks) - failed - warned} pass")
    return "\n".join(lines)


async def _main_async(strict: bool, as_json: bool) -> int:
    from dating_bot.infrastructure.config import get_settings

    settings = get_settings()
    checks = await run_checks(settings)
    if as_json:
        import json

        print(json.dumps([{"name": c.name, "status": c.status, "detail": c.detail} for c in checks], indent=2))
    else:
        print(render_text(checks))
    failed = any(c.status == "fail" for c in checks)
    warned = any(c.status == "warn" for c in checks)
    return 1 if failed or (strict and warned) else 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strict", action="store_true", help="treat warnings as failures")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_main_async(args.strict, args.json)))


if __name__ == "__main__":
    main()
