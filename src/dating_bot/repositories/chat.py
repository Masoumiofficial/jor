"""Chat repository: relayed messages, deliveries, contact exchanges."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from dating_bot.repositories.models import (
    ContactExchange,
    Conversation,
    Message,
    MessageDelivery,
)


class ChatRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_message(self, message_id: str) -> Message | None:
        return await self.session.get(Message, message_id)

    async def next_seq_no(self, conversation_id: str) -> int:
        current = await self.session.scalar(
            select(func.max(Message.seq_no)).where(Message.conversation_id == conversation_id)
        )
        return int(current or 0) + 1

    async def add_message(self, message: Message) -> Message:
        self.session.add(message)
        await self.session.flush()
        return message

    async def list_messages(self, conversation_id: str, *, limit: int = 50) -> list[Message]:
        """Latest messages first (callers reverse for chronological order)."""
        result = await self.session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.seq_no.desc())
            .limit(limit)
        )
        return list(result.all())

    async def count_messages_since(self, conversation_id: str, sender_id: str, since: datetime) -> int:
        total = await self.session.scalar(
            select(func.count())
            .select_from(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.sender_id == sender_id,
                Message.created_at >= since,
            )
        )
        return int(total or 0)

    async def count_recent_hash(self, conversation_id: str, sender_id: str, body_hash: str, since: datetime) -> int:
        total = await self.session.scalar(
            select(func.count())
            .select_from(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.sender_id == sender_id,
                Message.body_hash == body_hash,
                Message.created_at >= since,
            )
        )
        return int(total or 0)

    async def count_warned_since(self, sender_id: str, since: datetime) -> int:
        total = await self.session.scalar(
            select(func.count())
            .select_from(Message)
            .where(
                Message.sender_id == sender_id,
                Message.safety_action == "warned",
                Message.created_at >= since,
            )
        )
        return int(total or 0)

    async def count_blocked_since(self, sender_id: str, since: datetime) -> int:
        total = await self.session.scalar(
            select(func.count())
            .select_from(Message)
            .where(
                Message.sender_id == sender_id,
                Message.safety_action == "blocked",
                Message.created_at >= since,
            )
        )
        return int(total or 0)

    async def has_delivered_photo(self, sender_id: str) -> bool:
        result = await self.session.scalars(
            select(Message.id).where(
                Message.sender_id == sender_id,
                Message.content_type == "photo",
                Message.status == "delivered",
            )
        )
        return result.first() is not None

    async def rejected_photo_hashes(self) -> list[str]:
        result = await self.session.scalars(
            select(Message.perceptual_hash).where(
                Message.content_type == "photo",
                Message.status == "rejected",
                Message.perceptual_hash.is_not(None),
            )
        )
        return [str(value) for value in result.all() if value]

    async def add_delivery(self, delivery: MessageDelivery) -> MessageDelivery:
        self.session.add(delivery)
        await self.session.flush()
        return delivery

    # --- contact exchanges ---------------------------------------------------
    async def add_contact_exchange(self, exchange: ContactExchange) -> ContactExchange:
        self.session.add(exchange)
        await self.session.flush()
        return exchange

    async def get_contact_exchange(self, exchange_id: str) -> ContactExchange | None:
        return await self.session.get(ContactExchange, exchange_id)

    async def get_pending_exchange(self, conversation_id: str) -> ContactExchange | None:
        result = await self.session.scalars(
            select(ContactExchange)
            .where(
                ContactExchange.conversation_id == conversation_id,
                ContactExchange.status == "pending",
            )
            .order_by(ContactExchange.created_at.desc())
        )
        return result.first()

    async def expire_pending_exchanges(self, now: datetime) -> int:
        result = await self.session.execute(
            update(ContactExchange)
            .where(ContactExchange.status == "pending", ContactExchange.expires_at < now)
            .values(status="expired")
        )
        await self.session.flush()
        return int(result.rowcount or 0)

    # --- lifecycle / retention ---------------------------------------------------
    async def close_idle_conversations(self, cutoff: datetime) -> int:
        result = await self.session.execute(
            update(Conversation)
            .where(Conversation.status == "active", Conversation.last_activity_at < cutoff)
            .values(status="closed", closed_at=datetime.now(UTC))
        )
        await self.session.flush()
        return int(result.rowcount or 0)

    async def list_messages_for_purge(self, closed_before: datetime, *, limit: int = 100) -> list[Message]:
        result = await self.session.scalars(
            select(Message)
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(
                Conversation.closed_at.is_not(None),
                Conversation.closed_at <= closed_before,
                Message.status != "purged",
            )
            .order_by(Message.created_at)
            .limit(limit)
        )
        return list(result.all())

    async def delete_user_messages_ephemeral(self, user_id: str) -> list[str]:
        """Helper for account deletion (Phase 2 tree already covers rows via
        cascade in production; this returns storage keys on any dialect)."""
        result = await self.session.scalars(
            select(Message).where(Message.sender_id == user_id)
        )
        keys: list[str] = []
        for message in result.all():
            if message.object_key:
                keys.append(message.object_key)
            if message.blur_object_key:
                keys.append(message.blur_object_key)
        await self.session.execute(delete(Message).where(Message.sender_id == user_id))
        await self.session.flush()
        return keys
