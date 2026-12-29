"""Load harness plumbing (Phase 7): a tiny in-process run exercises the
same scenario code as the 10k-target CLI (SQLite; numbers are not the
benchmark — PostgreSQL runs are)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from sqlalchemy import text

from dating_bot.infrastructure.database import Base
from dating_bot.repositories import models  # noqa: F401  (registers tables)


def _load_module():
    path = Path(__file__).resolve().parents[2] / "scripts" / "loadtest.py"
    spec = importlib.util.spec_from_file_location("loadtest_script", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def test_loadtest_scenario_small_run(tmp_path, settings):
    loadtest = _load_module()
    url = f"sqlite+aiosqlite:///{tmp_path}/load.db"
    factory, engine = loadtest._make_factory(url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.execute(text("PRAGMA journal_mode=WAL"))
            await conn.execute(text("PRAGMA busy_timeout=10000"))
        summary = await loadtest.run_scenario(
            factory,
            settings,
            users=24,
            concurrency=4,
            discovery_views=3,
            likes_per_user=3,
            chat_messages=2,
        )
    finally:
        await engine.dispose()

    assert summary["users"] == 24 and summary["concurrency"] == 4
    assert summary["seconds"] > 0 and summary["ops_per_second"] > 0
    ops = summary["ops"]
    assert ops["discovery"]["count"] > 0
    assert ops["like"]["count"] > 0
    # Neighbour likes guarantee mutual matches, so chat sends happen.
    assert ops["chat"]["count"] > 0
    assert ops["precheckout"]["count"] > 0
    for op_stats in ops.values():
        assert op_stats["p95_ms"] >= 0
    assert ops["discovery"]["errors"] < ops["discovery"]["count"]
