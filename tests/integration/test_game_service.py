"""GameService behaviour (Phase 4): consent, turns, scoring, expiry."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from dating_bot.domain.errors import DomainError
from dating_bot.repositories.models import AppUser, GameRound
from dating_bot.services.game_service import GameService
from dating_bot.services.matching_service import MatchingService
from tests.integration.test_discovery_service import make_user


async def _matched_pair(session, settings, base: int):
    a = await make_user(session, settings, base, nickname="بازیکن۱")
    b = await make_user(session, settings, base + 1, nickname="بازیکن۲")
    matching = MatchingService(session, settings)
    await matching.create_like(a, b)
    result = await matching.create_like(b, a)
    assert result.conversation is not None
    return a, b, result.conversation.id


async def _seeded(session, settings) -> GameService:
    service = GameService(session, settings)
    await service.seed_questions()
    return service


async def test_pair_invite_requires_consent_then_votes_score(session, settings):
    a, b, conversation_id = await _matched_pair(session, settings, 940001)
    service = await _seeded(session, settings)
    view = await service.create_pair_session(conversation_id, a, "this_or_that")
    assert view.session.status == "waiting"
    host = view.participant(a)
    other = view.participant(b)
    assert host is not None and host.is_ready is True
    assert other is not None and other.is_ready is False

    view = await service.respond_invite(view.session.id, b, accept=True)
    assert view.session.status == "playing"
    assert view.current_round is not None

    view, first = await service.vote_game(view.session.id, a, 0)
    assert first.pending is True
    view, second = await service.vote_game(view.session.id, b, 0)
    assert second.pending is False
    assert second.points == {a: 5, b: 5}
    assert view.participant(a).score == 5  # type: ignore[union-attr]


async def test_pair_invite_decline_cancels(session, settings):
    a, b, conversation_id = await _matched_pair(session, settings, 940011)
    service = await _seeded(session, settings)
    view = await service.create_pair_session(conversation_id, a, "emoji_guess")
    view = await service.respond_invite(view.session.id, b, accept=False)
    assert view.session.status == "cancelled"


async def test_two_truths_correct_guess_scores(session, settings):
    a, b, conversation_id = await _matched_pair(session, settings, 940021)
    service = await _seeded(session, settings)
    view = await service.create_pair_session(conversation_id, a, "two_truths")
    view = await service.respond_invite(view.session.id, b, accept=True)
    game_round = view.current_round
    assert game_round is not None
    presenter = game_round.state["presenter_id"]
    guesser = b if presenter == a else a
    question = await service.games.get_question(game_round.question_id or "")
    assert question is not None and question.answer_index is not None
    view, result = await service.guess_two_truths(view.session.id, guesser, question.answer_index)
    assert result.correct is True
    assert result.points == {guesser: 10}
    assert view.participant(guesser).score == 10  # type: ignore[union-attr]


async def test_emoji_guess_skip_and_correct(session, settings):
    a, b, conversation_id = await _matched_pair(session, settings, 940031)
    service = await _seeded(session, settings)
    view = await service.create_pair_session(conversation_id, a, "emoji_guess")
    view = await service.respond_invite(view.session.id, b, accept=True)
    round1 = view.current_round
    assert round1 is not None
    current = round1.current_user_id
    question = await service.games.get_question(round1.question_id or "")
    assert question is not None and question.answer_index is not None and current is not None

    view, skipped = await service.skip_round(view.session.id, current)
    assert skipped.finished_round is not None and skipped.finished_round.status == "skipped"
    assert view.participant(current).score == 0  # type: ignore[union-attr]

    round2 = view.current_round
    assert round2 is not None and round2.current_user_id is not None
    q2 = await service.games.get_question(round2.question_id or "")
    assert q2 is not None and q2.answer_index is not None
    view, result = await service.answer_emoji(view.session.id, round2.current_user_id, q2.answer_index)
    assert result.correct is True
    assert view.participant(round2.current_user_id).score == 10  # type: ignore[union-attr]


async def test_compatibility_finishes_with_badge_and_percent(session, settings):
    a, b, conversation_id = await _matched_pair(session, settings, 940041)
    service = await _seeded(session, settings)
    view = await service.create_pair_session(conversation_id, a, "compatibility")
    view = await service.respond_invite(view.session.id, b, accept=True)
    for _round in range(5):
        await service.vote_game(view.session.id, a, 0)
        view, result = await service.vote_game(view.session.id, b, 0)
    assert result.session_finished is True
    assert view.session.status == "finished"
    assert await service.compatibility_percent(view.session.id) == 100
    assert "first_game" in await service.games.list_badges(a)
    assert "first_game" in await service.games.list_badges(b)


async def test_bottle_room_spin_truth_and_dare(session, settings):
    host, guest, _conv = await _matched_pair(session, settings, 940051)
    service = await _seeded(session, settings)
    room = await service.create_bottle_room(host)
    assert room.session.room_code and len(room.session.room_code) == 6
    room = await service.join_bottle_room(room.session.room_code, guest)
    room = await service.set_ready(room.session.id, guest)
    with pytest.raises(DomainError) as exc:
        await service.bottle_spin(room.session.id, host)
    assert exc.value.code == "game_not_playing"
    room = await service.start_session(room.session.id, host)
    assert room.current_round is not None and room.current_round.state.get("phase") == "spinning"

    with pytest.raises(DomainError) as exc:
        await service.bottle_spin(room.session.id, guest)
    assert exc.value.code == "game_not_host"

    room = await service.bottle_spin(room.session.id, host)
    assert room.current_round is not None
    chosen = room.current_round.current_user_id
    assert chosen in {host, guest}

    room = await service.bottle_choose(room.session.id, chosen, "truth")
    assert room.current_round is not None
    assert room.current_round.state.get("question_kind") == "truth"
    room, result = await service.submit_truth_answer(room.session.id, chosen, "یک خاطره خنده‌دار داشتم")
    assert result.points == {chosen: 10}
    assert result.next_round is not None
    assert result.next_round.state.get("phase") == "spinning"

    # Second round via dare.
    room = await service.bottle_spin(room.session.id, host)
    chosen2 = room.current_round.current_user_id  # type: ignore[union-attr]
    assert chosen2 is not None
    room = await service.bottle_choose(room.session.id, chosen2, "dare")
    room, result = await service.bottle_done(room.session.id, chosen2)
    assert result.points == {chosen2: 10}


async def test_bottle_truth_answer_safety_block(session, settings):
    host, guest, _conv = await _matched_pair(session, settings, 940061)
    service = await _seeded(session, settings)
    room = await service.create_bottle_room(host)
    await service.join_bottle_room(room.session.room_code or "", guest)
    await service.set_ready(room.session.id, guest)
    room = await service.start_session(room.session.id, host)
    for _attempt in range(30):
        room = await service.bottle_spin(room.session.id, host)
        chosen = room.current_round.current_user_id  # type: ignore[union-attr]
        assert chosen is not None
        room = await service.bottle_choose(room.session.id, chosen, "truth")
        with pytest.raises(DomainError) as exc:
            await service.submit_truth_answer(room.session.id, chosen, "https://example.com/x")
        assert exc.value.code == "safety_blocked"
        room, _result = await service.skip_round(room.session.id, chosen)
    assert room.session.status == "playing"


async def test_bottle_room_full_at_eight(session, settings):
    host = await make_user(session, settings, 940071, nickname="میزبان")
    service = await _seeded(session, settings)
    room = await service.create_bottle_room(host)
    code = room.session.room_code or ""
    for i in range(7):
        user_id = await make_user(session, settings, 940072 + i, nickname=f"مهمان{i}")
        await service.join_bottle_room(code, user_id)
    ninth = await make_user(session, settings, 940079, nickname="نهمی")
    with pytest.raises(DomainError) as exc:
        await service.join_bottle_room(code, ninth)
    assert exc.value.code == "game_room_full"


async def test_round_expiry_skips_without_penalty(session, settings):
    a, b, conversation_id = await _matched_pair(session, settings, 940081)
    service = await _seeded(session, settings)
    view = await service.create_pair_session(conversation_id, a, "emoji_guess")
    view = await service.respond_invite(view.session.id, b, accept=True)
    game_round = view.current_round
    assert game_round is not None
    game_round.ends_at = datetime.now(UTC) - timedelta(seconds=1)
    await session.commit()
    affected = await service.expire_rounds()
    assert view.session.id in affected
    rounds = await service.games.list_rounds(view.session.id)
    assert rounds[0].status == "skipped"
    fresh = await service.view(view.session.id)
    assert fresh.session.status == "playing"
    assert all(p.score == 0 for p in fresh.active_participants)


async def test_leave_pair_game_cancels(session, settings):
    a, b, conversation_id = await _matched_pair(session, settings, 940091)
    service = await _seeded(session, settings)
    view = await service.create_pair_session(conversation_id, a, "this_or_that")
    view = await service.respond_invite(view.session.id, b, accept=True)
    view = await service.leave_session(view.session.id, a)
    assert view.session.status == "cancelled"


async def test_inactive_profile_cannot_join_room(session, settings):
    host, _guest, _conv = await _matched_pair(session, settings, 940101)
    service = await _seeded(session, settings)
    room = await service.create_bottle_room(host)
    hidden = await make_user(session, settings, 940199, nickname="پنهان")
    user = await session.get(AppUser, hidden)
    assert user is not None
    profile = await service.users.get_profile(hidden)
    assert profile is not None
    profile.status = "hidden"
    await session.commit()
    with pytest.raises(DomainError) as exc:
        await service.join_bottle_room(room.session.room_code or "", hidden)
    assert exc.value.code == "profile_not_active"


async def test_question_bank_has_no_personal_or_photo_requests(session, settings):
    service = await _seeded(session, settings)
    questions = await service.games.list_questions()
    assert len(questions) >= 40
    banned = ("عکس", "شماره", "آدرس", "ایمیل", "کارت بانکی")
    for question in questions:
        for word in banned:
            assert word not in question.text, f"{question.code} contains {word}"
    kinds = {q.kind for q in questions}
    assert {"truth", "dare", "this_or_that", "emoji_guess", "two_truths", "compatibility"} <= kinds
    rounds = await session.scalars(select(GameRound))
    assert rounds.first() is None
