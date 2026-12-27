"""In-process load test for the 10k-active target (Phase 7).

Locked definition (PHASE1 §10.2 deferred item):
  *An "active" user* = profile status=active and seen within 30 days.
  The load target is 10,000 seeded active users with a peak of
  ``--concurrency`` simultaneous sessions. Each virtual session runs:
  discovery views, likes (deterministic neighbours first, so mutual
  matches really form), chat sends inside those matches, and every
  10th session a Stars invoice + pre-checkout validation.

Measurements are at the service layer (Telegram network time and the
Bot API send path are excluded; outbound delivery is paced separately
by the outbox/broadcast rate limits). Run against PostgreSQL for
meaningful numbers; SQLite is plumbing-only (serialized writers).

Usage:
  .venv/bin/python scripts/loadtest.py --database-url postgresql+asyncpg://... \
      --users 10000 --concurrency 200
Exit code is non-zero when a p95 threshold is exceeded.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

BATCH = 500


async def _seed_users(session_factory, settings, count: int) -> list[str]:
    from sqlalchemy.ext.asyncio import AsyncSession

    from dating_bot.infrastructure.crypto import BlindIndex, FieldCipher, KeyWrapper
    from dating_bot.repositories.models import (
        AppUser,
        Preference,
        Profile,
        ProfileInterest,
        UserIdentity,
    )
    from dating_bot.repositories.reference import ReferenceRepository

    async with session_factory() as session:
        assert isinstance(session, AsyncSession)
        await ReferenceRepository(session).seed()
        await session.commit()
    async with session_factory() as session:
        city = await ReferenceRepository(session).find_city("tehran", "تهران")
        assert city is not None
        city_id = city.id
        blind = BlindIndex(settings.pepper_bytes)
        wrapper = KeyWrapper(settings.kek_bytes)
        now = datetime.now(UTC)
        ids: list[str] = []
        pending: list = []
        for index in range(count):
            user_id = str(uuid.uuid4())
            ids.append(user_id)
            telegram_id = 900_000_000 + index
            cipher = FieldCipher.generate()
            pending.append(
                AppUser(
                    id=user_id,
                    state="active",
                    locale="fa",
                    last_seen_at=now - timedelta(minutes=index % (30 * 24 * 60)),
                )
            )
            pending.append(
                UserIdentity(
                    user_id=user_id,
                    telegram_id_enc=cipher.encrypt(str(telegram_id)),
                    telegram_id_hmac=blind.index(str(telegram_id)),
                    wrapped_dek=wrapper.wrap(cipher.key_bytes),
                )
            )
            pending.append(
                Profile(
                    user_id=user_id,
                    nickname=f"user{index}",
                    birth_year=1375,
                    gender="female" if index % 2 == 0 else "male",
                    province_code="tehran",
                    city_id=city_id,
                    goal="friendship",
                    bio="سلام",
                    status="active",
                )
            )
            pending.append(Preference(user_id=user_id))
            pending.append(ProfileInterest(user_id=user_id, tag_code="music"))
            if len(pending) >= BATCH * 5:
                session.add_all(pending)
                await session.flush()
                pending = []
        if pending:
            session.add_all(pending)
        await session.commit()
    return ids


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = min(len(ordered) - 1, round((pct / 100.0) * (len(ordered) - 1)))
    return ordered[rank]


async def run_scenario(
    session_factory,
    settings,
    *,
    users: int,
    concurrency: int,
    discovery_views: int = 20,
    likes_per_user: int = 10,
    chat_messages: int = 10,
    seed: int = 1,
) -> dict:
    from dating_bot.infrastructure.storage import make_storage
    from dating_bot.services.chat_service import ChatService
    from dating_bot.services.discovery_service import DiscoveryService
    from dating_bot.services.matching_service import MatchingService
    from dating_bot.services.payment_service import PaymentService

    ids = await _seed_users(session_factory, settings, users)
    media = make_storage(settings, "media")
    latencies: dict[str, list[float]] = {"discovery": [], "like": [], "chat": [], "precheckout": []}
    errors: dict[str, int] = {key: 0 for key in latencies}
    semaphore = asyncio.Semaphore(concurrency)
    rng = random.Random(seed)

    async def timed(op: str, coro_factory) -> None:
        start = time.perf_counter()
        try:
            await coro_factory()
        except Exception:  # noqa: BLE001 - load harness records, never raises
            errors[op] += 1
            return
        latencies[op].append((time.perf_counter() - start) * 1000.0)

    async def virtual_user(index: int) -> None:
        user_id = ids[index]
        async with semaphore, session_factory() as session:
            discovery = DiscoveryService(session, settings)
            for _ in range(discovery_views):
                await timed("discovery", lambda: discovery.get_next_candidate(user_id))
            matching = MatchingService(session, settings)
            neighbours = [ids[(index + 1) % users], ids[(index - 1) % users]]
            targets = (neighbours + [rng.choice(ids) for _ in range(likes_per_user)])[:likes_per_user]
            for target in targets:
                if target != user_id:
                    await timed("like", lambda t=target: matching.create_like(user_id, t))
            chat = ChatService(session, settings, media)
            conversations = await matching.list_conversations(user_id)
            if conversations:
                conversation_id = conversations[0].id
                for _ in range(chat_messages):
                    await timed(
                        "chat",
                        lambda: chat.send_text(conversation_id, user_id, "سلام، برای تست بار"),
                    )
            if index % 10 == 0:
                payments = PaymentService(session, settings)

                async def _precheckout() -> None:
                    invoice = await payments.create_invoice(user_id, "boost_7d")
                    telegram_id = await matching.get_telegram_id(user_id)
                    await payments.validate_precheckout(
                        telegram_id,
                        payload=invoice.payload,
                        currency="XTR",
                        total_amount=invoice.amount_stars,
                    )

                await timed("precheckout", _precheckout)

    started = time.perf_counter()
    await asyncio.gather(*(virtual_user(i) for i in range(users)))
    elapsed = time.perf_counter() - started

    ops: dict[str, dict] = {}
    total_ops = 0
    for op, values in latencies.items():
        total_ops += len(values)
        ops[op] = {
            "count": len(values),
            "errors": errors[op],
            "p50_ms": round(statistics.median(values), 2) if values else 0.0,
            "p95_ms": round(_percentile(values, 95), 2),
            "p99_ms": round(_percentile(values, 99), 2),
            "max_ms": round(max(values), 2) if values else 0.0,
        }
    return {
        "users": users,
        "concurrency": concurrency,
        "seconds": round(elapsed, 2),
        "ops_per_second": round(total_ops / elapsed, 2) if elapsed else 0.0,
        "ops": ops,
    }


def _make_factory(database_url: str):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
    engine = create_async_engine(database_url, pool_pre_ping=True, connect_args=connect_args)
    return async_sessionmaker(engine, expire_on_commit=False), engine


async def _main_async(args: argparse.Namespace) -> int:
    from dating_bot.infrastructure.config import Settings
    from dating_bot.infrastructure.database import Base
    from dating_bot.repositories import models  # noqa: F401

    settings = Settings(app_env="test", database_url=args.database_url)
    if args.database_url.startswith("sqlite"):
        settings.local_storage_path = args.storage_dir
    factory, engine = _make_factory(args.database_url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            if args.database_url.startswith("sqlite"):
                for pragma in ("PRAGMA journal_mode=WAL", "PRAGMA busy_timeout=10000"):
                    await conn.execute(__import__("sqlalchemy").text(pragma))
        summary = await run_scenario(
            factory,
            settings,
            users=args.users,
            concurrency=args.concurrency,
            discovery_views=args.discovery_views,
            likes_per_user=args.likes_per_user,
            chat_messages=args.chat_messages,
        )
    finally:
        await engine.dispose()
    print(json.dumps(summary, indent=2))
    thresholds = {
        "discovery": args.max_p95_discovery_ms,
        "like": args.max_p95_like_ms,
        "chat": args.max_p95_chat_ms,
        "precheckout": args.max_p95_precheckout_ms,
    }
    exceeded = [
        op for op, limit in thresholds.items() if summary["ops"][op]["p95_ms"] > limit
    ]
    if exceeded:
        print(f"p95 threshold exceeded for: {', '.join(exceeded)}", file=sys.stderr)
        return 1
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default="sqlite+aiosqlite:///./loadtest.db")
    parser.add_argument("--storage-dir", default="./loadtest-storage")
    parser.add_argument("--users", type=int, default=10_000)
    parser.add_argument("--concurrency", type=int, default=200)
    parser.add_argument("--discovery-views", type=int, default=20)
    parser.add_argument("--likes-per-user", type=int, default=10)
    parser.add_argument("--chat-messages", type=int, default=10)
    parser.add_argument("--max-p95-discovery-ms", type=float, default=300.0)
    parser.add_argument("--max-p95-like-ms", type=float, default=200.0)
    parser.add_argument("--max-p95-chat-ms", type=float, default=200.0)
    parser.add_argument("--max-p95-precheckout-ms", type=float, default=100.0)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_main_async(args)))


if __name__ == "__main__":
    main()
