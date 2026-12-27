"""Best-effort operational alerting (Phase 7).

Posts a small JSON event to ALERT_WEBHOOK_URL (any HTTPS endpoint:
chat bridge, ntfy, PagerDuty-style receiver, ...). Alerting must never
break request handling: failures are swallowed and logged content-free.
Payloads carry only error type names — never update bodies or secrets.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from dating_bot.infrastructure.config import Settings

log = logging.getLogger(__name__)


async def send_alert(
    settings: Settings, *, title: str, message: str, level: str = "error"
) -> bool:
    url = (settings.alert_webhook_url or "").strip()
    if not url:
        return False
    payload = {
        "service": "dating_bot",
        "level": level,
        "title": title,
        "message": message,
        "timestamp": datetime.now(UTC).isoformat(),
    }
    try:
        import aiohttp

        timeout = aiohttp.ClientTimeout(total=max(0.5, float(settings.alert_timeout_seconds)))
        async with (
            aiohttp.ClientSession(timeout=timeout) as session,
            session.post(url, json=payload) as response,
        ):
            return response.status < 300
    except Exception as exc:  # noqa: BLE001 - alerting is fire-and-forget
        log.warning("alert delivery failed", extra={"fields": {"error_type": type(exc).__name__}})
        return False


def schedule_alert(settings: Settings, *, title: str, message: str, level: str = "error") -> None:
    """Fire-and-forget variant for hot paths (error handlers)."""
    try:
        asyncio.get_running_loop().create_task(
            send_alert(settings, title=title, message=message, level=level)
        )
    except RuntimeError:
        log.warning("alert scheduled without running loop", extra={"fields": {}})
