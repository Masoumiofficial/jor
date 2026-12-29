"""Web admin panel (Phase 11): Telegram login, RBAC, CSRF, TOTP step-up."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import time

import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer

from dating_bot.infrastructure.config import Settings
from dating_bot.infrastructure.database import (
    create_all_tables,
    dispose_engine,
    make_session_factory,
)
from dating_bot.interfaces.admin_panel.app import build_admin_panel_app
from dating_bot.repositories.models import AppUser, Report
from dating_bot.repositories.reference import ReferenceRepository
from dating_bot.services.admin_service import (
    AdminService,
    current_totp_counter,
    totp_code_for_counter,
)
from dating_bot.services.matching_service import ReportService
from tests.integration.test_discovery_service import make_user

OWNER_ID = 910001
MODERATOR_ID = 910002
SUPPORT_ID = 910003
BOT_TOKEN = "test-token"


@pytest_asyncio.fixture()
async def panel(tmp_path):
    settings = Settings(
        app_env="test",
        bot_token=BOT_TOKEN,
        bot_username="jorsho_test_bot",
        database_url=f"sqlite+aiosqlite:///{tmp_path}/panel.db",
        field_encryption_kek=base64.b64encode(b"k" * 32).decode(),
        blind_index_pepper="test-pepper-please-rotate",
        admin_owner_telegram_ids=str(OWNER_ID),
        admin_moderator_telegram_ids=str(MODERATOR_ID),
        admin_support_telegram_ids=str(SUPPORT_ID),
        storage_provider="local",
        local_storage_path=str(tmp_path / "storage"),
    )
    factory = make_session_factory(settings.database_url)
    await create_all_tables(factory)
    async with factory() as session:
        repo = ReferenceRepository(session)
        await repo.seed()
        await repo.seed_adjacencies()
        await session.commit()
    app = build_admin_panel_app(settings, factory, bot=None)
    client = TestClient(TestServer(app))
    await client.start_server()
    yield settings, factory, client
    await client.close()
    await dispose_engine(factory)


def _signed_params(telegram_id: int, *, bad_hash: bool = False) -> dict[str, str]:
    fields = {
        "id": str(telegram_id),
        "first_name": "Admin",
        "username": "panel_admin",
        "auth_date": str(int(time.time())),
    }
    dcs = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hashlib.sha256(BOT_TOKEN.encode()).digest()
    digest = hmac.new(secret, dcs.encode(), hashlib.sha256).hexdigest()
    fields["hash"] = ("0" * 64) if bad_hash else digest
    return fields


async def _login(client: TestClient, telegram_id: int) -> None:
    resp = await client.get(
        "/admin/auth/telegram", params=_signed_params(telegram_id), allow_redirects=False
    )
    assert resp.status == 302, await resp.text()
    assert resp.headers["Location"] == "/admin"


def _csrf_from(text: str) -> str:
    match = re.search(r'name="csrf" value="([^"]+)"', text)
    assert match is not None
    return match.group(1)


async def _make_report(factory, settings) -> tuple[str, str]:
    async with factory() as session:
        reporter = await make_user(session, settings, 920001, nickname="گزارشگر")
        target = await make_user(session, settings, 920002, nickname="گزارش‌شونده")
        await session.commit()
        report = await ReportService(session, settings).create_report(reporter, target, "spam")

        def _as_id(value: object) -> str:
            return str(getattr(value, "id", value))

        return _as_id(report), _as_id(target)


async def test_login_page_widget_and_unauth_redirect(panel):
    _settings, _factory, client = panel
    resp = await client.get("/admin", allow_redirects=False)
    assert resp.status == 302
    assert resp.headers["Location"] == "/admin/login"

    resp = await client.get("/admin/login")
    assert resp.status == 200
    text = await resp.text()
    assert "telegram-widget.js" in text
    assert "jorsho_test_bot" in text
    assert "ورود مدیران" in text


async def test_bad_signature_and_non_admin_rejected(panel):
    _settings, _factory, client = panel
    resp = await client.get(
        "/admin/auth/telegram", params=_signed_params(OWNER_ID, bad_hash=True), allow_redirects=False
    )
    assert resp.status == 403

    resp = await client.get(
        "/admin/auth/telegram", params=_signed_params(999999), allow_redirects=False
    )
    assert resp.status == 403
    assert "فهرست مدیران نیست" in await resp.text()


async def test_owner_dashboard_and_report_queue(panel):
    settings, factory, client = panel
    await _make_report(factory, settings)
    await _login(client, OWNER_ID)

    resp = await client.get("/admin")
    assert resp.status == 200
    text = await resp.text()
    assert "داشبورد" in text
    assert "گزارش‌های جدید" in text

    resp = await client.get("/admin/reports")
    assert resp.status == 200
    assert "گزارش‌شونده" in await resp.text()


async def test_support_role_cannot_open_reports(panel):
    _settings, _factory, client = panel
    await _login(client, SUPPORT_ID)

    resp = await client.get("/admin")
    assert resp.status == 200  # stats.view includes support

    resp = await client.get("/admin/reports")
    assert resp.status == 403
    assert "دسترسی کافی ندارید" in await resp.text()


async def test_moderator_decides_report_with_csrf(panel):
    settings, factory, client = panel
    report_id, _target_id = await _make_report(factory, settings)
    await _login(client, MODERATOR_ID)

    resp = await client.get(f"/admin/reports/{report_id}")
    assert resp.status == 200
    csrf = _csrf_from(await resp.text())

    # Missing CSRF token -> rejected before any service call.
    resp = await client.post(
        f"/admin/reports/{report_id}/decide",
        data={"decision": "dismissed", "reason": "بررسی شد و موردی نبود"},
        allow_redirects=False,
    )
    assert resp.status == 403

    resp = await client.post(
        f"/admin/reports/{report_id}/decide",
        data={"csrf": csrf, "decision": "dismissed", "reason": "بررسی شد و موردی نبود"},
        allow_redirects=False,
    )
    assert resp.status == 302
    assert resp.headers["Location"].startswith("/admin/reports?msg=report_decided")

    async with factory() as session:
        report = await session.get(Report, report_id)
        assert report.status == "dismissed"
        assert report.decision_code == "dismissed"


async def test_banned_decision_requires_fresh_totp(panel):
    settings, factory, client = panel
    report_id, target_id = await _make_report(factory, settings)

    # Enrol the owner's TOTP (same flow as the Telegram /admin commands).
    async with factory() as session:
        ctx = await AdminService(session, settings).ensure_admin(OWNER_ID)
        assert ctx is not None
        service = AdminService(session, settings)
        secret = await service.start_totp_enrollment(ctx)
        await service.confirm_totp_enrollment(
            ctx, totp_code_for_counter(secret, current_totp_counter())
        )

    await _login(client, OWNER_ID)
    resp = await client.get(f"/admin/reports/{report_id}")
    csrf = _csrf_from(await resp.text())

    # Wrong TOTP: rejected, target untouched.
    resp = await client.post(
        f"/admin/reports/{report_id}/decide",
        data={"csrf": csrf, "decision": "banned", "reason": "رفتار کلاهبرداری قطعی", "totp": "000000"},
        allow_redirects=False,
    )
    assert resp.status == 400
    async with factory() as session:
        target = await session.get(AppUser, target_id)
        assert target.state != "banned"

    # Fresh TOTP (next step avoids the enrollment replay guard): ban applies.
    fresh_code = totp_code_for_counter(secret, current_totp_counter() + 1)
    resp = await client.post(
        f"/admin/reports/{report_id}/decide",
        data={"csrf": csrf, "decision": "banned", "reason": "رفتار کلاهبرداری قطعی", "totp": fresh_code},
        allow_redirects=False,
    )
    assert resp.status == 302
    async with factory() as session:
        report = await session.get(Report, report_id)
        assert report.status == "actioned"
        target = await session.get(AppUser, target_id)
        assert target.state == "banned"


async def test_export_is_owner_only_and_needs_totp(panel):
    settings, factory, client = panel
    _report_id, target_id = await _make_report(factory, settings)

    async with factory() as session:
        ctx = await AdminService(session, settings).ensure_admin(MODERATOR_ID)
        assert ctx is not None

    # Moderator: export is forbidden at the service layer even with a token.
    await _login(client, MODERATOR_ID)
    resp = await client.get("/admin/export")
    csrf = _csrf_from(await resp.text())
    resp = await client.post(
        "/admin/export",
        data={"csrf": csrf, "user_id": target_id, "reason": "بررسی پرونده", "totp": "123456"},
        allow_redirects=False,
    )
    assert resp.status in (400, 403)
    assert "application/json" not in resp.content_type

    # Owner with enrolled TOTP gets the JSON document.
    async with factory() as session:
        owner_ctx = await AdminService(session, settings).ensure_admin(OWNER_ID)
        assert owner_ctx is not None
        service = AdminService(session, settings)
        secret = await service.start_totp_enrollment(owner_ctx)
        await service.confirm_totp_enrollment(
            owner_ctx, totp_code_for_counter(secret, current_totp_counter())
        )
    # Switch identity on the same client: logout (CSRF from the page), login as owner.
    resp = await client.post("/admin/logout", data={"csrf": csrf}, allow_redirects=False)
    assert resp.status == 302
    await _login(client, OWNER_ID)
    resp = await client.get("/admin/export")
    csrf = _csrf_from(await resp.text())
    fresh_code = totp_code_for_counter(secret, current_totp_counter() + 1)
    resp = await client.post(
        "/admin/export",
        data={
            "csrf": csrf,
            "user_id": target_id,
            "reason": "بررسی پرونده امنیتی",
            "totp": fresh_code,
        },
        allow_redirects=False,
    )
    assert resp.status == 200
    payload = await resp.json()
    assert payload["user"]["id"] == target_id
