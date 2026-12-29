"""Bot composition root: builds Bot/Dispatcher and runs polling (dev) or
webhook (production) modes."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.fsm.storage.base import BaseStorage
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, Message, Update

from dating_bot.infrastructure.alerts import schedule_alert
from dating_bot.infrastructure.config import Settings, get_settings
from dating_bot.infrastructure.database import dispose_engine, make_session_factory
from dating_bot.infrastructure.metrics import METRICS
from dating_bot.infrastructure.storage import make_storage
from dating_bot.interfaces.telegram.handlers import (
    admin,
    appeals,
    chat,
    common,
    discovery,
    games,
    onboarding,
    payments,
    profile,
)
from dating_bot.interfaces.telegram.middlewares import DbSessionMiddleware, UpdateIdempotencyMiddleware
from dating_bot.repositories.reference import ReferenceRepository
from dating_bot.shared.locales import LocaleLoader
from dating_bot.shared.logging_config import configure_logging

log = logging.getLogger(__name__)


def _fsm_storage(settings: Settings) -> BaseStorage:
    if settings.use_redis_fsm:
        from aiogram.fsm.storage.redis import RedisStorage

        return RedisStorage.from_url(settings.redis_url)
    return MemoryStorage()


def create_dispatcher(settings: Settings, session_factory: Any, loader: LocaleLoader) -> Dispatcher:
    photos_storage = make_storage(settings, "photos")
    evidence_storage = make_storage(settings, "evidence")
    media_storage = make_storage(settings, "media")
    dp = Dispatcher(storage=_fsm_storage(settings))

    dp.update.outer_middleware(UpdateIdempotencyMiddleware(session_factory, settings))
    db_session = DbSessionMiddleware(session_factory, settings, loader, photos_storage, evidence_storage, media_storage)
    dp.message.outer_middleware(db_session)
    dp.callback_query.outer_middleware(db_session)
    dp.pre_checkout_query.outer_middleware(db_session)

    dp.include_router(common.router)
    dp.include_router(onboarding.router)
    dp.include_router(profile.router)
    dp.include_router(discovery.router)
    dp.include_router(chat.router)
    dp.include_router(games.router)
    dp.include_router(payments.router)
    dp.include_router(appeals.router)
    dp.include_router(admin.router)

    @dp.errors()
    async def global_error_handler(event: Any) -> bool:
        exc = getattr(event, "exception", None)
        METRICS.inc_error()
        schedule_alert(
            settings,
            title="Unhandled update error",
            message=f"error_type={type(exc).__name__ if exc else 'unknown'}",
        )
        log.error(
            "unhandled update error",
            extra={"fields": {"error_type": type(exc).__name__ if exc else "unknown"}},
        )
        try:
            update: Update | None = getattr(event, "update", None)
            message: Message | None = None
            if isinstance(update, Update):
                message = update.message
                if message is None and update.callback_query is not None:
                    cb_message = update.callback_query.message
                    message = cb_message if isinstance(cb_message, Message) else None
            if message is not None:
                await message.answer(loader.t("error.generic"))
        except Exception:  # noqa: BLE001 - best-effort user notification only
            log.warning("could not notify user about an error", extra={"fields": {}})
        return True

    return dp


async def seed_reference_data(session_factory: Any, settings: Settings | None = None) -> None:
    async with session_factory() as session:
        repository = ReferenceRepository(session)
        await repository.seed()
        await repository.seed_adjacencies()
        await session.commit()
    if settings is not None:
        from dating_bot.interfaces.telegram.formatting import make_game_service

        async with session_factory() as session:
            await make_game_service({"session": session, "settings": settings}).seed_questions()


async def _set_bot_commands(bot: Bot, loader: LocaleLoader) -> None:
    await bot.set_my_commands(
        [
            BotCommand(command="start", description=loader.t("command.start_desc")),
            BotCommand(command="help", description=loader.t("command.help_desc")),
            BotCommand(command="profile", description=loader.t("command.profile_desc")),
            BotCommand(command="discover", description=loader.t("command.discover_desc")),
            BotCommand(command="matches", description=loader.t("command.matches_desc")),
            BotCommand(command="chats", description=loader.t("command.chats_desc")),
            BotCommand(command="games", description=loader.t("command.games_desc")),
            BotCommand(command="admin", description=loader.t("command.admin_desc")),
            BotCommand(command="appeal", description=loader.t("command.appeal_desc")),
            BotCommand(command="premium", description=loader.t("command.premium_desc")),
            BotCommand(command="invite", description=loader.t("command.invite_desc")),
            BotCommand(command="cancel", description=loader.t("command.cancel_desc")),
        ]
    )


def build_web_app(settings: Settings, session_factory: Any, dp: Dispatcher, bot: Bot):
    """Webhook aiohttp app plus ops endpoints (Phase 7).

    /healthz  liveness (no dependencies)
    /readyz   readiness (database answers SELECT 1)
    /metrics  Prometheus text counters (blocked publicly by Caddy in prod)
    """
    from aiogram.webhook.aiohttp_server import SimpleRequestHandler
    from aiohttp import web
    from sqlalchemy import text

    async def healthz(request: Any) -> Any:
        return web.json_response({"status": "ok"})

    async def readyz(request: Any) -> Any:
        try:
            async with session_factory() as session:
                await session.execute(text("SELECT 1"))
            return web.json_response({"status": "ready"})
        except Exception:  # noqa: BLE001 - readiness must report, not raise
            return web.json_response({"status": "not_ready"}, status=503)

    async def metrics(request: Any) -> Any:
        return web.Response(text=METRICS.render(), content_type="text/plain")

    app = web.Application()
    app.router.add_get("/healthz", healthz)
    app.router.add_get("/readyz", readyz)
    app.router.add_get("/metrics", metrics)
    webhook_handler = SimpleRequestHandler(dispatcher=dp, bot=bot, secret_token=settings.webhook_secret or None)
    webhook_handler.register(app, path=settings.webhook_path)
    return app


async def run_bot() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    if not settings.bot_token:
        raise RuntimeError("BOT_TOKEN environment variable is required")

    session_factory = make_session_factory(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout_seconds=settings.db_pool_timeout_seconds,
    )
    loader = LocaleLoader(default_locale="fa")
    dp = create_dispatcher(settings, session_factory, loader)
    bot = Bot(token=settings.bot_token, default=DefaultBotProperties(parse_mode=None))

    await seed_reference_data(session_factory, settings)
    try:
        await _set_bot_commands(bot, loader)
        if settings.bot_mode == "polling":
            log.info("starting bot in polling mode (development)", extra={"fields": {"mode": "polling"}})
            await dp.start_polling(bot)
        else:
            if not settings.webhook_url:
                raise RuntimeError("WEBHOOK_URL environment variable is required in webhook mode")
            from aiohttp import web

            async def on_startup(startup_bot: Bot) -> None:
                url = settings.webhook_url or ""
                if not url.rstrip("/").endswith(settings.webhook_path):
                    url = url.rstrip("/") + settings.webhook_path
                await startup_bot.set_webhook(url, secret_token=settings.webhook_secret or None)
                log.info("webhook registered", extra={"fields": {"mode": "webhook"}})

            dp.startup.register(on_startup)
            app = build_web_app(settings, session_factory, dp, bot)
            log.info(
                "starting webhook server",
                extra={"fields": {"host": settings.webhook_host, "port": settings.webhook_port}},
            )
            # web.run_app() is synchronous (it owns the event loop), so under
            # asyncio.run() we serve via AppRunner instead.
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, settings.webhook_host, settings.webhook_port)
            await site.start()
            try:
                await asyncio.Event().wait()
            finally:
                await runner.cleanup()
    finally:
        await bot.session.close()
        await dispose_engine(session_factory)
