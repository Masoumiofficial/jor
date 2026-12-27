"""Shared commands: /help and /cancel."""

from __future__ import annotations

from typing import Any

from aiogram import Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from dating_bot.shared.locales import LocaleLoader

router = Router(name="common")


@router.message(Command("help"))
async def cmd_help(message: Message, data: dict[str, Any]) -> None:
    loader: LocaleLoader = data["locale_loader"]
    # /start is owned by the onboarding router; help lives here.
    await message.answer(loader.t("help.text") + "\n\n" + loader.t("consent.admin_access_disclosure"))


@router.message(Command("cancel"), StateFilter("*"))
async def cmd_cancel(message: Message, state: FSMContext, data: dict[str, Any]) -> None:
    loader: LocaleLoader = data["locale_loader"]
    await state.clear()
    await message.answer(loader.t("common.resume_hint"))
