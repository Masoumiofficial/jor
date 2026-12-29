"""ChatService behaviour (Phase 4): relay, safety, consent, retention."""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta

import pytest
from PIL import Image
from sqlalchemy import func, select

from dating_bot.domain.errors import DomainError
from dating_bot.infrastructure.storage import LocalObjectStorage
from dating_bot.repositories.models import AppUser, Message
from dating_bot.services.chat_service import ChatService
from dating_bot.services.game_service import GameService
from dating_bot.services.matching_service import MatchingService
from dating_bot.services.registration_service import RegistrationService
from tests.integration.test_discovery_service import make_user


def _media(settings) -> LocalObjectStorage:
    return LocalObjectStorage(settings.local_storage_path + "/media")


async def _matched_pair(session, settings, base: int):
    a = await make_user(session, settings, base, nickname="یکطرفه")
    b = await make_user(session, settings, base + 1, nickname="طرفمقابل")
    matching = MatchingService(session, settings)
    await matching.create_like(a, b)
    result = await matching.create_like(b, a)
    assert result.conversation is not None
    return a, b, result.conversation.id


def _jpeg() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (120, 90), (200, 80, 40)).save(buffer, format="JPEG")
    return buffer.getvalue()


async def test_text_relay_is_encrypted_at_rest(session, settings):
    a, b, conversation_id = await _matched_pair(session, settings, 930001)
    service = ChatService(session, settings, _media(settings))
    result = await service.send_text(conversation_id, a, "سلام خوبی؟")
    assert result.delivered is True
    assert result.recipient_id == b
    assert result.relay_text == "سلام خوبی؟"

    stored = await session.get(Message, result.message.id)
    assert stored is not None
    assert stored.body_enc != "سلام خوبی؟"
    cipher = await RegistrationService(session, settings).users.user_cipher(a)
    assert cipher.decrypt(stored.body_enc) == "سلام خوبی؟"
    assert stored.status == "sent"


async def test_link_message_blocked_not_delivered(session, settings):
    a, _b, conversation_id = await _matched_pair(session, settings, 930011)
    service = ChatService(session, settings, _media(settings))
    result = await service.send_text(conversation_id, a, "برو https://example.com/chat")
    assert result.delivered is False
    assert result.relay_text is None
    assert "link" in result.safety.codes
    stored = await session.get(Message, result.message.id)
    assert stored is not None and stored.status == "flagged"


async def test_repeated_warnings_escalate_to_block(session, settings):
    a, _b, conversation_id = await _matched_pair(session, settings, 930021)
    service = ChatService(session, settings, _media(settings))
    results = []
    for i in range(4):
        results.append(await service.send_text(conversation_id, a, f"پول لازم دارم شماره {i}"))
    assert [r.delivered for r in results] == [True, True, True, False]
    assert results[0].safety.action == "warn"
    assert results[-1].safety.action == "block"
    assert "repeated_after_warning" in results[-1].safety.codes


async def test_non_member_and_closed_conversation_rejected(session, settings):
    a, _b, conversation_id = await _matched_pair(session, settings, 930031)
    outsider = await make_user(session, settings, 930099, nickname="بیگانه")
    service = ChatService(session, settings, _media(settings))
    with pytest.raises(DomainError) as exc:
        await service.send_text(conversation_id, outsider, "سلام")
    assert exc.value.code == "conversation_not_found"
    await service.close_conversation(conversation_id, a)
    with pytest.raises(DomainError) as exc:
        await service.send_text(conversation_id, a, "سلام")
    assert exc.value.code == "conversation_closed"


async def test_contact_exchange_reveals_only_on_accept(session, settings):
    a, b, conversation_id = await _matched_pair(session, settings, 930041)
    service = ChatService(session, settings, _media(settings))
    with pytest.raises(DomainError):
        await service.request_contact_exchange(conversation_id, a, "bad!name")
    exchange = await service.request_contact_exchange(conversation_id, a, "@my_secret_name")
    assert exchange.contact_value_enc != "my_secret_name"
    assert exchange.status == "pending"

    # The requester cannot answer their own request.
    with pytest.raises(DomainError):
        await service.respond_contact_exchange(exchange.id, a, accept=True)

    declined = await service.respond_contact_exchange(exchange.id, b, accept=False)
    assert declined.contact_value is None
    assert declined.exchange.status == "declined"

    second = await service.request_contact_exchange(conversation_id, a, "@my_secret_name")
    accepted = await service.respond_contact_exchange(second.id, b, accept=True)
    assert accepted.contact_value == "my_secret_name"


async def test_photo_new_sender_held_for_review_then_consent(session, settings):
    a, b, conversation_id = await _matched_pair(session, settings, 930051)
    service = ChatService(session, settings, _media(settings))
    result = await service.send_photo(conversation_id, a, _jpeg())
    assert result.state == "held_review"
    assert result.blurred_bytes is None
    assert result.message.status == "held_review"

    decided = await service.decide_photo_message(result.message.id, approve=True)
    assert decided.ready_to_deliver is False
    assert decided.message.status == "held_consent"

    accepted = await service.respond_photo_consent(result.message.id, b, accept=True)
    assert accepted.ready_to_deliver is True
    assert accepted.original_bytes is not None
    with Image.open(io.BytesIO(accepted.original_bytes)) as image:
        assert image.format == "JPEG"


