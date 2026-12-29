"""PaaS deployment compatibility (Railway): $PORT, DATABASE_URL, launcher."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from dating_bot.infrastructure.config import Settings, normalize_database_url

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER_PATH = ROOT / "scripts" / "deploy" / "run_paas_service.py"


def _load_launcher():
    spec = importlib.util.spec_from_file_location("run_paas_service", LAUNCHER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _settings(monkeypatch: pytest.MonkeyPatch, **overrides: object) -> Settings:
    monkeypatch.setenv("FIELD_ENCRYPTION_KEK", "")
    kwargs: dict[str, object] = {
        "_env_file": None,
        "app_env": "test",
        "bot_token": "test-token",
        "database_url": "sqlite+aiosqlite://",
    }
    kwargs.update(overrides)
    return Settings(**kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("postgresql://u:p@host:5432/db", "postgresql+asyncpg://u:p@host:5432/db"),
        ("postgres://u:p@host/db", "postgresql+asyncpg://u:p@host/db"),
        ("postgresql+psycopg2://u:p@host/db", "postgresql+asyncpg://u:p@host/db"),
        ("postgresql+asyncpg://u:p@host/db", "postgresql+asyncpg://u:p@host/db"),
        ("sqlite+aiosqlite:///./dev.db", "sqlite+aiosqlite:///./dev.db"),
        ("  postgresql://u:p@host/db  ", "postgresql+asyncpg://u:p@host/db"),
    ],
)
def test_normalize_database_url(raw: str, expected: str) -> None:
    assert normalize_database_url(raw) == expected


def test_settings_normalizes_paas_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    settings = _settings(monkeypatch, database_url="postgresql://u:p@postgres.railway.internal:5432/railway")
    assert settings.database_url == "postgresql+asyncpg://u:p@postgres.railway.internal:5432/railway"


def test_port_env_fallback_when_ports_not_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PORT", "10000")
    settings = _settings(monkeypatch)
    assert settings.webhook_port == 10000
    assert settings.admin_panel_port == 10000


def test_explicit_port_wins_over_paas_port_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PORT", "10000")
    settings = _settings(monkeypatch, webhook_port=8080)
    assert settings.webhook_port == 8080
    # The other web process still follows $PORT in its own container.
    assert settings.admin_panel_port == 10000


def test_local_port_defaults_without_paas_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PORT", raising=False)
    settings = _settings(monkeypatch)
    assert settings.webhook_port == 8080
    assert settings.admin_panel_port == 8090


def test_launcher_service_commands() -> None:
    launcher = _load_launcher()
    assert launcher.service_command("bot")[1].endswith("apps/bot/main.py")
    assert launcher.service_command("admin")[1].endswith("apps/admin/main.py")
    assert launcher.service_command("worker")[1].endswith("apps/worker/main.py")
    with pytest.raises(ValueError, match="unknown PaaS service"):
        launcher.service_command("caddy")


def test_launcher_lock_and_dsn_helpers() -> None:
    launcher = _load_launcher()
    assert launcher.needs_postgres_lock("postgresql+asyncpg://u:p@h/db") is True
    assert launcher.needs_postgres_lock("postgres://u:p@h/db") is True
    assert launcher.needs_postgres_lock("sqlite+aiosqlite://") is False
    assert launcher.asyncpg_dsn("postgresql+asyncpg://u:p@h/db") == "postgresql://u:p@h/db"
    assert launcher.asyncpg_dsn("postgres://u:p@h/db") == "postgresql://u:p@h/db"


def test_launcher_alembic_subprocess_gets_src_on_pythonpath(monkeypatch: pytest.MonkeyPatch) -> None:
    launcher = _load_launcher()
    captured: dict[str, object] = {}

    class _Result:
        returncode = 0

    def _fake_run(cmd, **kwargs):  # type: ignore[no-untyped-def]
        captured["cmd"] = cmd
        captured["env"] = kwargs.get("env", {})
        return _Result()

    monkeypatch.setattr(launcher.subprocess, "run", _fake_run)
    assert launcher._run_alembic() == 0
    assert captured["cmd"][1:] == ["-m", "alembic", "upgrade", "head"]
    assert str(launcher._SRC) in str(captured["env"]["PYTHONPATH"])


def test_launcher_requires_database_url_env(monkeypatch: pytest.MonkeyPatch) -> None:
    launcher = _load_launcher()
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValueError, match="DATABASE_URL is not set"):
        launcher._database_url()
    assert launcher.main(["bot"]) == 2
    # Host extraction for error messages must never leak credentials.
    assert launcher._database_host("postgresql+asyncpg://user:secret@db.internal:5432/app") == "db.internal"


async def test_launcher_connect_retries_dns_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    import socket
    import sys
    import types

    launcher = _load_launcher()
    monkeypatch.setenv("PAAS_DB_CONNECT_TIMEOUT_SECONDS", "5")
    calls = {"count": 0}
    sentinel = object()

    async def flaky_connect(dsn: str) -> object:
        calls["count"] += 1
        if calls["count"] == 1:
            raise socket.gaierror(-2, "Name or service not known")
        assert dsn.startswith("postgresql://")
        return sentinel

    fake_asyncpg = types.ModuleType("asyncpg")
    fake_asyncpg.connect = flaky_connect  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "asyncpg", fake_asyncpg)

    connection = await launcher._connect_with_retry("postgresql+asyncpg://user:pass@db.internal:5432/app")
    assert connection is sentinel
    assert calls["count"] == 2


def test_parspack_python_template_requirements_and_entrypoints() -> None:
    requirements = (ROOT / "requirements.txt").read_text().lower()
    for package in ("aiogram", "sqlalchemy", "asyncpg", "alembic", "pydantic", "cryptography", "pillow", "redis", "arq", "boto3"):
        assert package in requirements
    assert "pytest" not in requirements  # runtime-only file

    for shim, service in (("bot_app.py", "bot"), ("admin_app.py", "admin"), ("worker_app.py", "worker")):
        text = (ROOT / shim).read_text()
        assert "run_paas_service.py" in text
        assert f'"{service}"' in text


def test_railway_iac_declares_full_stack_without_secrets() -> None:
    iac = (ROOT / ".railway" / "railway.ts").read_text()
    for service_name in ("bot", "admin", "worker"):
        assert f'service("{service_name}"' in iac
    assert 'postgres("Postgres")' in iac
    assert 'redis("Redis")' in iac
    assert 'bucket("storage"' in iac
    assert 'branch: "main"' in iac
    assert "run_paas_service.py bot" in iac
    assert "run_paas_service.py admin" in iac
    assert "run_paas_service.py worker" in iac
    assert 'healthcheckPath: "/healthz"' in iac
    assert 'healthcheckPath: "/admin/healthz"' in iac
    # Secrets must never be literals in source: shared refs or preserve() only.
    assert "ctx.shared.BOT_TOKEN" in iac
    assert "ctx.shared.FIELD_ENCRYPTION_KEK" in iac
    assert "preserve()" in iac
