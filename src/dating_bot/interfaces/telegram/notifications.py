"""Outbox notification delivery (match-created events).

Used both by the arq worker cron and, best-effort, inline by the like
handler so a match notification is prompt.  Events are claimed atomically
(pending -> processing) so concurrent deliverers cannot send twice.
Intro messages are decrypted only here, at delivery time, and only for
the matched recipient.
"""

from __future__ import annotations

import logging
from typing import Any

from dating_bot.infrastructure.config import Settings
from dating_bot.repositories.discovery import MatchingRepository
from dating_bot.repositories.users import UserRepository
from dating_bot.services.matching_service import MatchingService
from dating_bot.services.registration_service import RegistrationService
from dating_bot.shared.locales import LocaleLoader
from dating_bot.shared.persian import to_persian_digits

log = logging.getLogger(__name__)


async def deliver_pending_outbox(
    settings: Settings,
    session_factory: Any,
    bot: Any,
    *,
    limit: int = 20,
    recipient_user_id: str | None = None,
) -> int:
    """Deliver up to ``limit`` pending events; returns the delivered count."""
    loader = LocaleLoader(default_locale="fa")
    async with session_factory() as session:
        event_ids = await MatchingRepository(session).list_pending_outbox_ids(
            limit=limit, recipient_user_id=recipient_user_id
        )

    delivered = 0
    for event_id in event_ids:
        async with session_factory() as session:
            if not await MatchingRepository(session).claim_outbox_event(event_id):
                continue
        try:
            async with session_factory() as session:
                repo = MatchingRepository(session)
                event = await repo.get_outbox_event(event_id)
                if event is None:
                    continue
                payload = event.payload or {}
                other_user_id = payload.get("other_user_id")
                recipient_user_id = event.recipient_user_id
                recipient = await UserRepository(session, settings).get_user(recipient_user_id)
                locale = recipient.locale if recipient and recipient.locale in loader.available_locales() else "fa"
                other_profile = (
                    await RegistrationService(session, settings).get_profile(other_user_id)
                    if other_user_id
                    else None
                )
                nickname = other_profile.nickname if other_profile and other_profile.nickname else ""
                telegram_id = await MatchingService(session, settings).get_telegram_id(recipient_user_id)
                if payload.get("text_key"):
                    params = {
                        key: (to_persian_digits(value) if locale == "fa" and isinstance(value, int) else value)
                        for key, value in (payload.get("params") or {}).items()
                    }
                    text = loader.t(str(payload["text_key"]), locale, **params)
                    await bot.send_message(chat_id=telegram_id, text=text)
                    async with session_factory() as session:
                        await MatchingRepository(session).mark_outbox_sent(event_id)
                    delivered += 1
                    continue
                text = loader.t("discover.match_found_other", locale, nickname=nickname)
                intro_like_id = payload.get("intro_like_id")
                intro_sender_id = payload.get("intro_sender_id")
                if intro_like_id and intro_sender_id:
                    like = await repo.get_like_by_id(str(intro_like_id))
                    if like is not None and like.intro_message_enc:
                        cipher = await UserRepository(session, settings).user_cipher(str(intro_sender_id))
                        intro_text = cipher.decrypt(like.intro_message_enc)
                        text += "\n\n" + loader.t("discover.intro_from", locale, message=intro_text)
            await bot.send_message(chat_id=telegram_id, text=text)
            async with session_factory() as session:
                await MatchingRepository(session).mark_outbox_sent(event_id)
            delivered += 1
        except Exception as exc:  # noqa: BLE001 - delivery failure is recorded, never raised
            log.error(
                "outbox delivery failed",
                extra={"fields": {"event_id": event_id, "error_type": type(exc).__name__}},
            )
            async with session_factory() as session:
                await MatchingRepository(session).record_outbox_failure(
                    event_id, error_type=type(exc).__name__
                )
    return delivered