async def test_photo_established_sender_blurred_until_consent_and_reject_deletes(session, settings):
    a, b, conversation_id = await _matched_pair(session, settings, 930061)
    user = await session.get(AppUser, a)
    assert user is not None
    user.created_at = datetime.now(UTC) - timedelta(days=30)
    await session.commit()

    media = _media(settings)
    service = ChatService(session, settings, media)
    result = await service.send_photo(conversation_id, a, _jpeg())
    assert result.state == "held_consent"
    assert result.blurred_bytes is not None
    with Image.open(io.BytesIO(result.blurred_bytes)) as image:
        assert image.format == "JPEG"
    object_key = result.message.object_key
    blur_key = result.message.blur_object_key
    assert object_key and blur_key
    assert await media.exists(object_key) and await media.exists(blur_key)

    accepted = await service.respond_photo_consent(result.message.id, b, accept=True)
    assert accepted.ready_to_deliver is True

    second = await service.send_photo(conversation_id, a, _jpeg())
    second_key = second.message.object_key
    rejected = await service.respond_photo_consent(second.message.id, b, accept=False)
    assert rejected.accept is False
    assert rejected.message.status == "rejected"
    assert second_key is not None
    assert not await media.exists(second_key)


async def test_voice_and_sticker_validation_and_relay(session, settings):
    a, b, conversation_id = await _matched_pair(session, settings, 930071)
    media = _media(settings)
    service = ChatService(session, settings, media)
    with pytest.raises(DomainError):
        await service.send_voice(conversation_id, a, b"not audio at all")
    voice = await service.send_voice(conversation_id, a, b"OggS" + b"\x00" * 64, duration_sec=3)
    assert voice.delivered is True
    assert voice.relay_bytes is not None and voice.relay_bytes.startswith(b"OggS")
    stored_bytes = await service.get_media_bytes(voice.message.id, b)
    assert stored_bytes.startswith(b"OggS")

    with pytest.raises(DomainError):
        await service.send_sticker(conversation_id, a, "x", "🙂")
    sticker = await service.send_sticker(conversation_id, a, "CAACAgIAAxkBAAEFA", "🙂")
    assert sticker.relay_file_id == "CAACAgIAAxkBAAEFA"


async def test_rate_limit_blocks_flood(session, settings):
    a, _b, conversation_id = await _matched_pair(session, settings, 930081)
    service = ChatService(session, settings, _media(settings))
    for i in range(settings.chat_rate_limit_per_minute):
        await service.send_text(conversation_id, a, f"پیام شماره {i}")
    with pytest.raises(DomainError) as exc:
        await service.send_text(conversation_id, a, "یکی دیگر")
    assert exc.value.code == "rate_limited"


async def test_close_cancels_games_and_expires_contact(session, settings):
    a, _b, conversation_id = await _matched_pair(session, settings, 930091)
    games = GameService(session, settings)
    view = await games.create_pair_session(conversation_id, a, "this_or_that")
    chat = ChatService(session, settings, _media(settings))
    exchange = await chat.request_contact_exchange(conversation_id, a, "@some_name9")
    await chat.close_conversation(conversation_id, a)
    game_view = await games.view(view.session.id)
    assert game_view.session.status == "cancelled"
    reloaded = await chat.chat.get_contact_exchange(exchange.id)
    assert reloaded is not None and reloaded.status == "expired"


async def test_purge_after_retention_window(session, settings):
    a, _b, conversation_id = await _matched_pair(session, settings, 930101)
    media = _media(settings)
    service = ChatService(session, settings, media)
    voice = await service.send_voice(conversation_id, a, b"OggS" + b"\x01" * 32)
    key = voice.message.object_key
    assert key is not None

    conversation = await service.matching.get_conversation(conversation_id)
    assert conversation is not None
    await service.close_conversation(conversation_id, a)
    conversation.closed_at = datetime.now(UTC) - timedelta(days=31)
    await session.commit()
    purged = await service.purge_ready_messages()
    assert purged >= 1
    stored = await session.get(Message, voice.message.id)
    assert stored is not None and stored.status == "purged" and stored.body_enc is None
    assert not await media.exists(key)


async def test_account_deletion_removes_chat_media(session, settings):
    a, _b, conversation_id = await _matched_pair(session, settings, 930111)
    media = _media(settings)
    service = ChatService(session, settings, media)
    voice = await service.send_voice(conversation_id, a, b"OggS" + b"\x02" * 32)
    key = voice.message.object_key
    assert key is not None
    keys = await RegistrationService(session, settings).delete_account(a)
    assert key in keys
    remaining = await session.scalar(select(func.count()).select_from(Message))
    assert remaining == 0
    assert await media.exists(key)  # caller (handler) unlinks returned keys
    await media.delete(key)
    assert not await media.exists(key)
