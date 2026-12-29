"""PaaS service launcher: run Alembic migrations, then exec the service.

Railway (and similar PaaS) run bot/admin/worker as *separate* services from
the same image. If every service ran ``alembic upgrade head`` at startup they
would race each other on first deploy. This launcher serialises migrations
across services with a PostgreSQL advisory lock, then replaces itself with
the target process (``os.execvp``) so signals from the platform reach the app.

Usage:
    python scripts/deploy/run_paas_service.py bot
    python scripts/deploy/run_paas_service.py admin
    python scripts/deploy/run_paas_service.py worker
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
_SRC = ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

# Arbitrary fixed key for the migration advisory lock (any bigint works as
# long as every JorSho deploy uses the same one).
MIGRATION_LOCK_KEY = 727_272_727

SERVICE_COMMANDS: dict[str, list[str]] = {
    "bot": [sys.executable, "apps/bot/main.py"],
    "admin": [sys.executable, "apps/admin/main.py"],
    "worker": [sys.executable, "apps/worker/main.py"],
}


def service_command(name: str) -> list[str]:
    try:
        return list(SERVICE_COMMANDS[name])
    except KeyError:
        raise ValueError(f"unknown PaaS service: {name!r} (expected one of {sorted(SERVICE_COMMANDS)})") from None


def needs_postgres_lock(database_url: str) -> bool:
    return database_url.startswith(("postgresql", "postgres"))


def asyncpg_dsn(database_url: str) -> str:
    """Convert a SQLAlchemy asyncpg URL to a bare asyncpg DSN."""
    cleaned = database_url.strip()
    if cleaned.startswith("postgresql+asyncpg://"):
        return "postgresql://" + cleaned.removeprefix("postgresql+asyncpg://")
    if cleaned.startswith("postgres://"):
        return "postgresql://" + cleaned.removeprefix("postgres://")
    return cleaned


def _database_url() -> str:
    from dating_bot.infrastructure.config import normalize_database_url

    env_url = os.getenv("DATABASE_URL", "").strip()
    if not env_url:
        raise ValueError(
            "DATABASE_URL is not set. Create the PostgreSQL service in the same "
            "project/namespace and set DATABASE_URL to its internal connection URL."
        )
    return normalize_database_url(env_url)


def _database_host(database_url: str) -> str:
    """Hostname part of a DB URL, safe to print (no credentials)."""
    return urlsplit(asyncpg_dsn(database_url)).hostname or "<unknown>"


def _connect_timeout_seconds() -> int:
    try:
        return max(0, int(os.getenv("PAAS_DB_CONNECT_TIMEOUT_SECONDS", "60")))
    except ValueError:
        return 60


async def _connect_with_retry(database_url: str):
    """Connect to PostgreSQL, retrying transient DNS/connection failures.

    On a PaaS the database service may still be provisioning (or its DNS
    record propagating) when the app starts. Auth/protocol errors are not
    OSError and propagate immediately.
    """
    import asyncpg

    timeout = _connect_timeout_seconds()
    deadline = time.monotonic() + timeout
    host = _database_host(database_url)
    attempt = 0
    while True:
        attempt += 1
        try:
            return await asyncpg.connect(dsn=asyncpg_dsn(database_url))
        except OSError:
            if time.monotonic() >= deadline:
                raise
            print(
                f"warning: PostgreSQL host {host!r} not reachable yet (attempt {attempt}); retrying...",
                file=sys.stderr,
            )
            await asyncio.sleep(min(0.5 * attempt, 5.0))


def _run_alembic() -> int:
    # The package may not be installed (ParsPack-style Python templates only
    # install requirements.txt), so put src/ on the subprocess PYTHONPATH.
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(_SRC) + (os.pathsep + existing if existing else "")
    return subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT,
        check=False,
        env=env,
    ).returncode


async def _migrate_locked(database_url: str) -> int:
    connection = await _connect_with_retry(database_url)
    try:
        await connection.fetchval("SELECT pg_advisory_lock($1)", MIGRATION_LOCK_KEY)
        try:
            return await asyncio.to_thread(_run_alembic)
        finally:
            await connection.fetchval("SELECT pg_advisory_unlock($1)", MIGRATION_LOCK_KEY)
    finally:
        await connection.close()


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        command = service_command(args[0])
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        database_url = _database_url()
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        if needs_postgres_lock(database_url):
            migrate_code = asyncio.run(_migrate_locked(database_url))
        else:  # local SQLite development: no advisory lock needed
            migrate_code = _run_alembic()
    except OSError as exc:
        print(
            f"error: cannot connect to PostgreSQL host {_database_host(database_url)!r} ({exc}). "
            "Check that the PostgreSQL service exists in the same project/namespace, is running, "
            "and DATABASE_URL uses the internal host from its connection info "
            "(not a placeholder and not the public NodePort host).",
            file=sys.stderr,
        )
        return 1
    if migrate_code != 0:
        print(f"error: alembic upgrade head failed with exit code {migrate_code}", file=sys.stderr)
        return migrate_code

    os.execvp(command[0], command)
    return 0  # pragma: no cover - execvp replaced the process


if __name__ == "__main__":
    raise SystemExit(main())
