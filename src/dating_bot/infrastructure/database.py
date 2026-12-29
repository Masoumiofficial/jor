"""Async SQLAlchemy engine/session factory."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


_ENGINES: dict[int, AsyncEngine] = {}


def make_session_factory(
    database_url: str,
    *,
    pool_size: int = 10,
    max_overflow: int = 20,
    pool_timeout_seconds: int = 30,
) -> async_sessionmaker[AsyncSession]:
    connect_args: dict[str, object] = {}
    engine_kwargs: dict[str, object] = {"pool_pre_ping": True}
    if database_url.startswith("sqlite"):
        connect_args = {"check_same_thread": False}
    else:
        # QueuePool tuning for the 10k-active load target (Phase 7):
        # per-process connections = pool_size + max_overflow.
        engine_kwargs.update(
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_timeout=pool_timeout_seconds,
        )
    engine = create_async_engine(database_url, connect_args=connect_args, **engine_kwargs)  # type: ignore[arg-type]
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    _ENGINES[id(factory)] = engine
    return factory


def _engine_for(factory: async_sessionmaker[AsyncSession]) -> AsyncEngine:
    engine = _ENGINES.get(id(factory))
    if engine is None:
        raise RuntimeError("unknown session factory (was it built by make_session_factory?)")
    return engine


async def create_all_tables(session_factory: async_sessionmaker[AsyncSession]) -> None:
    """Used by tests and local sqlite development only.

    Production schema is owned by Alembic migrations (see ../../migrations).
    """
    # Import models so they are registered on Base.metadata.
    from dating_bot.repositories import models  # noqa: F401

    engine = _engine_for(session_factory)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def dispose_engine(session_factory: async_sessionmaker[AsyncSession]) -> None:
    engine = _ENGINES.pop(id(session_factory), None)
    if engine is not None:
        await engine.dispose()
