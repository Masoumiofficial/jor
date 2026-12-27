"""Operational health check (Phase 7): database, Redis + worker heartbeat,
and optionally the bot HTTP /healthz endpoint.

Exit code 0 = healthy, 1 = unhealthy. Human/JSON output on stdout;
never prints secrets or connection strings beyond component names.
Run hourly from cron, or use it as the container healthcheck probe.
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

_SRC = Path(__file__).resolve().parents[2] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

HEARTBEAT_KEY = "dating_bot:worker:heartbeat"
HEARTBEAT_MAX_AGE_SECONDS = 900


async def _check_database(settings) -> bool:
    from sqlalchemy import text

    from dating_bot.infrastructure.database import dispose_engine, make_session_factory

    factory = make_session_factory(settings.database_url)
    try:
        async with factory() as session:
            await session.execute(text("SELECT 1"))
        return True
    finally:
        await dispose_engine(factory)


async def _check_redis(settings) -> tuple[bool, float | None]:
    import redis.asyncio as aioredis

    client = aioredis.from_url(settings.redis_url)
    try:
        if not await client.ping():
            return False, None
        raw = await client.get(HEARTBEAT_KEY)
        if raw is None:
            return True, None
        if isinstance(raw, bytes):
            raw = raw.decode()
        stamp = datetime.fromisoformat(str(raw))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        age = (datetime.now(UTC) - stamp).total_seconds()
        return True, age
    finally:
        await client.aclose()


def _check_bot_http(url: str) -> bool:
    try:
        with urlopen(url, timeout=5) as response:
            return response.status == 200
    except (URLError, OSError, ValueError):
        return False


async def main() -> int:
    from dating_bot.infrastructure.config import get_settings

    settings = get_settings()
    status: dict[str, object] = {"database": False, "redis": False, "worker_heartbeat_age_seconds": None}
    healthy = True
    try:
        status["database"] = await _check_database(settings)
    except Exception:  # noqa: BLE001 - report, don't raise
        status["database"] = False
    healthy = healthy and bool(status["database"])
    try:
        redis_ok, age = await _check_redis(settings)
        status["redis"] = redis_ok
        status["worker_heartbeat_age_seconds"] = age
    except Exception:  # noqa: BLE001
        status["redis"] = False
    healthy = healthy and bool(status["redis"])
    if "--strict-heartbeat" in sys.argv:
        age = status["worker_heartbeat_age_seconds"]
        healthy = healthy and age is not None and age <= HEARTBEAT_MAX_AGE_SECONDS

    bot_url = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--bot-url=")), "")
    if bot_url:
        status["bot_http"] = _check_bot_http(bot_url)
        healthy = healthy and bool(status["bot_http"])

    status["healthy"] = healthy
    print(json.dumps(status))
    return 0 if healthy else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
