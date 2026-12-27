"""Chat + games handler flows with simulated Telegram objects (Phase 4)."""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message as TgMessage
from PIL import Image
from sqlalchemy import select

from dating_bot.interfaces.telegram.handlers import chat as chat_h
from dating_bot.interfaces.telegram.handlers import games as games_h
from dating_bot.interfaces.telegram.states import Chat, Game
from dating_bot.repositories.models import AppUser, ContactExchange
from dating_bot.services.game_service import GameService
from dating_bot.services.matching_service import MatchingService
from tests.integration.test_discovery_service import make_user


class FakeMessage(TgMessage):
    def __init__(self, text: str | None = None, telegram_id: int = 950001):
        object.__setattr__(self, "from_user", SimpleNamespace(id=telegram_id))
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "photo", None)
        object.__setattr__(self, "sticker", None)
        object.__setattr__(self, "voice", None)
        object.__setattr__(self, "answers", [])
        object.__setattr__(self, "photo_answers", [])

    async def answer(self, text, reply_markup=None, **kwargs):
        self.answers.append((text, reply_markup))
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
    def __init__(self, voice_bytes: bytes = b"OggS" + b"\x00" * 32):
        self.sent: list[tuple[int, str]] = []
        self.stickers: list[tuple[int, str]] = []
        self.voices: list[tuple[int, bytes]] = []
        self.photos: list[dict] = []
        self._voice_bytes = voice_bytes

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text))
        return SimpleNamespace(message_id=777)

    async def send_sticker(self, chat_id, sticker=None, **kwargs):
        self.stickers.append((chat_id, str(sticker)))
        return SimpleNamespace(message_id=778)

    async def send_voice(self, chat_id, voice=None, **kwargs):
        data = voice.data if hasattr(voice, "data") else b""
        self.voices.append((chat_id, data))
        return SimpleNamespace(message_id=779)

    async def send_photo(self, chat_id, photo=None, **kwargs):
        self.photos.append({"chat_id": chat_id, "photo": photo, **kwargs})
        return SimpleNamespace(message_id=780)

    async def download(self, file_id):
        return io.BytesIO(self._voice_bytes)


@pytest.fixture()
def fsm() -> FSMContext:
    storage = MemoryStorage()
    key = StorageKey(bot_id=0, chat_id=950001, user_id=950001)
    return FSMContext(storage=storage, key=key)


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


@pytest.fixture()
def media_storage(settings):
    from dating_bot.infrastructure.storage import LocalObjectStorage

    return LocalObjectStorage(settings.local_storage_path + "/media")


async def _matched_pair(session, settings, base: int):
    a = await make_user(session, settings, base, nickname="چترباز")
    b = await make_user(session, settings, base + 1, nickname="هم‌صحبت")
    matching = MatchingService(session, settings)
    await matching.create_like(a, b)
    result = await matching.create_like(b, a)
    assert result.conversation is not None
    return a, b, result.conversation.id


def _jpeg(color=(90, 140, 200)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (100, 80), color).save(buffer, format="JPEG")
    return buffer.getvalue()


async def test_chat_open_text_and_safety_relay(
    session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage, fsm
):
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage)
    a, b, conversation_id = await _matched_pair(session, settings, 950001)
    bot = FakeBot()

    opener = FakeMessage(telegram_id=950001)
    await chat_h.chat_open(FakeCallback(f"chat:open:{conversation_id}", opener), fsm, data)
    assert (await fsm.get_state()) == Chat.in_chat.state
    assert any("گفتگو" in text for text, _ in opener.answers)

    hello = FakeMessage(text="سلام، خوبی؟", telegram_id=950001)
    await chat_h.text_relay(hello, fsm, data, bot)
    assert (950002, "سلام، خوبی؟") in bot.sent

    blocked = FakeMessage(text="https://example.com فرار کن", telegram_id=950001)
    bot.sent.clear()
    await chat_h.text_relay(blocked, fsm, data, bot)
    assert bot.sent == []
    assert any("این پیام ارسال نشد" in text for text, _ in blocked.answers)
    assert a and b


async def test_sticker_and_voice_relays(
    session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage, fsm
):
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage)
    _a, _b, conversation_id = await _matched_pair(session, settings, 950011)
    bot = FakeBot()

    opener = FakeMessage(telegram_id=950011)
    await chat_h.chat_open(FakeCallback(f"chat:open:{conversation_id}", opener), fsm, data)

    sticker_msg = FakeMessage(telegram_id=950011)
    object.__setattr__(sticker_msg, "sticker", SimpleNamespace(file_id="CAACAgIAAxkBAAEFA", emoji="🙂"))
    await chat_h.sticker_relay(sticker_msg, fsm, data, bot)
    assert bot.stickers == [(950012, "CAACAgIAAxkBAAEFA")]

    voice_msg = FakeMessage(telegram_id=950011)
    object.__setattr__(voice_msg, "voice", SimpleNamespace(file_id="voicefile12345", duration=2))
    await chat_h.voice_relay(voice_msg, fsm, data, bot)
    assert bot.voices and bot.voices[0][0] == 950012


