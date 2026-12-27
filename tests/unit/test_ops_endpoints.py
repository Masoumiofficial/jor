"""Phase 7 ops surface: health/readiness/metrics endpoints, alerts,
worker heartbeat (no external services required)."""

from __future__ import annotations

from aiogram import Bot, Dispatcher
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from dating_bot.infrastructure.alerts import send_alert
from dating_bot.infrastructure.metrics import Metrics
from dating_bot.interfaces.telegram.app import build_web_app

FAKE_TOKEN = "123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"


def test_metrics_render_prometheus_text():
    metrics = Metrics()
    metrics.inc_update()
    metrics.inc_update()
    metrics.inc_error()
    rendered = metrics.render()
    assert "dating_bot_updates_total 2" in rendered
    assert "dating_bot_errors_total 1" in rendered
    assert "dating_bot_uptime_seconds" in rendered


async def test_alert_without_url_is_noop(session, settings):
    settings.alert_webhook_url = ""
    assert await send_alert(settings, title="t", message="m") is False


async def test_alert_posts_json_payload(settings):
    captured: dict = {}

    async def hook(request: web.Request) -> web.Response:
        captured.update(await request.json())
        return web.json_response({"ok": True})

    app = web.Application()
    app.router.add_post("/hook", hook)
    async with TestClient(TestServer(app)) as client:
        port = client.port
        settings.alert_webhook_url = f"http://127.0.0.1:{port}/hook"
        assert await send_alert(settings, title="Boom", message="error_type=RuntimeError") is True
    assert captured["title"] == "Boom"
    assert captured["message"] == "error_type=RuntimeError"
    assert captured["service"] == "dating_bot"
    assert "timestamp" in captured


async def test_health_ready_metrics_endpoints(session_factory, settings):
    dp = Dispatcher()
    bot = Bot(token=FAKE_TOKEN)
    try:
        app = build_web_app(settings, session_factory, dp, bot)
        async with TestClient(TestServer(app)) as client:
            health = await client.get("/healthz")
            assert health.status == 200
            assert (await health.json())["status"] == "ok"
            ready = await client.get("/readyz")
            assert ready.status == 200
            assert (await ready.json())["status"] == "ready"
            metrics_resp = await client.get("/metrics")
            assert metrics_resp.status == 200
            body = await metrics_resp.text()
            assert "dating_bot_updates_total" in body
            assert "dating_bot_uptime_seconds" in body
    finally:
        await bot.session.close()


class _FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, tuple[object, int | None]] = {}

    async def set(self, key, value, ex=None):
        self.values[key] = (value, ex)
        return True


async def test_worker_heartbeat_writes_redis_key():
    from dating_bot.interfaces.worker.app import _heartbeat

    fake = _FakeRedis()
    await _heartbeat({"redis": fake})
    value, ex = fake.values["dating_bot:worker:heartbeat"]
    assert ex == 900 and "T" in str(value)
    # Missing redis in ctx must be a silent no-op.
    await _heartbeat({})
