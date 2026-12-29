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
from pathlib import Path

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
    from dating_bot.infrastructure.config import Settings, normalize_database_url

    env_url = os.getenv("DATABASE_URL", "").strip()
    if env_url:
        return normalize_database_url(env_url)
    return Settings().database_url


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
    import asyncpg

    connection = await asyncpg.connect(dsn=asyncpg_dsn(database_url))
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

    database_url = _database_url()
    if needs_postgres_lock(database_url):
        migrate_code = asyncio.run(_migrate_locked(database_url))
    else:  # local SQLite development: no advisory lock needed
        migrate_code = _run_alembic()
    if migrate_code != 0:
        print(f"error: alembic upgrade head failed with exit code {migrate_code}", file=sys.stderr)
        return migrate_code

    os.execvp(command[0], command)
    return 0  # pragma: no cover - execvp replaced the process


if __name__ == "__main__":
    raise SystemExit(main())
