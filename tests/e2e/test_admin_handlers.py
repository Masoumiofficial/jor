"""Admin panel + appeals handler flows with simulated Telegram objects (Phase 5)."""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message as TgMessage
from sqlalchemy import select

from dating_bot.domain.errors import DomainError
from dating_bot.infrastructure.storage import LocalObjectStorage
from dating_bot.interfaces.telegram.handlers import admin as admin_h
from dating_bot.interfaces.telegram.handlers import appeals as appeals_h
from dating_bot.interfaces.telegram.states import AdminPanel, Appeal
from dating_bot.repositories.models import Appeal as AppealModel
from dating_bot.repositories.models import AppUser
from dating_bot.services.admin_service import (
    AdminService,
    current_totp_counter,
    totp_code_for_counter,
)
from dating_bot.services.matching_service import ReportService
from tests.integration.test_discovery_service import make_user


class FakeMessage(TgMessage):
    def __init__(self, text: str | None = None, telegram_id: int = 980001):
        object.__setattr__(self, "from_user", SimpleNamespace(id=telegram_id))
        object.__setattr__(self, "chat", SimpleNamespace(type="private"))
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "answers", [])
        object.__setattr__(self, "photo_answers", [])
        object.__setattr__(self, "documents", [])

    async def answer(self, text, reply_markup=None, **kwargs):
        self.answers.append((text, reply_markup))
        return self

    async def answer_photo(self, photo=None, caption=None, reply_markup=None, **kwargs):
        self.photo_answers.append((photo, caption, reply_markup))
        return self

    async def answer_document(self, document=None, caption=None, **kwargs):
        self.documents.append((document, caption))
        return self


class FakeCallback:
    def __init__(self, data: str, message: FakeMessage):
        self.data = data
        self.from_user = message.from_user
        self.message = message
        self.answer_calls: list[tuple[object, bool]] = []

    async def answer(self, text=None, show_alert: bool = False, **kwargs):
        self.answer_calls.append((text, show_alert))


class FakeBot:
    def __init__(self):
        self.sent: list[tuple[int, str]] = []
        self.photos: list[dict] = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text))
        return SimpleNamespace(message_id=555)

    async def send_photo(self, chat_id, photo=None, **kwargs):
        self.photos.append({"chat_id": chat_id, "photo": photo, **kwargs})
        return SimpleNamespace(message_id=556)


@pytest.fixture()
def fsm() -> FSMContext:
    storage = MemoryStorage()
    key = StorageKey(bot_id=0, chat_id=980001, user_id=980001)
    return FSMContext(storage=storage, key=key)


@pytest.fixture()
def media_storage(settings):
    return LocalObjectStorage(settings.local_storage_path + "/media")


def _data(session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage):
    return {
        "session": session,
        "settings": settings,
        "locale_loader": loader,
        "photos_storage": photos_storage,
        "evidence_storage": evidence_storage,
        "session_factory": session_factory,
        "media_storage": media_storage,
    }


def _all_text(message: FakeMessage) -> str:
    return "\n".join(str(text) for text, _ in message.answers)


async def _verified_admin(session, settings, data, fsm, telegram_id: int = 980001):
    """Drive the real TOTP enrollment handler flow; return (ctx, message)."""
    msg = FakeMessage(telegram_id=telegram_id)
    await admin_h.cmd_admin(msg, fsm, data)
    start_cb = FakeCallback("admin:totp", FakeMessage(telegram_id=telegram_id))
    await admin_h.admin_totp_start(start_cb, fsm, data)
    shown = _all_text(start_cb.message)
    match = re.search(r"\n([A-Z2-7]{32})\n", shown)
    assert match, shown
    secret = match.group(1)
    code_msg = FakeMessage(
        text=totp_code_for_counter(secret, current_totp_counter()), telegram_id=telegram_id
    )
    await admin_h.totp_enroll_code(code_msg, fsm, data)
    assert "احراز هویت دومرحله‌ای فعال شد" in _all_text(code_msg)
    return msg


async def test_non_admin_denied_and_owner_totp_flow(
    session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage, fsm
):
    settings.admin_owner_telegram_ids = "980001"
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage)
    await make_user(session, settings, 980001, nickname="مدیر")

    stranger = FakeMessage(telegram_id=989999)
    await admin_h.cmd_admin(stranger, fsm, data)
    assert "دسترسی مدیریت ندارید" in _all_text(stranger)

    msg = FakeMessage(telegram_id=980001)
    await admin_h.cmd_admin(msg, fsm, data)
    assert "احراز هویت دومرحله‌ای" in _all_text(msg)

    start_cb = FakeCallback("admin:totp", FakeMessage(telegram_id=980001))
    await admin_h.admin_totp_start(start_cb, fsm, data)
    shown = _all_text(start_cb.message)
    match = re.search(r"\n([A-Z2-7]{32})\n", shown)
    assert match, shown
    secret = match.group(1)
    bad = FakeMessage(text="000000", telegram_id=980001)
    await admin_h.totp_enroll_code(bad, fsm, data)
    assert "نامعتبر" in _all_text(bad)
    assert (await fsm.get_state()) == AdminPanel.awaiting_totp_enroll_code.state

    good = FakeMessage(text=totp_code_for_counter(secret, current_totp_counter()), telegram_id=980001)
    await admin_h.totp_enroll_code(good, fsm, data)
    assert "فعال شد" in _all_text(good)
    assert (await fsm.get_data()).get("admin_verified_at")