async def test_photo_consent_flow_via_handlers(
    session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage, fsm
):
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage)
    a, _b, conversation_id = await _matched_pair(session, settings, 950021)
    user = await session.get(AppUser, a)
    assert user is not None
    user.created_at = datetime.now(UTC) - timedelta(days=30)
    await session.commit()

    bot = FakeBot(voice_bytes=_jpeg())
    opener = FakeMessage(telegram_id=950021)
    await chat_h.chat_open(FakeCallback(f"chat:open:{conversation_id}", opener), fsm, data)

    photo_msg = FakeMessage(telegram_id=950021)
    object.__setattr__(photo_msg, "photo", [SimpleNamespace(file_id="photofile12345")])
    await chat_h.photo_relay(photo_msg, fsm, data, bot)
    assert any("منتظر اجازه" in text for text, _ in photo_msg.answers)
    assert bot.photos and bot.photos[0]["chat_id"] == 950022
    assert bot.photos[0].get("protect_content") is True

    from dating_bot.repositories.models import Message as DbMessage

    stored = (await session.scalars(select(DbMessage).order_by(DbMessage.created_at.desc()))).first()
    assert stored is not None and stored.content_type == "photo"
    accept_cb = FakeCallback(f"photo:accept:{stored.id}", FakeMessage(telegram_id=950022))
    await chat_h.photo_accept(accept_cb, data, bot)
    # Original (unblurred) photo delivered to the receiver.
    assert len(bot.photos) == 2 and bot.photos[1]["chat_id"] == 950022


async def test_contact_exchange_via_handlers(
    session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage, fsm
):
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage)
    _a, _b, conversation_id = await _matched_pair(session, settings, 950031)
    bot = FakeBot()

    opener = FakeMessage(telegram_id=950031)
    await chat_h.chat_open(FakeCallback(f"chat:open:{conversation_id}", opener), fsm, data)
    await chat_h.chat_contact(FakeCallback("chat:contact", opener), fsm, data)
    assert (await fsm.get_state()) == Chat.awaiting_contact.state

    value_msg = FakeMessage(text="@my_hidden_name", telegram_id=950031)
    await chat_h.contact_value_received(value_msg, fsm, data, bot)
    assert any("درخواست تبادل آیدی ارسال شد" in text for text, _ in value_msg.answers)
    assert any(chat == 950032 for chat, _text in bot.sent)

    exchange = (await session.scalars(select(ContactExchange))).first()
    assert exchange is not None
    accept_cb = FakeCallback(f"contact:accept:{exchange.id}", FakeMessage(telegram_id=950032))
    await chat_h.contact_accept(accept_cb, data, bot)
    assert any("@my_hidden_name" in str(text) for text, _alert in accept_cb.answer_calls)


async def test_pair_game_invite_and_votes_via_handlers(
    session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage, fsm
):
    data = _data(session, settings, loader, photos_storage, evidence_storage, session_factory, media_storage)
    a, b, conversation_id = await _matched_pair(session, settings, 950041)
    bot = FakeBot()
    await GameService(session, settings).seed_questions()

    opener = FakeMessage(telegram_id=950041)
    await chat_h.chat_open(FakeCallback(f"chat:open:{conversation_id}", opener), fsm, data)

    invite_msg = FakeMessage(telegram_id=950041)
    await games_h.game_new(FakeCallback("game:new:this_or_that", invite_msg), fsm, data, bot)
    assert any(chat == 950042 and "دعوت بازی" in text for chat, text in bot.sent) or any(
        "منتظر" in text for text, _ in invite_msg.answers
    )

    from dating_bot.repositories.models import GameSession

    game_session = (await session.scalars(select(GameSession))).first()
    assert game_session is not None

    guest_msg = FakeMessage(telegram_id=950042)
    await games_h.game_invite_accept(
        FakeCallback(f"game:invite_accept:{game_session.id}", guest_msg), fsm, data, bot
    )
    assert (await fsm.get_state()) == Game.in_game.state

    host_vote = FakeMessage(telegram_id=950041)
    await games_h.game_option(FakeCallback(f"game:opt:{game_session.id}:0", host_vote), fsm, data, bot)
    assert any("ثبت شد" in text for text, _ in host_vote.answers)

    guest_vote = FakeMessage(telegram_id=950042)
    await games_h.game_option(FakeCallback(f"game:opt:{game_session.id}:0", guest_vote), fsm, data, bot)
    service = GameService(session, settings)
    view = await service.view(game_session.id)
    assert view.participant(a) is not None and view.participant(a).score == 5  # type: ignore[union-attr]
    assert view.participant(b) is not None and view.participant(b).score == 5  # type: ignore[union-attr]
