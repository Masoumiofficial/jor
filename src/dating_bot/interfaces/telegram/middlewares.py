"""aiogram middlewares: DB session injection and update idempotency."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, Update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dating_bot.infrastructure.config import Settings
from dating_bot.infrastructure.metrics import METRICS
from dating_bot.infrastructure.storage import ObjectStorage
from dating_bot.repositories.users import UserRepository
from dating_bot.shared.locales import LocaleLoader
from dating_bot.shared.logging_config import trace_id_var

log = logging.getLogger(__name__)
Handler = Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]]


class DbSessionMiddleware(BaseMiddleware):
    """Opens one DB session per event and injects services' dependencies."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
        loader: LocaleLoader,
        photos_storage: ObjectStorage,
        evidence_storage: ObjectStorage,
        media_storage: ObjectStorage | None = None,
    ) -> None:
        self._factory = session_factory
        self._settings = settings
        self._loader = loader
        self._photos = photos_storage
        self._evidence = evidence_storage
        self._media = media_storage

    async def __call__(
        self, handler: Handler, event: TelegramObject, data: dict[str, Any]
    ) -> Any:
        token = trace_id_var.set(uuid.uuid4().hex[:12])
        try:
            async with self._factory() as session:
                data["session"] = session
                data["session_factory"] = self._factory
                data["settings"] = self._settings
                data["locale_loader"] = self._loader
                data["photos_storage"] = self._photos
                data["evidence_storage"] = self._evidence
                data["media_storage"] = self._media
                try:
                    result = await handler(event, data)
                    await session.commit()
                    METRICS.inc_update()
                    return result
                except Exception:
                    METRICS.inc_error()
                    await session.rollback()
                    raise
        finally:
            trace_id_var.reset(token)


class UpdateIdempotencyMiddleware(BaseMiddleware):
    """Skips Telegram updates already processed (retry after VPN drops).

    Registered on the Update observer so it sees ``update_id``.  A duplicate
    delivery is acknowledged without running handlers again, which prevents
    double registration, double consent rows and similar replay effects.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
    ) -> None:
        self._factory = session_factory
        self._settings = settings

    async def __call__(
        self, handler: Handler, event: TelegramObject, data: dict[str, Any]
    ) -> Any:
        if not isinstance(event, Update):
            return await handler(event, data)
        async with self._factory() as session:
            repo = UserRepository(session, self._settings)
            if await repo.processed_update_exists(event.update_id):
                log.info("duplicate update skipped", extra={"fields": {"update_id": event.update_id}})
                return None
        result = await handler(event, data)
        async with self._factory() as session:
            repo = UserRepository(session, self._settings)
            await repo.record_processed_update(event.update_id)
        return result
