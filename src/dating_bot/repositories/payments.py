"""Payments & referrals repository (Phase 6).

All entitlement arithmetic lives here so services stay declarative:
timed grants stack by starting after the current latest end, like
credits are consumed oldest-first, and revocation is a soft timestamp
(so refund/referral claw-back never rewrites history rows).
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from dating_bot.repositories.models import (
    AppUser,
    Entitlement,
    Like,
    Message,
    Profile,
    Referral,
    StarInvoice,
    StarTransaction,
)

REFERRAL_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I
REFERRAL_CODE_LENGTH = 8


def _as_utc(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=UTC) if value is not None and value.tzinfo is None else value


class PaymentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # --- invoices ----------------------------------------------------------
    async def add_invoice(self, invoice: StarInvoice) -> StarInvoice:
        self.session.add(invoice)
        await self.session.flush()
        return invoice

    async def get_invoice(self, invoice_id: str) -> StarInvoice | None:
        return await self.session.get(StarInvoice, invoice_id)

    async def get_invoice_by_payload(self, payload: str) -> StarInvoice | None:
        result = await self.session.scalars(
            select(StarInvoice).where(StarInvoice.payload == payload)
        )
        return result.first()

    async def list_invoices_for_user(self, user_id: str, *, limit: int = 20) -> list[StarInvoice]:
        result = await self.session.scalars(
            select(StarInvoice)
            .where(StarInvoice.user_id == user_id)
            .order_by(StarInvoice.created_at.desc())
            .limit(limit)
        )
        return list(result.all())

    async def expire_pending_invoices(self, now: datetime) -> int:
        result = await self.session.execute(
            update(StarInvoice)
            .where(StarInvoice.status == "pending", StarInvoice.expires_at.is_not(None), StarInvoice.expires_at < now)
            .values(status="expired")
        )
        await self.session.commit()
        return int(result.rowcount or 0)

    # --- transactions --------------------------------------------------------
    async def add_transaction(self, transaction: StarTransaction) -> StarTransaction:
        self.session.add(transaction)
        await self.session.flush()
        return transaction

    async def get_transaction(self, transaction_id: str) -> StarTransaction | None:
        return await self.session.get(StarTransaction, transaction_id)

    async def get_by_charge_id(self, charge_id: str) -> StarTransaction | None:
        result = await self.session.scalars(
            select(StarTransaction).where(StarTransaction.telegram_payment_charge_id == charge_id)
        )
        return result.first()

    async def list_transactions_for_user(self, user_id: str, *, limit: int = 20) -> list[StarTransaction]:
        result = await self.session.scalars(
            select(StarTransaction)
            .where(StarTransaction.user_id == user_id)
            .order_by(StarTransaction.created_at.desc())
            .limit(limit)
        )
        return list(result.all())

    async def list_recent_transactions(self, *, limit: int = 10) -> list[StarTransaction]:
        result = await self.session.scalars(
            select(StarTransaction).order_by(StarTransaction.created_at.desc()).limit(limit)
        )
        return list(result.all())

    # --- entitlements --------------------------------------------------------
    async def add_entitlement(self, entitlement: Entitlement) -> Entitlement:
        self.session.add(entitlement)
        await self.session.flush()
        return entitlement

    async def get_entitlement(self, entitlement_id: str) -> Entitlement | None:
        return await self.session.get(Entitlement, entitlement_id)

    async def _latest_ends_at(self, user_id: str, kind: str, now: datetime) -> datetime | None:
        rows = (
            await self.session.scalars(
                select(Entitlement.ends_at).where(
                    Entitlement.user_id == user_id,
                    Entitlement.kind == kind,
                    Entitlement.revoked_at.is_(None),
                    Entitlement.ends_at.is_not(None),
                    Entitlement.ends_at > now,
                )
            )
        ).all()
        ends = [_as_utc(row) for row in rows]
        return max(ends) if ends else None

    async def grant_timed(
        self,
        user_id: str,
        kind: str,
        *,
        source: str,
        source_id: str | None,
        duration: timedelta,
        now: datetime,
    ) -> Entitlement:
        """Grant a timed entitlement, stacking after any active window."""
        latest_end = await self._latest_ends_at(user_id, kind, now)
        starts_at = max(now, latest_end) if latest_end is not None else now
        entitlement = Entitlement(
            user_id=user_id,
            kind=kind,
            source=source,
            source_id=source_id,
            starts_at=starts_at,
            ends_at=starts_at + duration,
        )
        return await self.add_entitlement(entitlement)

    async def grant_credits(
        self,
        user_id: str,
        *,
        source: str,
        source_id: str | None,
        credits: int,
        now: datetime,
    ) -> Entitlement:
        entitlement = Entitlement(
            user_id=user_id,
            kind="like_credits",
            source=source,
            source_id=source_id,
            starts_at=now,
            ends_at=None,
            credits_total=credits,
            credits_used=0,
        )
        return await self.add_entitlement(entitlement)

    async def list_entitlements(self, user_id: str) -> list[Entitlement]:
        result = await self.session.scalars(
            select(Entitlement)
            .where(Entitlement.user_id == user_id)
            .order_by(Entitlement.created_at.desc())
        )
        return list(result.all())

    async def has_active_kind(self, user_id: str, kind: str, now: datetime) -> bool:
        row = await self.session.scalar(
            select(Entitlement.id).where(
                Entitlement.user_id == user_id,
                Entitlement.kind == kind,
                Entitlement.revoked_at.is_(None),
                Entitlement.starts_at <= now,
                (Entitlement.ends_at.is_(None)) | (Entitlement.ends_at > now),
            )
        )
        return row is not None

    async def active_until(self, user_id: str, kind: str, now: datetime) -> datetime | None:
        return await self._latest_ends_at(user_id, kind, now)

    async def list_users_with_active_kind(self, kind: str, now: datetime) -> set[str]:
        rows = (
            await self.session.scalars(
                select(Entitlement.user_id).where(
                    Entitlement.kind == kind,
                    Entitlement.revoked_at.is_(None),
                    Entitlement.starts_at <= now,
                    (Entitlement.ends_at.is_(None)) | (Entitlement.ends_at > now),
                )
            )
        ).all()
        return set(rows)

    async def like_credit_balance(self, user_id: str) -> int:
        rows = (
            await self.session.scalars(
                select(Entitlement).where(
                    Entitlement.user_id == user_id,
                    Entitlement.kind == "like_credits",
                    Entitlement.revoked_at.is_(None),
                )
            )
        ).all()
        return sum(max(0, row.credits_total - row.credits_used) for row in rows)

    async def consume_like_credit(self, user_id: str) -> bool:
        """Consume one credit from the oldest non-exhausted balance row."""
        rows = (
            await self.session.scalars(
                select(Entitlement)
                .where(
                    Entitlement.user_id == user_id,
                    Entitlement.kind == "like_credits",
                    Entitlement.revoked_at.is_(None),
                    Entitlement.credits_used < Entitlement.credits_total,
                )
                .order_by(Entitlement.created_at.asc())
            )
        ).all()
        if not rows:
            return False
        rows[0].credits_used += 1
        await self.session.flush()
        return True

    async def revoke_entitlements_by_source(self, source: str, source_id: str, now: datetime) -> int:
        rows = (
            await self.session.scalars(
                select(Entitlement).where(
                    Entitlement.source == source,
                    Entitlement.source_id == source_id,
                    Entitlement.revoked_at.is_(None),
                )
            )
        ).all()
        for row in rows:
            row.revoked_at = now
        if rows:
            await self.session.flush()
        return len(rows)

    async def revoke_entitlement(self, entitlement_id: str, now: datetime) -> None:
        row = await self.session.get(Entitlement, entitlement_id)
        if row is not None and row.revoked_at is None:
            row.revoked_at = now
            await self.session.flush()

    # --- referrals -----------------------------------------------------------
    def generate_code(self) -> str:
        return "".join(secrets.choice(REFERRAL_CODE_ALPHABET) for _ in range(REFERRAL_CODE_LENGTH))

    async def get_user_by_referral_code(self, code: str) -> AppUser | None:
        result = await self.session.scalars(
            select(AppUser).where(AppUser.referral_code == code.upper())
        )
        return result.first()

    async def set_referral_code(self, user_id: str, code: str) -> None:
        user = await self.session.get(AppUser, user_id)
        if user is not None:
            user.referral_code = code
            await self.session.flush()

    async def add_referral(self, referral: Referral) -> Referral:
        self.session.add(referral)
        await self.session.flush()
        return referral

    async def get_referral_by_referred(self, referred_user_id: str) -> Referral | None:
        result = await self.session.scalars(
            select(Referral).where(Referral.referred_user_id == referred_user_id)
        )
        return result.first()

    async def list_referrals_for_referrer(self, referrer_user_id: str) -> list[Referral]:
        result = await self.session.scalars(
            select(Referral)
            .where(Referral.referrer_user_id == referrer_user_id)
            .order_by(Referral.created_at.desc())
        )
        return list(result.all())

    async def list_referrals_by_status(self, status: str) -> list[Referral]:
        result = await self.session.scalars(
            select(Referral).where(Referral.status == status).order_by(Referral.created_at.asc())
        )
        return list(result.all())

    async def count_rewards_since(self, referrer_user_id: str, since: datetime) -> int:
        count = await self.session.scalar(
            select(func.count())
            .select_from(Referral)
            .where(
                Referral.referrer_user_id == referrer_user_id,
                Referral.status == "rewarded",
                Referral.rewarded_at.is_not(None),
                Referral.rewarded_at >= since,
            )
        )
        return int(count or 0)

    async def get_profile_status(self, user_id: str) -> str | None:
        result = await self.session.scalars(select(Profile.status).where(Profile.user_id == user_id))
        return result.first()

    async def count_user_activity(self, user_id: str) -> tuple[int, int]:
        """(likes sent, messages sent) — the 'real activity' fraud signal."""
        likes = await self.session.scalar(
            select(func.count()).select_from(Like).where(Like.actor_id == user_id)
        )
        messages = await self.session.scalar(
            select(func.count()).select_from(Message).where(Message.sender_id == user_id)
        )
        return int(likes or 0), int(messages or 0)