async def test_report_decision_ban_then_appeal_restores(
    session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage, fsm
):
    settings.admin_owner_telegram_ids = "980011"
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage)
    await make_user(session, settings, 980011, nickname="مدیر")
    target = await make_user(session, settings, 980012, nickname="متخلف")
    reporter = await make_user(session, settings, 980013, nickname="گزارشگر")
    report = await ReportService(session, settings).create_report(reporter, target, "scam")
    bot = FakeBot()
    await _verified_admin(session, settings, data, fsm, 980011)

    queue_msg = FakeMessage(telegram_id=980011)
    await admin_h.admin_queue(FakeCallback("admin:queue", queue_msg), fsm, data)
    assert "صف گزارش" in _all_text(queue_msg)

    detail_msg = FakeMessage(telegram_id=980011)
    await admin_h.admin_report(FakeCallback(f"admin:report:{report.id}", detail_msg), fsm, data)
    assert "متخلف" in _all_text(detail_msg)

    act_msg = FakeMessage(telegram_id=980011)
    await admin_h.admin_act_start(FakeCallback(f"admin:act:banned:{report.id}", act_msg), fsm, data)
    assert (await fsm.get_state()) == AdminPanel.awaiting_action_reason.state

    reason_msg = FakeMessage(text="درخواست پول و کارت بانکی", telegram_id=980011)
    await admin_h.admin_act_reason(reason_msg, fsm, data, bot)
    assert "ثبت شد" in _all_text(reason_msg)
    banned = await session.get(AppUser, target)
    assert banned is not None and banned.state == "banned"
    assert any(chat == 980012 for chat, _ in bot.sent)

    # Appeal as the banned user (own FSM context, as in real Telegram).
    appeal_fsm = FSMContext(
        storage=MemoryStorage(), key=StorageKey(bot_id=0, chat_id=980012, user_id=980012)
    )
    appeal_msg = FakeMessage(telegram_id=980012)
    await appeals_h.cmd_appeal(appeal_msg, appeal_fsm, data)
    assert (await appeal_fsm.get_state()) == Appeal.awaiting_reason.state
    reason_user = FakeMessage(text="حسابم دسترسیم را از دست دادم و اشتباه شده است", telegram_id=980012)
    await appeals_h.appeal_reason_received(reason_user, appeal_fsm, data)
    assert "ثبت شد" in _all_text(reason_user)

    list_msg = FakeMessage(telegram_id=980011)
    await admin_h.admin_appeals(FakeCallback("admin:appeals", list_msg), fsm, data)
    assert "اعتراض" in _all_text(list_msg)

    appeal = (await session.scalars(select(AppealModel))).first()
    assert appeal is not None

    detail_appeal = FakeMessage(telegram_id=980011)
    await admin_h.admin_appeal_detail(FakeCallback(f"admin:appeal:{appeal.id}", detail_appeal), fsm, data)
    assert "اشتباه شده" in _all_text(detail_appeal)

    decide_msg = FakeMessage(telegram_id=980011)
    await admin_h.admin_appeal_decide(FakeCallback(f"admin:apd:1:{appeal.id}", decide_msg), fsm, data, bot)
    restored = await session.get(AppUser, target)
    assert restored is not None and restored.state == "active"
    assert any(chat == 980012 and "فعال شد" in text for chat, text in bot.sent)


async def test_support_stats_allowed_but_search_denied(
    session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage, fsm
):
    settings.admin_support_telegram_ids = "980021"
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage)
    support_user = await make_user(session, settings, 980021, nickname="پشتیبان")
    ctx = await AdminService(session, settings).ensure_admin(980021)
    assert ctx is not None and support_user
    await _verified_admin(session, settings, data, fsm, 980021)

    stats_msg = FakeMessage(telegram_id=980021)
    await admin_h.admin_stats(FakeCallback("admin:stats", stats_msg), fsm, data)
    assert "آمار کلی" in _all_text(stats_msg)

    with pytest.raises(DomainError):
        await AdminService(session, settings, media_storage).search_messages(ctx, "سلام")
