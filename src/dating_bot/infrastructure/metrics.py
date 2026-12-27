"""Process-local Prometheus-style metrics (Phase 7).

Deliberately dependency-free: counters render in the Prometheus text
exposition format on the bot's /metrics endpoint (blocked publicly by
the reverse proxy in production — see deploy/Caddyfile).
"""

from __future__ import annotations

import time


class Metrics:
    def __init__(self) -> None:
        self.updates_total = 0
        self.errors_total = 0
        self.started_at = time.time()

    def inc_update(self) -> None:
        self.updates_total += 1

    def inc_error(self) -> None:
        self.errors_total += 1

    def render(self) -> str:
        lines = [
            "# HELP dating_bot_updates_total Updates handled by this bot process.",
            "# TYPE dating_bot_updates_total counter",
            f"dating_bot_updates_total {self.updates_total}",
            "# HELP dating_bot_errors_total Unhandled errors in update handlers.",
            "# TYPE dating_bot_errors_total counter",
            f"dating_bot_errors_total {self.errors_total}",
            "# HELP dating_bot_uptime_seconds Seconds since process start.",
            "# TYPE dating_bot_uptime_seconds gauge",
            f"dating_bot_uptime_seconds {int(time.time() - self.started_at)}",
        ]
        return "\n".join(lines) + "\n"


METRICS = Metrics()
