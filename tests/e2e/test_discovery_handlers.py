"""Discovery handler flow with simulated Telegram objects (Phase 3)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message as TgMessage
from sqlalchemy import select

from dating_bot.interfaces.telegram.handlers import discovery as disc
from dating_bot.interfaces.telegram.states import Discovery
from dating_bot.repositories.models import Block, Report
from dating_bot.services.matching_service import MatchingService
from dating_bot.services.photo_service import PhotoService
from tests.integration.test_discovery_service import make_user


class FakeMessage(TgMessage):
    def __init__(self, text: str | None = None, telegram_id: int = 920001):
        object.__setattr__(self, "from_user", SimpleNamespace(id=telegram_id))
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "photo", None)
        object.__setattr__(self, "answers", [])
        object.__setattr__(self, "edits", [])
        object.__setattr__(self, "photo_answers", [])

    async def answer(self, text, reply_markup=None, **kwargs):
        self.answers.append((text, reply_markup))
        return self

    async def edit_text(self, text, reply_markup=None, **kwargs):
        self.edits.append((text, reply_markup))
        return self

    async def answer_photo(self, photo=None, caption=None, reply_markup=None, **kwargs):
        self.photo_answers.append((photo, caption, reply_markup))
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

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text))
        return SimpleNamespace()


@pytest.fixture()
def fsm() -> FSMContext:
    storage = MemoryStorage()
    key = StorageKey(bot_id=0, chat_id=920001, user_id=920001)
    return FSMContext(storage=storage, key=key)


def _data(session, settings, loader, photos_storage, evidence_storage, session_factory):
    return {
        "session": session,
        "settings": settings,
        "locale_loader": loader,
        "photos_storage": photos_storage,
        "evidence_storage": evidence_storage,
        "session_factory": session_factory,
    }


async def test_discover_card_pass_then_empty(
    session, settings, loader, photos_storage, evidence_storage, session_factory, fsm
):
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory)
    viewer = await make_user(session, settings, 920001, nickname="بیننده")
    target = await make_user(session, settings, 920002, nickname="کاندید")
    message = FakeMessage()
    await disc.cmd_discover(message, fsm, data)
    assert message.answers, "expected a discovery card"
    card_text = message.answers[0][0]
    assert "کاندید" in card_text
    assert "امتیاز تطبیق" in card_text
    assert (await fsm.get_state()) == Discovery.browsing.state
    assert (await fsm.get_data())["current_target_user_id"] == target

    message2 = FakeMessage()
    await disc.discover_pass(FakeCallback("discover:pass", message2), fsm, data)
    assert any("پروفایل تازه‌ای" in text for text, _ in message2.answers)
    assert await fsm.get_state() is None
    assert viewer  # quiet unused warning path


async def test_like_match_notifies_both_and_delivers_intro(
    session, settings, loader, photos_storage, evidence_storage, session_factory, fsm
):
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory)
    bot = FakeBot()
    viewer = await make_user(session, settings, 920011, nickname="آوا")
    other = await make_user(session, settings, 920012, nickname="بهار")
    # The other user already liked the viewer (invisible to the viewer).
    await MatchingService(session, settings).create_like(other, viewer)

    message = FakeMessage(telegram_id=920011)
    await disc.cmd_discover(message, fsm, data)
    assert (await fsm.get_data())["current_target_user_id"] == other

    await disc.discover_like_message(FakeCallback("discover:like_message", message), fsm, data, bot)
    assert (await fsm.get_state()) == Discovery.awaiting_intro.state

    bad = FakeMessage(text="https://example.com/chat", telegram_id=920011)
    await disc.intro_received(bad, fsm, data, bot)
    assert (await fsm.get_state()) == Discovery.awaiting_intro.state  # rejected, still waiting

    good = FakeMessage(text="سلام! خوشحالم که آشنا شدیم.", telegram_id=920011)
    await disc.intro_received(good, fsm, data, bot)
    assert any("تطبیق پیدا شد" in text for text, _ in good.answers)
    # Inline delivery already notified the other user with the intro.
    assert any(chat == 920012 and "خوشحالم" in text for chat, text in bot.sent)


async def test_block_and_report_from_card(
    session, settings, loader, photos_storage, evidence_storage, session_factory, fsm
):
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory)
    viewer = await make_user(session, settings, 920021, nickname="بیننده۲")
    bad_actor = await make_user(session, settings, 920022, nickname="بد")
    spammy = await make_user(session, settings, 920023, nickname="اسپم")

    message = FakeMessage(telegram_id=920021)
    await disc.cmd_discover(message, fsm, data)
    await disc.discover_block(FakeCallback("discover:block", message), fsm, data)
    blocks = (await session.scalars(select(Block))).all()
    assert len(blocks) == 1 and blocks[0].blocked_id in {bad_actor, spammy}

    # The next card is the other candidate; report this one.
    assert (await fsm.get_state()) == Discovery.browsing.state
    await disc.discover_report(FakeCallback("discover:report", message), fsm, data)
    assert (await fsm.get_state()) == Discovery.report_reason.state
    await disc.report_reason_chosen(FakeCallback("report:scam", message), fsm, data)
    reports = (await session.scalars(select(Report))).all()
    assert len(reports) == 1 and reports[0].reason_code == "scam" and reports[0].reporter_id == viewer

    # Blocked user never reappears.
    message2 = FakeMessage(telegram_id=920021)
    await disc.cmd_discover(message2, fsm, data)
    shown_text = " ".join(text for text, _ in message2.answers)
    blocked_nickname = "بد" if blocks[0].blocked_id == bad_actor else "اسپم"
    assert blocked_nickname not in shown_text


async def test_matches_command_lists_match(
    session, settings, loader, photos_storage, evidence_storage, session_factory, fsm
):
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory)
    viewer = await make_user(session, settings, 920031, nickname="الفا")
    other = await make_user(session, settings, 920032, nickname="بهار")
    service = MatchingService(session, settings)
    await service.create_like(viewer, other)
    await service.create_like(other, viewer)
    message = FakeMessage(telegram_id=920031)
    await disc.cmd_matches(message, data)
    assert message.answers
    assert "بهار" in message.answers[0][0]
    assert "آشنایی‌های شما" in message.answers[0][0]


async def test_card_uses_approved_photo_when_available(
    session, settings, loader, photos_storage, evidence_storage, session_factory, fsm
):
    import io

    from PIL import Image

    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory)
    await make_user(session, settings, 920041, nickname="بیننده۳")
    target = await make_user(session, settings, 920042, nickname="عکس‌دار")
    buffer = io.BytesIO()
    Image.new("RGB", (60, 48), (10, 200, 90)).save(buffer, format="JPEG")
    photos = PhotoService(session, settings, photos_storage, evidence_storage)
    photo = await photos.upload_profile_photo(target, buffer.getvalue())
    await photos.decide_profile_photo(photo.id, approve=True)

    message = FakeMessage(telegram_id=920041)
    await disc.cmd_discover(message, fsm, data)
    assert len(message.photo_answers) == 1
    _photo, caption, _kb = message.photo_answers[0]
    assert "عکس‌دار" in caption
