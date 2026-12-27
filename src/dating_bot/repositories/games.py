"""Games repository: question bank, sessions, participants, rounds, badges."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dating_bot.repositories.models import (
    GameParticipant,
    GameQuestion,
    GameRound,
    GameSession,
    UserBadge,
)


class GameRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # --- question bank ---------------------------------------------------------
    async def add_question(self, question: GameQuestion) -> GameQuestion:
        self.session.add(question)
        await self.session.flush()
        return question

    async def get_question_by_code(self, code: str) -> GameQuestion | None:
        result = await self.session.scalars(select(GameQuestion).where(GameQuestion.code == code))
        return result.first()

    async def list_questions(
        self, *, kind: str | None = None, category: str | None = None
    ) -> list[GameQuestion]:
        query = select(GameQuestion).where(GameQuestion.is_active.is_(True))
        if kind:
            query = query.where(GameQuestion.kind == kind)
        if category:
            query = query.where(GameQuestion.category == category)
        result = await self.session.scalars(query.order_by(GameQuestion.code))
        return list(result.all())

    async def get_question(self, question_id: str) -> GameQuestion | None:
        return await self.session.get(GameQuestion, question_id)

    # --- sessions --------------------------------------------------------------
    async def add_session(self, session: GameSession) -> GameSession:
        self.session.add(session)
        await self.session.flush()
        return session

    async def get_session(self, session_id: str) -> GameSession | None:
        return await self.session.get(GameSession, session_id)

    async def get_session_by_room_code(self, room_code: str) -> GameSession | None:
        result = await self.session.scalars(
            select(GameSession).where(GameSession.room_code == room_code.upper())
        )
        return result.first()

    async def list_active_sessions_for_user(self, user_id: str) -> list[GameSession]:
        result = await self.session.scalars(
            select(GameSession)
            .join(GameParticipant, GameParticipant.session_id == GameSession.id)
            .where(
                GameParticipant.user_id == user_id,
                GameParticipant.left_at.is_(None),
                GameSession.status.in_(["waiting", "playing"]),
            )
            .order_by(GameSession.created_at.desc())
        )
        return list(result.all())

    # --- participants ------------------------------------------------------------
    async def add_participant(self, participant: GameParticipant) -> GameParticipant:
        self.session.add(participant)
        await self.session.flush()
        return participant

    async def get_participant(self, session_id: str, user_id: str) -> GameParticipant | None:
        result = await self.session.scalars(
            select(GameParticipant).where(
                GameParticipant.session_id == session_id, GameParticipant.user_id == user_id
            )
        )
        return result.first()

    async def list_participants(self, session_id: str, *, active_only: bool = False) -> list[GameParticipant]:
        query = (
            select(GameParticipant)
            .where(GameParticipant.session_id == session_id)
            .order_by(GameParticipant.seat_no)
        )
        if active_only:
            query = query.where(GameParticipant.left_at.is_(None))
        result = await self.session.scalars(query)
        return list(result.all())

    async def next_seat_no(self, session_id: str) -> int:
        current = await self.session.scalar(
            select(func.max(GameParticipant.seat_no)).where(GameParticipant.session_id == session_id)
        )
        return int(current or 0) + 1

    # --- rounds ---------------------------------------------------------------------
    async def add_round(self, game_round: GameRound) -> GameRound:
        self.session.add(game_round)
        await self.session.flush()
        return game_round

    async def get_round(self, session_id: str, round_no: int) -> GameRound | None:
        result = await self.session.scalars(
            select(GameRound).where(
                GameRound.session_id == session_id, GameRound.round_no == round_no
            )
        )
        return result.first()

    async def get_active_round(self, session_id: str) -> GameRound | None:
        result = await self.session.scalars(
            select(GameRound).where(
                GameRound.session_id == session_id, GameRound.status == "active"
            )
        )
        return result.first()

    async def list_rounds(self, session_id: str) -> list[GameRound]:
        result = await self.session.scalars(
            select(GameRound)
            .where(GameRound.session_id == session_id)
            .order_by(GameRound.round_no)
        )
        return list(result.all())

    async def list_expired_rounds(self, now) -> list[GameRound]:
        result = await self.session.scalars(
            select(GameRound)
            .join(GameSession, GameSession.id == GameRound.session_id)
            .where(
                GameRound.status == "active",
                GameRound.ends_at.is_not(None),
                GameRound.ends_at < now,
                GameSession.status == "playing",
            )
            .order_by(GameRound.ends_at)
        )
        return list(result.all())

    # --- badges ----------------------------------------------------------------------
    async def award_badge(self, user_id: str, badge_code: str) -> bool:
        existing = await self.session.scalars(
            select(UserBadge).where(UserBadge.user_id == user_id, UserBadge.badge_code == badge_code)
        )
        if existing.first() is not None:
            return False
        self.session.add(UserBadge(user_id=user_id, badge_code=badge_code))
        await self.session.flush()
        return True

    async def list_badges(self, user_id: str) -> list[str]:
        result = await self.session.scalars(
            select(UserBadge.badge_code)
            .where(UserBadge.user_id == user_id)
            .order_by(UserBadge.awarded_at)
        )
        return list(result.all())
