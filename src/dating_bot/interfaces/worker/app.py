"""arq worker: periodic purges (verification photos, processed updates)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

from aiogram import Bot
from arq import cron
from arq import run_worker as arq_run_worker
from arq.connections import RedisSettings

from dating_bot.infrastructure.config import get_settings
from dating_bot.infrastructure.database import dispose_engine, make_session_factory
from dating_bot.infrastructure.storage import make_storage
from dating_bot.interfaces.telegram.notifications import deliver_pending_outbox
from dating_bot.repositories.discovery import MatchingRepository
from dating_bot.repositories.users import UserRepository
from dating_bot.services.admin_service import AdminService
from dating_bot.services.chat_service import ChatService
from dating_bot.services.game_service import GameService
from dating_bot.services.moderation_service import ModerationService
from dating_bot.services.payment_service import PaymentService
from dating_bot.services.photo_service import PhotoService
from dating_bot.services.referral_service import ReferralService
from dating_bot.shared.logging_config import configure_logging

log = logging.getLogger(__name__)


async def _heartbeat(ctx: dict) -> None:
    """Redis liveness key consumed by scripts/deploy/healthcheck.py."""
    redis = ctx.get("redis") if ctx else None
    if redis is None:
        return
    try:
        await redis.set("dating_bot:worker:heartbeat", datetime.now(UTC).isoformat(), ex=900)
    except Exception as exc:  # noqa: BLE001 - heartbeat must never fail a job
        log.warning("worker heartbeat failed", extra={"fields": {"error_type": type(exc).__name__}})


async def purge_expired_verifications(ctx: dict) -> None:
    await _heartbeat(ctx)
    settings = get_settings()
    session_factory = make_session_factory(settings.database_url, pool_size=settings.db_pool_size, max_overflow=settings.db_max_overflow, pool_timeout_seconds=settings.db_pool_timeout_seconds)
    try:
        async with session_factory() as session:
            photos = PhotoService(
                session, settings, make_storage(settings, "photos"), make_storage(settings, "evidence")
            )
            purged = await photos.purge_expired_verifications()
            matching = MatchingRepository(session)
            impressions = await matching.purge_impressions_before(
                datetime.now(UTC) - timedelta(days=settings.discovery_impression_ttl_days)
            )
            repo = UserRepository(session, settings)
            updates = await repo.purge_processed_updates(
                datetime.now(UTC) - timedelta(days=7)
            )
            log.info(
                "periodic purge finished",
                extra={"fields": {"verification_objects": purged, "processed_updates": updates, "impressions": impressions}},
            )
    finally:
        await dispose_engine(session_factory)


async def process_outbox(ctx: dict) -> None:
    await _heartbeat(ctx)
    """Deliver pending match notifications (fallback for inline delivery)."""
    settings = get_settings()
    if not settings.bot_token:
        log.warning("BOT_TOKEN missing; skipping outbox delivery", extra={"fields": {}})
        return
    session_factory = make_session_factory(settings.database_url, pool_size=settings.db_pool_size, max_overflow=settings.db_max_overflow, pool_timeout_seconds=settings.db_pool_timeout_seconds)
    bot = Bot(settings.bot_token)
    try:
        delivered = await deliver_pending_outbox(settings, session_factory, bot, limit=50)
        if delivered:
            log.info("outbox events delivered", extra={"fields": {"count": delivered}})
    finally:
        await bot.session.close()
        await dispose_engine(session_factory)



async def expire_game_rounds(ctx: dict) -> None:
    await _heartbeat(ctx)
    """Skip rounds whose timer expired (answers stay penalty-free)."""
    settings = get_settings()
    session_factory = make_session_factory(settings.database_url, pool_size=settings.db_pool_size, max_overflow=settings.db_max_overflow, pool_timeout_seconds=settings.db_pool_timeout_seconds)
    try:
        async with session_factory() as session:
            affected = await GameService(session, settings).expire_rounds()
            if affected:
                log.info("expired game rounds advanced", extra={"fields": {"sessions": len(affected)}})
    finally:
        await dispose_engine(session_factory)


async def chat_lifecycle(ctx: dict) -> None:
    await _heartbeat(ctx)
    """Expire contact requests, close idle chats, purge old bodies."""
    settings = get_settings()
    session_factory = make_session_factory(settings.database_url, pool_size=settings.db_pool_size, max_overflow=settings.db_max_overflow, pool_timeout_seconds=settings.db_pool_timeout_seconds)
    try:
        async with session_factory() as session:
            service = ChatService(session, settings, make_storage(settings, "media"))
            expired = await service.expire_pending_contact_exchanges()
            closed = await service.close_idle_conversations()
            purged = await service.purge_ready_messages()
            if expired or closed or purged:
                log.info(
                    "chat lifecycle finished",
                    extra={"fields": {"contacts_expired": expired, "idle_closed": closed, "messages_purged": purged}},
                )
    finally:
        await dispose_engine(session_factory)



async def deliver_broadcasts(ctx: dict) -> None:
    await _heartbeat(ctx)
    """Send queued broadcasts at the configured pace (Phase 5)."""
    settings = get_settings()
    if not settings.bot_token:
        return
    session_factory = make_session_factory(settings.database_url, pool_size=settings.db_pool_size, max_overflow=settings.db_max_overflow, pool_timeout_seconds=settings.db_pool_timeout_seconds)
    bot = Bot(settings.bot_token)
    try:
        async with session_factory() as session:
            service = AdminService(session, settings, make_storage(settings, "media"))
            sent = await service.deliver_broadcasts(bot, max_per_run=200)
            if sent:
                log.info("broadcast messages delivered", extra={"fields": {"count": sent}})
    finally:
        await bot.session.close()
        await dispose_engine(session_factory)


async def admin_lifecycle(ctx: dict) -> None:
    await _heartbeat(ctx)
    """Lift expired suspensions and purge old report evidence."""
    settings = get_settings()
    session_factory = make_session_factory(settings.database_url, pool_size=settings.db_pool_size, max_overflow=settings.db_max_overflow, pool_timeout_seconds=settings.db_pool_timeout_seconds)
    try:
        async with session_factory() as session:
            service = ModerationService(session, settings)
            lifted = await service.lift_expired_suspensions()
            purged = await service.purge_report_evidence()
            if lifted or purged:
                log.info(
                    "admin lifecycle finished",
                    extra={"fields": {"suspensions_lifted": lifted, "report_evidence_purged": purged}},
                )
    finally:
        await dispose_engine(session_factory)



async def payment_lifecycle(ctx: dict) -> None:
    await _heartbeat(ctx)
    """Expire stale invoices and advance referral rewards (Phase 6)."""
    settings = get_settings()
    session_factory = make_session_factory(settings.database_url, pool_size=settings.db_pool_size, max_overflow=settings.db_max_overflow, pool_timeout_seconds=settings.db_pool_timeout_seconds)
    try:
        async with session_factory() as session:
            expired = await PaymentService(session, settings).expire_pending_invoices()
            counts = await ReferralService(session, settings).process_referrals()
            if expired or any(counts.values()):
                log.info(
                    "payment lifecycle finished",
                    extra={"fields": {"invoices_expired": expired, **counts}},
                )
    finally:
        await dispose_engine(session_factory)


class WorkerSettings:
    functions: ClassVar[list[Any]] = [purge_expired_verifications, process_outbox, expire_game_rounds, chat_lifecycle, deliver_broadcasts, admin_lifecycle, payment_lifecycle]
    cron_jobs: ClassVar[list[Any]] = [cron(purge_expired_verifications, minute=0, run_at_startup=True), cron(process_outbox), cron(expire_game_rounds, minute=set(range(60))), cron(chat_lifecycle, minute=15, hour=set(range(24))), cron(deliver_broadcasts), cron(admin_lifecycle, minute=30, hour=set(range(24))), cron(payment_lifecycle, minute=40, hour=set(range(24)))]
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 10


def run_worker() -> None:
    configure_logging(get_settings().log_level)
    arq_run_worker(WorkerSettings)
