import pytest
from sqlalchemy import func, select

from dating_bot.domain.errors import DomainError, ValidationError
from dating_bot.interfaces.telegram.notifications import deliver_pending_outbox
from dating_bot.repositories.models import Block, Conversation, OutboxEvent, Report
from dating_bot.services.matching_service import MatchingService, ReportService
from tests.integration.test_discovery_service import make_user


async def _pair(session, settings):
    a = await make_user(session, settings, 910001, nickname="آوا")
    b = await make_user(session, settings, 910002, nickname="بهار")
    return a, b


async def _count(session, model) -> int:
    return int((await session.scalar(select(func.count()).select_from(model))) or 0)


async def test_one_sided_like_is_invisible_and_creates_nothing(session, settings):
    a, b = await _pair(session, settings)
    service = MatchingService(session, settings)
    result = await service.create_like(a, b)
    assert result.match_created is False
    assert result.conversation is None
    assert await service.list_conversations(b) == []
    assert await _count(session, Conversation) == 0
    assert await _count(session, OutboxEvent) == 0
    like = await service.matching.get_like(a, b)
    assert like is not None and like.kind == "like"


async def test_mutual_like_creates_one_conversation_and_outbox(session, settings):
    a, b = await _pair(session, settings)
    service = MatchingService(session, settings)
    await service.create_like(a, b)
    result = await service.create_like(b, a)
    assert result.match_created is True
    assert result.conversation is not None
    assert (result.conversation.user_a_id, result.conversation.user_b_id) == tuple(sorted((a, b)))
    assert result.conversation.status == "active"

    events = (await session.scalars(select(OutboxEvent).order_by(OutboxEvent.created_at))).all()
    assert len(events) == 2
    assert {e.recipient_user_id for e in events} == {a, b}
    assert all(e.payload["intro_like_id"] is None for e in events)

    # Duplicate likes are idempotent: no second conversation, no new events.
    again = await service.create_like(a, b)
    assert again.match_created is False
    assert again.like.id != result.like.id  # the b->a like vs a->b like
    assert await _count(session, Conversation) == 1
    assert await _count(session, OutboxEvent) == 2
    assert [c.id for c in await service.list_conversations(a)] == [result.conversation.id]


async def test_intro_message_is_encrypted_and_delivered_only_on_match(session, settings, session_factory):
    a, b = await _pair(session, settings)
    service = MatchingService(session, settings)
    intro = "سلام! خوشحالم که اینجا آشنا شدیم."
    await service.create_like(a, b, kind="like_with_message", intro_message=intro)
    like = await service.matching.get_like(a, b)
    assert like is not None and like.intro_message_enc
    assert intro not in like.intro_message_enc
    assert await _count(session, OutboxEvent) == 0  # nothing delivered before a match

    await service.create_like(b, a)

    class FakeBot:
        def __init__(self):
            self.sent: list[tuple[int, str]] = []

        async def send_message(self, chat_id, text, **kwargs):
            self.sent.append((chat_id, text))

    bot = FakeBot()
    delivered = await deliver_pending_outbox(settings, session_factory, bot, limit=10)
    assert delivered == 2
    by_chat = dict(bot.sent)
    assert intro in by_chat[910002]  # only the matched counterpart receives it
    assert intro not in by_chat[910001]
    assert "آوا" in by_chat[910002]

    # Everything is marked sent; a second delivery pass sends nothing.
    assert await deliver_pending_outbox(settings, session_factory, bot, limit=10) == 0


async def test_self_like_and_unavailable_target_rejected(session, settings):
    a, b = await _pair(session, settings)
    service = MatchingService(session, settings)
    with pytest.raises(ValidationError):
        await service.create_like(a, a)
    registration = service.users
    assert registration is not None
    from dating_bot.services.registration_service import RegistrationService

    await RegistrationService(session, settings).set_profile_hidden(b, True)
    with pytest.raises(ValidationError) as excinfo:
        await service.create_like(a, b)
    assert excinfo.value.code == "target_unavailable"


async def test_block_closes_conversation_and_stops_interaction(session, settings):
    a, b = await _pair(session, settings)
    service = MatchingService(session, settings)
    await service.create_like(a, b)
    matched = await service.create_like(b, a)
    assert matched.conversation is not None

    same = await service.block_user(a, b)
    again = await service.block_user(a, b)
    assert same.id == again.id
    assert await _count(session, Block) == 1

    conversation = await service.matching.get_conversation(matched.conversation.id)
    assert conversation is not None and conversation.status == "blocked" and conversation.closed_at is not None
    assert await service.list_conversations(a) == []
    with pytest.raises(DomainError) as excinfo:
        await service.create_like(a, b)
    assert excinfo.value.code == "blocked_interaction"


async def test_report_record_encrypts_details(session, settings):
    a, b = await _pair(session, settings)
    reports = ReportService(session, settings)
    report = await reports.create_report(a, b, "scam", details="شماره کارت فرستاد")
    assert report.status == "new" and report.reason_code == "scam"
    assert report.details_enc and "شماره کارت" not in report.details_enc
    cipher = await reports.users.user_cipher(a)
    assert cipher.decrypt(report.details_enc) == "شماره کارت فرستاد"
    rows = (await session.scalars(select(Report))).all()
    assert len(rows) == 1
    with pytest.raises(ValidationError):
        await reports.create_report(a, b, "not-a-reason")
