"""AdminService behaviour (Phase 5): roles, TOTP, search, export, broadcast."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from dating_bot.domain.errors import DomainError
from dating_bot.infrastructure.storage import LocalObjectStorage
from dating_bot.repositories.models import AdminAuditLog, AppUser
from dating_bot.services.admin_service import (
    AdminService,
    current_totp_counter,
    totp_code_for_counter,
)
from dating_bot.services.chat_service import ChatService
from dating_bot.services.matching_service import MatchingService
from tests.integration.test_discovery_service import make_user


def _media(settings) -> LocalObjectStorage:
    return LocalObjectStorage(settings.local_storage_path + "/media")


def _set_ids(settings, *, owner="", moderator="", support="") -> None:
    settings.admin_owner_telegram_ids = owner
    settings.admin_moderator_telegram_ids = moderator
    settings.admin_support_telegram_ids = support


async def _admin_ctx(session, settings, telegram_id: int):
    ctx = await AdminService(session, settings).ensure_admin(telegram_id)
    assert ctx is not None
    return ctx


async def _enroll(session, settings, ctx) -> None:
    service = AdminService(session, settings)
    secret = await service.start_totp_enrollment(ctx)
    code = totp_code_for_counter(secret, current_totp_counter())
    await service.confirm_totp_enrollment(ctx, code)


async def _matched_pair(session, settings, base: int):
    a = await make_user(session, settings, base, nickname="یکطرفه")
    b = await make_user(session, settings, base + 1, nickname="طرفمقابل")
    matching = MatchingService(session, settings)
    await matching.create_like(a, b)
    result = await matching.create_like(b, a)
    assert result.conversation is not None
    return a, b, result.conversation.id


async def test_role_bootstrap_precedence_and_non_admin(session, settings):
    _set_ids(settings, owner="960001,960002", moderator="960002,960003", support="960004")
    owner = await _admin_ctx(session, settings, 960001)
    assert owner.role == "owner"
    both = await _admin_ctx(session, settings, 960002)
    assert both.role == "owner"  # owner wins over moderator list
    moderator = await _admin_ctx(session, settings, 960003)
    assert moderator.role == "moderator"
    support = await _admin_ctx(session, settings, 960004)
    assert support.role == "support"
    assert await AdminService(session, settings).ensure_admin(969999) is None
    assert await AdminService(session, settings).users.get_user_by_telegram_id(969999) is None


async def test_totp_enroll_verify_and_replay_rejected(session, settings):
    _set_ids(settings, owner="960011")
    ctx = await _admin_ctx(session, settings, 960011)
    service = AdminService(session, settings)
    secret = await service.start_totp_enrollment(ctx)
    code = totp_code_for_counter(secret, current_totp_counter())
    await service.confirm_totp_enrollment(ctx, code)
    # Replay of the same counter must fail.
    with pytest.raises(DomainError):
        await service.verify_totp(ctx, code)
    # Wrong code must fail too.
    with pytest.raises(DomainError):
        await service.verify_totp(ctx, "000000")


async def test_support_cannot_search_view_or_export(session, settings):
    _set_ids(settings, owner="960021", support="960022")
    _a, _b, conversation_id = await _matched_pair(session, settings, 960020)
    support = await _admin_ctx(session, settings, 960022)
    service = AdminService(session, settings, _media(settings))
    with pytest.raises(DomainError) as exc:
        await service.search_messages(support, "سلام")
    assert exc.value.code == "admin_forbidden"
    with pytest.raises(DomainError):
        await service.view_conversation(support, conversation_id)
    with pytest.raises(DomainError):
        await service.export_user_data(support, _a, "دلیل معتبر برای بررسی")
    with pytest.raises(DomainError):
        await service.create_broadcast(support, "اطلاعیه")
    # ...but stats are allowed for support.
    stats = await service.stats(support)
    assert stats["total_users"] >= 2


async def test_message_search_decrypts_and_audits_without_query(session, settings):
    _set_ids(settings, moderator="960031")
    a, b, conversation_id = await _matched_pair(session, settings, 960030)
    chat = ChatService(session, settings, _media(settings))
    await chat.send_text(conversation_id, a, "امروز کتاب خواندم")
    await chat.send_text(conversation_id, b, "فیلم دیدی؟")

    moderator = await _admin_ctx(session, settings, 960031)
    service = AdminService(session, settings, _media(settings))
    hits, _alerted = await service.search_messages(moderator, "کتاب خواندم")
    assert len(hits) == 1
    assert hits[0].sender_nickname == "یکطرفه"
    assert "کتاب خواندم" in hits[0].snippet

    audits = (
        await session.scalars(select(AdminAuditLog).where(AdminAuditLog.action == "message_search"))
    ).all()
    assert len(audits) == 1
    assert "کتاب خواندم" not in str(audits[0].details)
    assert audits[0].details["query_hash"]
    assert audits[0].details["result_count"] == 1


async def test_view_conversation_and_anomaly_alert(session, settings):
    _set_ids(settings, moderator="960041")
    settings.admin_audit_anomaly_threshold_per_hour = 2
    a, b, conversation_id = await _matched_pair(session, settings, 960040)
    chat = ChatService(session, settings, _media(settings))
    await chat.send_text(conversation_id, a, "پیام اول")
    await chat.send_text(conversation_id, b, "پیام دوم")

    moderator = await _admin_ctx(session, settings, 960041)
    service = AdminService(session, settings, _media(settings))
    view, alerted1 = await service.view_conversation(moderator, conversation_id)
    assert set(view.texts.values()) == {"پیام اول", "پیام دوم"}
    assert alerted1 is False
    _view2, alerted2 = await service.view_conversation(moderator, conversation_id)
    assert alerted2 is True
    _view3, alerted3 = await service.view_conversation(moderator, conversation_id)
    assert alerted3 is False  # alerted once per hour


async def test_export_requires_owner_totp_and_reason(session, settings):
    _set_ids(settings, owner="960051", moderator="960052")
    a, _b, conversation_id = await _matched_pair(session, settings, 960050)
    chat = ChatService(session, settings, _media(settings))
    await chat.send_text(conversation_id, a, "متن محرمانه نمونه")

    owner = await _admin_ctx(session, settings, 960051)
    moderator = await _admin_ctx(session, settings, 960052)
    service = AdminService(session, settings, _media(settings))
    with pytest.raises(DomainError) as exc:
        await service.export_user_data(moderator, a, "دلیل معتبر بررسی")
    assert exc.value.code == "admin_forbidden"
    with pytest.raises(DomainError) as exc:
        await service.export_user_data(owner, a, "دلیل معتبر بررسی")
    assert exc.value.code == "totp_required"
    await _enroll(session, settings, owner)
    with pytest.raises(DomainError) as exc:
        await service.export_user_data(owner, a, "abc")
    assert exc.value.code == "admin_export_reason_required"

    data = await service.export_user_data(owner, a, "رسیدگی به گزارش کاربر")
    assert data["profile"]["nickname"] == "یکطرفه"
    texts = [m["text"] for m in data["messages"]]
    assert "متن محرمانه نمونه" in texts
    audits = (
        await session.scalars(
            select(AdminAuditLog).where(AdminAuditLog.action == "export_user_data")
        )
    ).all()
    assert len(audits) == 1 and audits[0].target_id == a


async def test_disable_admin_and_last_owner_protection(session, settings):
    _set_ids(settings, owner="960061")
    owner = await _admin_ctx(session, settings, 960061)
    await _enroll(session, settings, owner)
    other = await AdminService(session, settings).ensure_admin(960061)
    assert other is not None
    # Cannot disable self (also the last owner).
    with pytest.raises(DomainError) as exc:
        await AdminService(session, settings).set_admin_active(owner, owner.admin_id, active=False)
    assert exc.value.code == "admin_target_protected"
    # A second owner can be created via env; disabling the first then works.
    _set_ids(settings, owner="960061,960062")
    owner2 = await _admin_ctx(session, settings, 960062)
    await _enroll(session, settings, owner2)
    await AdminService(session, settings).set_admin_active(owner2, owner.admin_id, active=False)
    with pytest.raises(DomainError) as exc:
        await AdminService(session, settings).ensure_admin(960061)
    assert exc.value.code == "admin_disabled"


class _FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text))
        return SimpleNamespace(message_id=1)


async def test_broadcast_create_and_deliver(session, settings):
    _set_ids(settings, owner="960071", moderator="960072")
    await make_user(session, settings, 960073, nickname="مخاطب۱")
    await make_user(session, settings, 960074, nickname="مخاطب۲")
    owner = await _admin_ctx(session, settings, 960071)
    moderator = await _admin_ctx(session, settings, 960072)
    service = AdminService(session, settings)
    with pytest.raises(DomainError):
        await service.create_broadcast(moderator, "اطلاعیه مهم")
    await _enroll(session, settings, owner)
    broadcast = await service.create_broadcast(owner, "اطلاعیه مهم سیستم")
    assert set(broadcast.recipient_user_ids)  # active profile users, admins excluded
    bot = _FakeBot()
    delivered = await service.deliver_broadcasts(bot, max_per_run=200)
    assert delivered == len(broadcast.recipient_user_ids)
    assert {chat for chat, _ in bot.sent} == {960073, 960074}
    reloaded = await service.admins.get_broadcast(broadcast.id)
    assert reloaded is not None and reloaded.status == "sent"
    assert reloaded.delivered_count == 2
    owner_user = await session.get(AppUser, owner.user_id)
    assert owner_user is not None


async def test_export_includes_payments_without_charge_ids(session, settings):
    _set_ids(settings, owner="960081")
    a, _b, conversation_id = await _matched_pair(session, settings, 960080)
    chat = ChatService(session, settings, _media(settings))
    await chat.send_text(conversation_id, a, "متن نمونه خروجی")

    from dating_bot.services.matching_service import MatchingService as _MS
    from dating_bot.services.payment_service import PaymentService as _PS

    payments = _PS(session, settings)
    invoice = await payments.create_invoice(a, "likes_pack_50")
    telegram_id = await _MS(session, settings).get_telegram_id(a)
    await payments.handle_successful_payment(
        telegram_id,
        payload=invoice.payload,
        charge_id="charge-export-1",
        provider_charge_id="prov-export-1",
        currency="XTR",
        total_amount=invoice.amount_stars,
    )

    owner = await _admin_ctx(session, settings, 960081)
    service = AdminService(session, settings, _media(settings))
    await _enroll(session, settings, owner)
    data = await service.export_user_data(owner, a, "بررسی کامل خروجی فاز هشت")
    assert "payments" in data
    assert data["payments"]["invoices"][0]["product_code"] == "likes_pack_50"
    assert data["payments"]["transactions"][0]["amount_stars"] == settings.stars_likes_pack_price
    assert data["payments"]["entitlements"][0]["kind"] == "like_credits"
    serialized = str(data["payments"])
    assert "charge-export-1" not in serialized and "telegram_payment_charge_id" not in serialized
