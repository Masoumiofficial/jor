"""Games engine (Phase 4): pair games in matched conversations and the
multiplayer bottle-game room.

Rules enforced here: games start only with everyone's consent (pair
invites / ready flags), bottle rooms hold 2–8 players, skips are always
allowed for the acting player without penalty, and scoring is play-only
(points + badges, never money or betting).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dating_bot.domain.errors import DomainError, ValidationError
from dating_bot.infrastructure.config import Settings
from dating_bot.repositories.discovery import MatchingRepository
from dating_bot.repositories.game_data import GAME_QUESTIONS
from dating_bot.repositories.games import GameRepository
from dating_bot.repositories.models import GameParticipant, GameQuestion, GameRound, GameSession
from dating_bot.repositories.users import UserRepository
from dating_bot.services.safety_service import SafetyScanner
from dating_bot.shared.persian import normalize_text

PAIR_GAME_TYPES = {"bottle", "two_truths", "this_or_that", "compatibility", "emoji_guess"}
ROOM_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no ambiguous 0/O/1/I
MAX_BOTTLE_PLAYERS = 8


@dataclass(frozen=True)
class SessionView:
    session: GameSession
    participants: list[GameParticipant]
    active_participants: list[GameParticipant]
    current_round: GameRound | None

    def participant(self, user_id: str) -> GameParticipant | None:
        return next((p for p in self.participants if p.user_id == user_id), None)


@dataclass(frozen=True)
class RoundAdvanceResult:
    finished_round: GameRound | None
    next_round: GameRound | None
    session_finished: bool = False
    pending: bool = False  # waiting for another player's vote/guess
    answer_text: str | None = None
    correct: bool | None = None
    points: dict[str, int] = field(default_factory=dict)


class GameService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.games = GameRepository(session)
        self.users = UserRepository(session, settings)
        self.matching = MatchingRepository(session)
        self.scanner = SafetyScanner()

    # --- helpers ---------------------------------------------------------------
    async def _require_active_profile(self, user_id: str) -> None:
        user = await self.users.get_user(user_id)
        profile = await self.users.get_profile(user_id)
        if user is None or profile is None or profile.status != "active" or user.state != "active":
            raise DomainError("profile_not_active")

    async def _session_or_raise(self, session_id: str) -> GameSession:
        session = await self.games.get_session(session_id)
        if session is None:
            raise DomainError("game_not_found")
        return session

    async def _participant_or_raise(self, session_id: str, user_id: str, *, active: bool = True) -> GameParticipant:
        participant = await self.games.get_participant(session_id, user_id)
        if participant is None or (active and participant.left_at is not None):
            raise DomainError("game_not_participant")
        return participant

    async def view(self, session_id: str) -> SessionView:
        session = await self._session_or_raise(session_id)
        participants = await self.games.list_participants(session_id)
        active = [p for p in participants if p.left_at is None]
        current = await self.games.get_active_round(session_id) if session.status == "playing" else None
        return SessionView(session=session, participants=participants, active_participants=active, current_round=current)

    async def _random_question(self, kind: str) -> GameQuestion:
        questions = await self.games.list_questions(kind=kind)
        if not questions:
            raise DomainError("game_questions_missing")
        return secrets.choice(questions)

    async def seed_questions(self) -> int:
        added = 0
        for code, category, kind, text, options, answer_index in GAME_QUESTIONS:
            if await self.games.get_question_by_code(code) is None:
                await self.games.add_question(
                    GameQuestion(
                        code=code, category=category, kind=kind, text=text,
                        options=options, answer_index=answer_index, is_active=True,
                    )
                )
                added += 1
        await self.session.commit()
        return added

    # --- creation / joining ---------------------------------------------------------
    async def create_pair_session(self, conversation_id: str, host_id: str, game_type: str) -> SessionView:
        if game_type not in PAIR_GAME_TYPES:
            raise ValidationError("game_type_invalid")
        conversation = await self.matching.get_conversation(conversation_id)
        if conversation is None or host_id not in (conversation.user_a_id, conversation.user_b_id):
            raise DomainError("conversation_not_found")
        if conversation.status != "active":
            raise DomainError("conversation_closed")
        other_id = conversation.user_b_id if conversation.user_a_id == host_id else conversation.user_a_id
        await self._require_active_profile(other_id)
        active = (
            await self.session.scalars(
                select(GameSession).where(
                    GameSession.conversation_id == conversation_id,
                    GameSession.status.in_(["waiting", "playing"]),
                )
            )
        ).first()
        if active is not None:
            raise DomainError("game_session_exists")
        session = await self.games.add_session(
            GameSession(game_type=game_type, status="waiting", host_user_id=host_id, conversation_id=conversation_id)
        )
        await self.games.add_participant(
            GameParticipant(session_id=session.id, user_id=host_id, seat_no=1, is_ready=True)
        )
        await self.games.add_participant(
            GameParticipant(session_id=session.id, user_id=other_id, seat_no=2, is_ready=False)
        )
        await self.session.commit()
        return await self.view(session.id)

    async def create_bottle_room(self, host_id: str) -> SessionView:
        await self._require_active_profile(host_id)
        room_code = ""
        for _attempt in range(20):
            room_code = "".join(secrets.choice(ROOM_ALPHABET) for _ in range(6))
            if await self.games.get_session_by_room_code(room_code) is None:
                break
        else:
            raise DomainError("game_room_unavailable")
        session = await self.games.add_session(
            GameSession(game_type="bottle", status="waiting", host_user_id=host_id, room_code=room_code)
        )
        await self.games.add_participant(
            GameParticipant(session_id=session.id, user_id=host_id, seat_no=1, is_ready=True)
        )
        await self.session.commit()
        return await self.view(session.id)

    async def join_bottle_room(self, room_code: str, user_id: str) -> SessionView:
        await self._require_active_profile(user_id)
        session = await self.games.get_session_by_room_code(normalize_text(room_code or "").upper())
        if session is None or session.game_type != "bottle":
            raise DomainError("game_room_not_found")
        if session.status != "waiting":
            raise DomainError("game_session_exists")
        existing = await self.games.get_participant(session.id, user_id)
        if existing is not None:
            if existing.left_at is not None:
                existing.left_at = None
                existing.is_ready = False
                await self.session.commit()
            return await self.view(session.id)
        active = await self.games.list_participants(session.id, active_only=True)
        if len(active) >= MAX_BOTTLE_PLAYERS:
            raise DomainError("game_room_full")
        seat = await self.games.next_seat_no(session.id)
        await self.games.add_participant(
            GameParticipant(session_id=session.id, user_id=user_id, seat_no=seat, is_ready=False)
        )
        await self.session.commit()
        return await self.view(session.id)

    async def set_ready(self, session_id: str, user_id: str) -> SessionView:
        session = await self._session_or_raise(session_id)
        if session.status != "waiting":
            raise DomainError("game_already_started")
        participant = await self._participant_or_raise(session_id, user_id)
        participant.is_ready = True
        await self.session.commit()
        return await self.view(session_id)

    async def respond_invite(self, session_id: str, user_id: str, *, accept: bool) -> SessionView:
        session = await self._session_or_raise(session_id)
        if session.status != "waiting" or session.conversation_id is None:
            raise DomainError("game_not_found")
        participant = await self._participant_or_raise(session_id, user_id)
        if participant.user_id == session.host_user_id:
            raise DomainError("game_not_participant")
        if not accept:
            session.status = "cancelled"
            session.finished_at = datetime.now(UTC)
            await self.session.commit()
            return await self.view(session_id)
        participant.is_ready = True
        await self._start_locked(session)
        await self.session.commit()
        return await self.view(session_id)

    async def start_session(self, session_id: str, actor_id: str) -> SessionView:
        session = await self._session_or_raise(session_id)
        if actor_id != session.host_user_id:
            raise DomainError("game_not_host")
        if session.status != "waiting":
            raise DomainError("game_already_started")
        await self._start_locked(session)
        await self.session.commit()
        return await self.view(session_id)

    async def _start_locked(self, session: GameSession) -> None:
        active = await self.games.list_participants(session.id, active_only=True)
        if session.game_type == "bottle":
            if len(active) < 2:
                raise DomainError("game_not_enough_players")
        elif len(active) != 2:
            raise DomainError("game_not_enough_players")
        if not active or not all(p.is_ready for p in active):
            raise DomainError("game_not_all_ready")
        session.status = "playing"
        session.started_at = datetime.now(UTC)
        session.current_round_no = 1
        await self._create_round(session, 1)

    # --- rounds ---------------------------------------------------------------------
    async def _create_round(self, session: GameSession, round_no: int) -> GameRound:
        active = await self.games.list_participants(session.id, active_only=True)
        now = datetime.now(UTC)
        game_round = GameRound(session_id=session.id, round_no=round_no, status="active", started_at=now)
        if session.game_type == "bottle":
            game_round.state = {"phase": "spinning"}
        elif session.game_type == "two_truths":
            presenter = active[(round_no - 1) % len(active)]
            question = await self._random_question("two_truths")
            game_round.question_id = question.id
            game_round.current_user_id = presenter.user_id
            game_round.state = {"presenter_id": presenter.user_id, "guessed_by": []}
            game_round.ends_at = now + timedelta(seconds=self.settings.game_round_response_seconds)
        elif session.game_type == "emoji_guess":
            current = active[(round_no - 1) % len(active)]
            question = await self._random_question("emoji_guess")
            game_round.question_id = question.id
            game_round.current_user_id = current.user_id
            game_round.state = {}
            game_round.ends_at = now + timedelta(seconds=self.settings.game_round_response_seconds)
        elif session.game_type == "compatibility":
            questions = await self.games.list_questions(kind="compatibility")
            question = questions[(round_no - 1) % len(questions)] if questions else await self._random_question("compatibility")
            game_round.question_id = question.id
            game_round.state = {"votes": {}}
        else:  # this_or_that
            question = await self._random_question("this_or_that")
            game_round.question_id = question.id
            game_round.state = {"votes": {}}
        await self.games.add_round(game_round)
        session.current_round_no = round_no
        return game_round

    async def _active_round_or_raise(self, session: GameSession) -> GameRound:
        if session.status != "playing":
            raise DomainError("game_not_playing")
        game_round = await self.games.get_active_round(session.id)
        if game_round is None:
            raise DomainError("game_not_playing")
        return game_round

    async def _finish_and_advance(
        self,
        session: GameSession,
        game_round: GameRound,
        *,
        points: dict[str, int] | None = None,
        status: str = "finished",
        outcome: dict | None = None,
        answer_text: str | None = None,
        correct: bool | None = None,
    ) -> RoundAdvanceResult:
        points = points or {}
        participants = await self.games.list_participants(session.id)
        by_user = {p.user_id: p for p in participants}
        for user_id, value in points.items():
            if user_id in by_user:
                by_user[user_id].score += value
        game_round.status = status
        game_round.finished_at = datetime.now(UTC)
        if outcome:
            game_round.state = {**game_round.state, **outcome}
        if session.game_type == "compatibility":
            questions = await self.games.list_questions(kind="compatibility")
            if game_round.round_no >= max(len(questions), 1):
                await self._finish_session_locked(session, "finished")
                return RoundAdvanceResult(
                    finished_round=game_round, next_round=None, session_finished=True,
                    answer_text=answer_text, correct=correct, points=points,
                )
        next_round = await self._create_round(session, game_round.round_no + 1)
        return RoundAdvanceResult(
            finished_round=game_round, next_round=next_round, session_finished=False,
            answer_text=answer_text, correct=correct, points=points,
        )

    async def _finish_session_locked(self, session: GameSession, status: str) -> None:
        session.status = status
        session.finished_at = datetime.now(UTC)
        if status != "finished":
            return
        participants = await self.games.list_participants(session.id)
        for participant in participants:
            await self.games.award_badge(participant.user_id, "first_game")
        if session.game_type == "bottle" and participants:
            top_score = max(p.score for p in participants)
            winners = [p for p in participants if p.score == top_score]
            if top_score > 0 and len(winners) == 1:
                await self.games.award_badge(winners[0].user_id, "bottle_winner")

    # --- bottle actions ------------------------------------------------------------------
    async def bottle_spin(self, session_id: str, actor_id: str) -> SessionView:
        session = await self._session_or_raise(session_id)
        if actor_id != session.host_user_id:
            raise DomainError("game_not_host")
        game_round = await self._active_round_or_raise(session)
        if session.game_type != "bottle" or game_round.state.get("phase") != "spinning":
            raise DomainError("game_phase_invalid")
        active = await self.games.list_participants(session.id, active_only=True)
        chosen = secrets.choice(active)
        game_round.current_user_id = chosen.user_id
        game_round.state = {**game_round.state, "phase": "awaiting_choice"}
        game_round.ends_at = datetime.now(UTC) + timedelta(seconds=self.settings.game_round_choice_seconds)
        await self.session.commit()
        return await self.view(session_id)

    async def bottle_choose(self, session_id: str, user_id: str, choice: str) -> SessionView:
        if choice not in ("truth", "dare"):
            raise ValidationError("game_choice_invalid")
        session = await self._session_or_raise(session_id)
        game_round = await self._active_round_or_raise(session)
        if game_round.current_user_id != user_id or game_round.state.get("phase") != "awaiting_choice":
            raise DomainError("game_not_your_turn")
        question = await self._random_question(choice)
        game_round.question_id = question.id
        game_round.state = {
            **game_round.state,
            "phase": "awaiting_response",
            "choice": choice,
            "prompt": question.text,
            "question_kind": question.kind,
        }
        game_round.ends_at = datetime.now(UTC) + timedelta(seconds=self.settings.game_round_response_seconds)
        await self.session.commit()
        return await self.view(session_id)

    async def submit_truth_answer(
        self, session_id: str, user_id: str, raw_text: str
    ) -> tuple[SessionView, RoundAdvanceResult]:
        session = await self._session_or_raise(session_id)
        game_round = await self._active_round_or_raise(session)
        if game_round.current_user_id != user_id or game_round.state.get("phase") != "awaiting_response":
            raise DomainError("game_not_your_turn")
        if game_round.state.get("question_kind") != "truth":
            raise DomainError("game_phase_invalid")
        text = normalize_text(raw_text or "")
        if not text:
            raise ValidationError("message_empty")
        if len(text) > 1000:
            raise ValidationError("truth_answer_too_long")
        decision = self.scanner.scan(text)
        if decision.blocked:
            error = DomainError("safety_blocked")
            error.codes = decision.codes  # type: ignore[attr-defined]
            raise error
        cipher = await self.users.user_cipher(user_id)
        game_round.answer_enc = cipher.encrypt(text)
        result = await self._finish_and_advance(session, game_round, points={user_id: 10}, answer_text=text)
        await self.session.commit()
        return await self.view(session_id), result

    async def bottle_done(self, session_id: str, user_id: str) -> tuple[SessionView, RoundAdvanceResult]:
        session = await self._session_or_raise(session_id)
        game_round = await self._active_round_or_raise(session)
        if game_round.current_user_id != user_id or game_round.state.get("phase") != "awaiting_response":
            raise DomainError("game_not_your_turn")
        if game_round.state.get("question_kind") != "dare":
            raise DomainError("game_phase_invalid")
        result = await self._finish_and_advance(session, game_round, points={user_id: 10})
        await self.session.commit()
        return await self.view(session_id), result

    # --- pair-game actions -------------------------------------------------------------------
    async def guess_two_truths(
        self, session_id: str, user_id: str, option_index: int
    ) -> tuple[SessionView, RoundAdvanceResult]:
        session = await self._session_or_raise(session_id)
        game_round = await self._active_round_or_raise(session)
        if session.game_type != "two_truths":
            raise DomainError("game_phase_invalid")
        presenter_id = game_round.state.get("presenter_id")
        if user_id == presenter_id:
            raise DomainError("game_not_your_turn")
        await self._participant_or_raise(session_id, user_id)
        guessed_by = list(game_round.state.get("guessed_by") or [])
        if user_id in guessed_by:
            raise DomainError("game_already_voted")
        question = await self.games.get_question(game_round.question_id or "")
        options = (question.options or []) if question else []
        if not (0 <= option_index < len(options)):
            raise ValidationError("game_option_invalid")
        correct = option_index == question.answer_index  # type: ignore[union-attr]
        points = {user_id: 10} if correct else {str(presenter_id): 5}
        outcome = {"guessed_by": [*guessed_by, user_id], "guess_index": option_index, "correct": correct}
        result = await self._finish_and_advance(
            session, game_round, points=points, outcome=outcome, correct=correct
        )
        await self.session.commit()
        return await self.view(session_id), result

    async def answer_emoji(
        self, session_id: str, user_id: str, option_index: int
    ) -> tuple[SessionView, RoundAdvanceResult]:
        session = await self._session_or_raise(session_id)
        game_round = await self._active_round_or_raise(session)
        if session.game_type != "emoji_guess" or game_round.current_user_id != user_id:
            raise DomainError("game_not_your_turn")
        question = await self.games.get_question(game_round.question_id or "")
        options = (question.options or []) if question else []
        if not (0 <= option_index < len(options)):
            raise ValidationError("game_option_invalid")
        correct = option_index == question.answer_index  # type: ignore[union-attr]
        result = await self._finish_and_advance(
            session, game_round, points={user_id: 10} if correct else {},
            outcome={"guess_index": option_index}, correct=correct,
        )
        await self.session.commit()
        return await self.view(session_id), result

    async def vote_game(
        self, session_id: str, user_id: str, option_index: int
    ) -> tuple[SessionView, RoundAdvanceResult]:
        session = await self._session_or_raise(session_id)
        game_round = await self._active_round_or_raise(session)
        if session.game_type not in ("this_or_that", "compatibility"):
            raise DomainError("game_phase_invalid")
        await self._participant_or_raise(session_id, user_id)
        question = await self.games.get_question(game_round.question_id or "")
        options = (question.options or []) if question else []
        if not (0 <= option_index < len(options)):
            raise ValidationError("game_option_invalid")
        votes: dict[str, int] = dict(game_round.state.get("votes") or {})
        if user_id in votes:
            raise DomainError("game_already_voted")
        votes[user_id] = option_index
        game_round.state = {**game_round.state, "votes": votes}
        active = await self.games.list_participants(session.id, active_only=True)
        if set(votes) != {p.user_id for p in active}:
            await self.session.commit()
            return await self.view(session_id), RoundAdvanceResult(
                finished_round=None, next_round=game_round, pending=True
            )
        points: dict[str, int] = {}
        if session.game_type == "this_or_that" and len(set(votes.values())) == 1:
            points = {p.user_id: 5 for p in active}
        result = await self._finish_and_advance(
            session, game_round, points=points, outcome={"votes": votes, "reveal": True}
        )
        await self.session.commit()
        return await self.view(session_id), result

    # --- skip / leave / finish / expiry -------------------------------------------------------
    async def skip_round(
        self, session_id: str, user_id: str
    ) -> tuple[SessionView, RoundAdvanceResult]:
        session = await self._session_or_raise(session_id)
        game_round = await self._active_round_or_raise(session)
        await self._participant_or_raise(session_id, user_id)
        game_type = session.game_type
        if game_type == "bottle":
            if game_round.current_user_id != user_id:
                raise DomainError("game_not_your_turn")
        elif game_type == "two_truths":
            if game_round.state.get("presenter_id") != user_id:
                raise DomainError("game_not_your_turn")
        elif game_type == "emoji_guess" and game_round.current_user_id != user_id:
            raise DomainError("game_not_your_turn")
        result = await self._finish_and_advance(session, game_round, status="skipped")
        await self.session.commit()
        return await self.view(session_id), result

    async def leave_session(self, session_id: str, user_id: str) -> SessionView:
        session = await self._session_or_raise(session_id)
        participant = await self._participant_or_raise(session_id, user_id)
        participant.left_at = datetime.now(UTC)
        participant.is_ready = False
        active = await self.games.list_participants(session.id, active_only=True)
        if session.status == "waiting":
            if session.conversation_id is not None or not active:
                await self._finish_session_locked(session, "cancelled")
            elif session.host_user_id == user_id:
                session.host_user_id = active[0].user_id
        elif session.status == "playing":
            if len(active) < 2:
                await self._finish_session_locked(
                    session, "finished" if session.game_type == "bottle" else "cancelled"
                )
            else:
                game_round = await self.games.get_active_round(session.id)
                if game_round is not None and game_round.current_user_id == user_id or (
                    game_round is not None
                    and session.game_type in ("this_or_that", "compatibility")
                    and game_round.state.get("presenter_id") == user_id
                ):
                    await self._finish_and_advance(session, game_round, status="skipped")
        await self.session.commit()
        return await self.view(session_id)

    async def finish_session(self, session_id: str, actor_id: str) -> SessionView:
        session = await self._session_or_raise(session_id)
        await self._participant_or_raise(session_id, actor_id)
        if session.room_code and actor_id != session.host_user_id:
            raise DomainError("game_not_host")
        if session.status in ("waiting", "playing"):
            await self._finish_session_locked(session, "finished")
            await self.session.commit()
        return await self.view(session_id)

    async def expire_rounds(self, now: datetime | None = None, *, limit: int = 50) -> list[str]:
        moment = now or datetime.now(UTC)
        expired = await self.games.list_expired_rounds(moment)
        affected: list[str] = []
        for game_round in expired[:limit]:
            session = await self.games.get_session(game_round.session_id)
            if session is None or session.status != "playing":
                continue
            await self._finish_and_advance(session, game_round, status="skipped")
            affected.append(session.id)
        if affected:
            await self.session.commit()
        return affected

    async def compatibility_percent(self, session_id: str) -> int | None:
        rounds = await self.games.list_rounds(session_id)
        finished = [r for r in rounds if r.status in ("finished", "skipped")]
        if not finished:
            return None
        agreed = 0
        for game_round in finished:
            votes = list((game_round.state or {}).get("votes", {}).values())
            if votes and len(set(votes)) == 1:
                agreed += 1
        return round(agreed / len(finished) * 100)
