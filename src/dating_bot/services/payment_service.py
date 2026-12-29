"""Telegram Stars payments and entitlements (Phase 6).

Invariants, mirroring PHASE1 §4.4 and threat T11:
- every invoice carries a unique internal payload; Telegram echoes it in
  the pre-checkout query and in the successful payment,
- ``star_transactions.telegram_payment_charge_id`` is UNIQUE, so a
  replayed/duplicated successful_payment can never grant twice,
- grants happen in the same transaction as the payment row,
- refunds revoke exactly the entitlements that invoice granted
  (``source='purchase'``, ``source_id=invoice.id``),
- safety paths (report/block/delete/appeal) never consult entitlements:
  premium is purely convenience (more likes, undo, filters, visibility).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from dating_bot.domain.enums import EntitlementKind, InvoiceStatus, StarTransactionStatus, UserState
from dating_bot.domain.errors import DomainError, ValidationError
from dating_bot.infrastructure.config import Settings
from dating_bot.repositories.discovery import MatchingRepository
from dating_bot.repositories.models import OutboxEvent, StarInvoice, StarTransaction
from dating_bot.repositories.payments import PaymentRepository
from dating_bot.repositories.users import UserRepository

STARS_CURRENCY = "XTR"


@dataclass(frozen=True)
class ProductSpec:
    code: str
    entitlement_kind: str
    price_setting: str          # Settings attribute holding the Stars price
    duration_setting: str | None = None  # Settings attribute (days) for timed kinds
    credits_setting: str | None = None   # Settings attribute (count) for like_credits

    @property
    def title_key(self) -> str:
        return f"shop.product_{self.code}_title"

    @property
    def description_key(self) -> str:
        return f"shop.product_{self.code}_desc"


PRODUCTS: dict[str, ProductSpec] = {
    "premium_30d": ProductSpec(
        code="premium_30d",
        entitlement_kind=EntitlementKind.PREMIUM.value,
        price_setting="stars_premium_price",
        duration_setting="premium_duration_days",
    ),
    "boost_7d": ProductSpec(
        code="boost_7d",
        entitlement_kind=EntitlementKind.VISIBILITY_BOOST.value,
        price_setting="stars_boost_price",
        duration_setting="boost_duration_days",
    ),
    "likes_pack_50": ProductSpec(
        code="likes_pack_50",
        entitlement_kind=EntitlementKind.LIKE_CREDITS.value,
        price_setting="stars_likes_pack_price",
        credits_setting="likes_pack_credits",
    ),
}

# Features unlocked by an active premium window.
PREMIUM_FEATURES = {"undo_like", "advanced_filters", "higher_daily_like_limit"}


@dataclass(frozen=True)
class PaymentOutcome:
    transaction: StarTransaction
    invoice: StarInvoice
    product_code: str
    already_processed: bool


@dataclass(frozen=True)
class EntitlementSummary:
    premium_until: datetime | None
    boost_until: datetime | None
    like_credits: int
    has_premium: bool
    has_boost: bool


def product_price(settings: Settings, spec: ProductSpec) -> int:
    return int(getattr(settings, spec.price_setting))


def get_product(code: str) -> ProductSpec:
    spec = PRODUCTS.get(code)
    if spec is None:
        raise ValidationError("product_unknown")
    return spec


class PaymentService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.payments = PaymentRepository(session)
        self.users = UserRepository(session, settings)

    # --- catalogue ---------------------------------------------------------
    def list_products(self) -> list[tuple[ProductSpec, int]]:
        return [(spec, product_price(self.settings, spec)) for spec in PRODUCTS.values()]

    # --- invoice lifecycle ---------------------------------------------------
    async def create_invoice(self, user_id: str, product_code: str) -> StarInvoice:
        spec = get_product(product_code)
        user = await self.users.get_user(user_id)
        if user is None:
            raise DomainError("account_not_found")
        if user.state in (UserState.SUSPENDED.value, UserState.BANNED.value, UserState.DELETED.value):
            raise DomainError("purchase_not_allowed")
        now = datetime.now(UTC)
        invoice = StarInvoice(
            user_id=user_id,
            payload=f"inv_{uuid.uuid4().hex}",
            product_code=spec.code,
            amount_stars=product_price(self.settings, spec),
            currency=STARS_CURRENCY,
            status=InvoiceStatus.PENDING.value,
            expires_at=now + timedelta(hours=self.settings.invoice_ttl_hours),
        )
        await self.payments.add_invoice(invoice)
        await self.session.commit()
        await self.session.refresh(invoice)
        return invoice

    async def _invoice_for_payer(self, telegram_id: int, payload: str) -> tuple[StarInvoice, str]:
        payer = await self.users.get_user_by_telegram_id(telegram_id)
        if payer is None:
            raise DomainError("invoice_not_found")
        invoice = await self.payments.get_invoice_by_payload(payload or "")
        if invoice is None:
            raise DomainError("invoice_not_found")
        if invoice.user_id != payer.id:
            raise DomainError("invoice_owner_mismatch")
        return invoice, payer.id

    async def validate_precheckout(
        self, telegram_id: int, *, payload: str, currency: str, total_amount: int
    ) -> StarInvoice:
        """Checks run before Telegram charges the user (answer ok=False on error)."""
        invoice, _payer_id = await self._invoice_for_payer(telegram_id, payload)
        if currency != STARS_CURRENCY:
            raise DomainError("payment_currency_invalid")
        if int(total_amount) != invoice.amount_stars:
            raise DomainError("payment_amount_mismatch")
        now = datetime.now(UTC)
        if invoice.status == InvoiceStatus.PENDING.value and invoice.expires_at is not None:
            expires = invoice.expires_at
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=UTC)
            if expires < now:
                invoice.status = InvoiceStatus.EXPIRED.value
                await self.session.commit()
                raise DomainError("invoice_expired")
        if invoice.status != InvoiceStatus.PENDING.value:
            raise DomainError("invoice_not_pending")
        return invoice

    async def _grant_for_invoice(self, invoice: StarInvoice, now: datetime) -> None:
        spec = get_product(invoice.product_code)
        if spec.entitlement_kind == EntitlementKind.LIKE_CREDITS.value:
            credits = int(getattr(self.settings, spec.credits_setting or "likes_pack_credits"))
            await self.payments.grant_credits(
                invoice.user_id,
                source="purchase",
                source_id=invoice.id,
                credits=credits,
                now=now,
            )
        else:
            days = int(getattr(self.settings, spec.duration_setting or "premium_duration_days"))
            await self.payments.grant_timed(
                invoice.user_id,
                spec.entitlement_kind,
                source="purchase",
                source_id=invoice.id,
                duration=timedelta(days=days),
                now=now,
            )

    async def handle_successful_payment(
        self,
        telegram_id: int,
        *,
        payload: str,
        charge_id: str,
        provider_charge_id: str | None,
        currency: str,
        total_amount: int,
    ) -> PaymentOutcome:
        """Record a settled payment and grant its entitlement exactly once."""
        existing = await self.payments.get_by_charge_id(charge_id)
        if existing is not None:
            invoice = await self.payments.get_invoice(existing.invoice_id or "")
            return PaymentOutcome(
                transaction=existing,
                invoice=invoice or StarInvoice(id=existing.invoice_id or "", product_code=""),
                product_code=invoice.product_code if invoice else "",
                already_processed=True,
            )

        invoice, _payer_id = await self._invoice_for_payer(telegram_id, payload)
        if currency != STARS_CURRENCY:
            raise DomainError("payment_currency_invalid")
        if int(total_amount) != invoice.amount_stars:
            raise DomainError("payment_amount_mismatch")
        if invoice.status == InvoiceStatus.PAID.value:
            raise DomainError("invoice_not_pending")
        if invoice.status not in (InvoiceStatus.PENDING.value, InvoiceStatus.EXPIRED.value):
            raise DomainError("invoice_not_pending")

        now = datetime.now(UTC)
        transaction = StarTransaction(
            invoice_id=invoice.id,
            user_id=invoice.user_id,
            telegram_payment_charge_id=charge_id,
            provider_payment_charge_id=provider_charge_id,
            amount_stars=int(total_amount),
            currency=STARS_CURRENCY,
            status=StarTransactionStatus.COMPLETED.value,
        )
        try:
            await self.payments.add_transaction(transaction)
            await self._grant_for_invoice(invoice, now)
            invoice.status = InvoiceStatus.PAID.value
            invoice.paid_at = now
            await self.session.commit()
        except IntegrityError:
            # Concurrent duplicate delivery of the same charge: the unique
            # constraint kept us idempotent; surface the original row.
            await self.session.rollback()
            winner = await self.payments.get_by_charge_id(charge_id)
            if winner is None:
                raise
            winner_invoice = await self.payments.get_invoice(winner.invoice_id or "")
            return PaymentOutcome(
                transaction=winner,
                invoice=winner_invoice or invoice,
                product_code=winner_invoice.product_code if winner_invoice else invoice.product_code,
                already_processed=True,
            )
        await self.session.refresh(transaction)
        await self.session.refresh(invoice)
        return PaymentOutcome(
            transaction=transaction,
            invoice=invoice,
            product_code=invoice.product_code,
            already_processed=False,
        )

    # --- refunds -------------------------------------------------------------
    async def apply_refund(self, charge_id: str, *, telegram_id: int | None = None) -> StarTransaction:
        """Apply a refund locally: revoke grants, mark rows, notify the user."""
        transaction = await self.payments.get_by_charge_id(charge_id)
        if transaction is None:
            raise DomainError("charge_not_found")
        if transaction.status == StarTransactionStatus.REFUNDED.value:
            raise DomainError("already_refunded")
        now = datetime.now(UTC)
        transaction.status = StarTransactionStatus.REFUNDED.value
        transaction.refunded_at = now
        invoice = await self.payments.get_invoice(transaction.invoice_id or "") if transaction.invoice_id else None
        if invoice is not None:
            invoice.status = InvoiceStatus.REFUNDED.value
            await self.payments.revoke_entitlements_by_source("purchase", invoice.id, now)
        if transaction.user_id:
            await MatchingRepository(self.session).add_outbox_event(
                OutboxEvent(
                    event_type="payment_refunded",
                    aggregate_id=transaction.id,
                    recipient_user_id=transaction.user_id,
                    payload={
                        "text_key": "payment.refunded_notice",
                        "params": {"amount": transaction.amount_stars},
                    },
                    status="pending",
                )
            )
        await self.session.commit()
        await self.session.refresh(transaction)
        return transaction

    async def refund_transaction(self, bot, transaction_id: str) -> StarTransaction:
        """Merchant-initiated refund via Telegram, then local revocation."""
        transaction = await self.payments.get_transaction(transaction_id)
        if transaction is None:
            raise DomainError("transaction_not_found")
        if transaction.user_id is None:
            raise DomainError("charge_not_found")
        telegram_id = await MatchingServiceTelegramId(self).get(str(transaction.user_id))
        await bot.refund_star_payment(
            user_id=telegram_id,
            telegram_payment_charge_id=transaction.telegram_payment_charge_id,
        )
        return await self.apply_refund(transaction.telegram_payment_charge_id, telegram_id=telegram_id)

    async def expire_pending_invoices(self) -> int:
        return await self.payments.expire_pending_invoices(datetime.now(UTC))

    # --- entitlement queries ---------------------------------------------------
    async def has_active_kind(self, user_id: str, kind: str, *, now: datetime | None = None) -> bool:
        return await self.payments.has_active_kind(user_id, kind, now or datetime.now(UTC))

    async def has_feature(self, user_id: str, feature: str) -> bool:
        if feature not in PREMIUM_FEATURES:
            return False
        return await self.has_active_kind(user_id, EntitlementKind.PREMIUM.value)

    async def like_credit_balance(self, user_id: str) -> int:
        return await self.payments.like_credit_balance(user_id)

    async def summary(self, user_id: str, *, now: datetime | None = None) -> EntitlementSummary:
        moment = now or datetime.now(UTC)
        premium_until = await self.payments.active_until(user_id, EntitlementKind.PREMIUM.value, moment)
        boost_until = await self.payments.active_until(
            user_id, EntitlementKind.VISIBILITY_BOOST.value, moment
        )
        return EntitlementSummary(
            premium_until=premium_until,
            boost_until=boost_until,
            like_credits=await self.payments.like_credit_balance(user_id),
            has_premium=premium_until is not None,
            has_boost=boost_until is not None,
        )

    async def effective_daily_like_limit(self, user_id: str) -> int:
        if await self.has_active_kind(user_id, EntitlementKind.PREMIUM.value):
            return int(self.settings.premium_daily_like_limit)
        return int(self.settings.free_daily_like_limit)


class MatchingServiceTelegramId:
    """Tiny adapter so refunds can resolve a Telegram id without importing
    MatchingService (keeps the dependency direction clean)."""

    def __init__(self, payments: PaymentService) -> None:
        self._payments = payments

    async def get(self, user_id: str) -> int:
        identity = await self._payments.users.get_identity(user_id)
        if identity is None:
            raise DomainError("account_not_found")
        cipher = await self._payments.users.user_cipher(user_id)
        return int(cipher.decrypt(identity.telegram_id_enc))
