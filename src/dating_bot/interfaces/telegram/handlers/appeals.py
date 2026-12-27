"""User appeals against moderation actions (Phase 5).

Suspended/banned users cannot use most flows, but /appeal stays
available: filing an appeal never requires an active profile.
"""

from __future__ import annotations

import logging
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from dating_bot.domain.enums import UserState
from dating_bot.interfaces.telegram.formatting import (
    answer_domain_error,
    make_moderation_service,
    make_registration_service,
)
from dating_bot.interfaces.telegram.states import Appeal
from dating_bot.shared.locales import LocaleLoader

log = logging.getLogger(__name__)
router = Router(name="appeals")


@router.message(Command("appeal"), StateFilter("*"))
async def cmd_appeal(message: Message, state: FSMContext, data: dict[str, Any]) -> None:
    if message.from_user is None:
        return
    loader: LocaleLoader = data["locale_loader"]
    user = await make_registration_service(data).users.get_user_by_telegram_id(message.from_user.id)
    if user is None:
        await message.answer(loader.t("error.account_not_found"))
        return
    locale = user.locale if user.locale in loader.available_locales() else "fa"
    if user.state not in (UserState.SUSPENDED.value, UserState.BANNED.value):
        await message.answer(loader.t("appeal.denied_state", locale))
        return
    await state.set_state(Appeal.awaiting_reason)
    await message.answer(loader.t("appeal.prompt", locale))


@router.message(Appeal.awaiting_reason, F.text & ~F.text.startswith("/"))
async def appeal_reason_received(message: Message, state: FSMContext, data: dict[str, Any]) -> None:
    if message.from_user is None or message.text is None:
        return
    loader: LocaleLoader = data["locale_loader"]
    registration = make_registration_service(data)
    user = await registration.users.get_user_by_telegram_id(message.from_user.id)
    if user is None:
        return
    locale = user.locale if user.locale in loader.available_locales() else "fa"
    try:
        await make_moderation_service(data).create_appeal(user.id, message.text)
    except Exception as exc:
        from dating_bot.domain.errors import DomainError

        if isinstance(exc, DomainError):
            await answer_domain_error(message, exc, data, locale)
            return
        raise
    await state.clear()
    await message.answer(loader.t("appeal.received", locale))
