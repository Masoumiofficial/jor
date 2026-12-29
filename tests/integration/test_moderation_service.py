"""ModerationService behaviour (Phase 5): queue, actions, appeals, photos."""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta

import pytest
from PIL import Image
from sqlalchemy import select

from dating_bot.domain.errors import DomainError
from dating_bot.infrastructure.storage import LocalObjectStorage
from dating_bot.repositories.models import AdminAuditLog, AppUser, ModerationAction, Profile
from dating_bot.services.admin_service import (
    AdminService,
    current_totp_counter,
    totp_code_for_counter,
)
from dating_bot.services.chat_service import ChatService
from dating_bot.services.matching_service import MatchingService, ReportService
from dating_bot.services.moderation_service import ModerationService
from dating_bot.services.photo_service import PhotoService
from tests.integration.test_discovery_service import make_user


def _media(settings) -> LocalObjectStorage:
    return LocalObjectStorage(settings.local_storage_path + "/media")


def _set_ids(settings, *, owner="", moderator="", support="") -> None:
    settings.admin_owner_telegram_ids = owner
    settings.admin_moderator_telegram_ids = moderator
    settings.admin_support_telegram_ids = support


async def _ctx(session, settings, telegram_id: int):
    ctx = await AdminService(session, settings).ensure_admin(telegram_id)
    assert ctx is not None
    return ctx


async def _enroll(session, settings, ctx) -> None:
    service = AdminService(session, settings)
    secret = await service.start_totp_enrollment(ctx)
    await service.confirm_totp_enrollment(ctx, totp_code_for_counter(secret, current_totp_counter()))


async def _matched_pair(session, settings, base: int):
    a = await make_user(session, settings, base, nickname="گزارشگیرنده")
    b = await make_user(session, settings, base + 1, nickname="گزارش‌شونده")
    matching = MatchingService(session, settings)
    await matching.create_like(a, b)
    result = await matching.create_like(b, a)
    assert result.conversation is not None
    return a, b, result.conversation.id


def _jpeg() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (80, 64), (120, 40, 180)).save(buffer, format="JPEG")
    return buffer.getvalue()


async def test_report_risk_scores_and_dedupe(session, settings):
    reporter = await make_user(session, settings, 970001, nickname="گزارشگر")
    target = await make_user(session, settings, 970002, nickname="هدف")
    reports = ReportService(session, settings)
    underage = await reports.create_report(reporter, target, "underage")
    assert underage.risk_score == 100
    spam_target = await make_user(session, settings, 970003, nickname="اسپمر")
    spam = await reports.create_report(reporter, spam_target, "spam")
    assert spam.risk_score == 35
    duplicate = await reports.create_report(reporter, target, "underage")
    assert duplicate.id == underage.id


async def test_queue_priority_orders_underage_first(session, settings):
    _set_ids(settings, moderator="970018")
    _reporter, _target, _conv = await _matched_pair(session, settings, 970010)
    reporter = _reporter
    spam_target = await make_user(session, settings, 970019, nickname="کم‌اهمیت")
    reports = ReportService(session, settings)
    await reports.create_report(reporter, spam_target, "spam")
    await reports.create_report(reporter, _target, "underage")
    moderator = await _ctx(session, settings, 970018)
    queue = await ModerationService(session, settings).list_queue(moderator)
    assert queue[0].report.reason_code == "underage"
    assert queue[0].priority_score >= 100


async def test_decide_warn_and_dismiss(session, settings):
    _set_ids(settings, moderator="970029")
    reporter, target, _conv = await _matched_pair(session, settings, 970020)
    report = await ReportService(session, settings).create_report(reporter, target, "harassment")
    moderator = await _ctx(session, settings, 970029)
    service = ModerationService(session, settings)
    decided, action = await service.decide_report(moderator, report.id, "warned", "رفتار نامناسب در گفتگو")
    assert decided.status == "actioned"
    assert decided.decision_code == "warned"
    assert action is not None and action.action == "warn"
    audits = (
        await session.scalars(select(AdminAuditLog).where(AdminAuditLog.action == "report_decide"))
    ).all()
    assert len(audits) == 1
    with pytest.raises(DomainError) as exc:
        await service.decide_report(moderator, report.id, "dismissed", "بررسی دوم")
    assert exc.value.code == "report_already_decided"


async def test_suspend_blocks_chat_and_appeal_restores(session, settings):
    _set_ids(settings, moderator="970039")
    _a, b, conversation_id = await _matched_pair(session, settings, 970030)
    moderator = await _ctx(session, settings, 970039)
    service = ModerationService(session, settings, _media(settings))
    await service.act(moderator, b, "suspend", "ارسال مکرر محتوای نامناسب")
    user = await session.get(AppUser, b)
    profile = await session.scalar(select(Profile).where(Profile.user_id == b))
    assert user is not None and user.state == "suspended"
    assert profile is not None and profile.status == "suspended"

    chat = ChatService(session, settings, _media(settings))
    with pytest.raises(DomainError) as exc:
        await chat.send_text(conversation_id, b, "سلام؟")
    assert exc.value.code in ("account_suspended", "conversation_closed")

    appeal = await service.create_appeal(b, "من اشتباه کردم و دیگر تکرار نمی‌کنم لطفاً برگردانید")
    views = await service.list_appeals(moderator)
    assert len(views) == 1
    assert views[0].reason_text is not None and "اشتباه کردم" in views[0].reason_text
    decided = await service.decide_appeal(moderator, appeal.id, accept=True)
    assert decided.status == "accepted"
    user = await session.get(AppUser, b)
    assert user is not None and user.state == "active"


async def test_ban_requires_totp_and_appeal_reject_keeps_ban(session, settings):
    _set_ids(settings, moderator="970049", owner="970048")
    _a, b, _conv = await _matched_pair(session, settings, 970040)
    moderator = await _ctx(session, settings, 970049)
    service = ModerationService(session, settings)
    with pytest.raises(DomainError) as exc:
        await service.act(moderator, b, "ban", "کلاهبرداری قطعی")
    assert exc.value.code == "totp_required"
    await _enroll(session, settings, moderator)
    await service.act(moderator, b, "ban", "کلاهبرداری قطعی")
    appeal = await service.create_appeal(b, "این حساب مال من نیست و مدارک دارم")
    decided = await service.decide_appeal(moderator, appeal.id, accept=False)
    assert decided.status == "rejected"
    user = await session.get(AppUser, b)
    assert user is not None and user.state == "banned"


async def test_expired_suspension_is_lifted(session, settings):
    _set_ids(settings, moderator="970059")
    _a, b, _conv = await _matched_pair(session, settings, 970050)
    moderator = await _ctx(session, settings, 970059)
    service = ModerationService(session, settings)
    action = await service.act(moderator, b, "suspend", "تعلیق موقت آزمایشی", duration_hours=1)
    action.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await session.commit()
    lifted = await service.lift_expired_suspensions()
    assert lifted == 1
    user = await session.get(AppUser, b)
    assert user is not None and user.state == "active"


async def test_auto_suspend_after_repeated_blocked_messages(session, settings):
    settings.auto_suspend_blocked_messages_per_day = 3
    a, _b, conversation_id = await _matched_pair(session, settings, 970060)
    chat = ChatService(session, settings, _media(settings))
    for i in range(3):
        result = await chat.send_text(conversation_id, a, f"https://bad{i}.example.com")
        assert result.delivered is False
    user = await session.get(AppUser, a)
    assert user is not None and user.state == "suspended"
    actions = (
        await session.scalars(
            select(ModerationAction).where(
                ModerationAction.target_user_id == a, ModerationAction.action == "suspend"
            )
        )
    ).all()
    assert len(actions) == 1 and actions[0].admin_id is None


async def test_photo_queues_profile_verification_and_chat(
    session, settings, photos_storage, evidence_storage
):
    _set_ids(settings, moderator="970071")
    a, b, conversation_id = await _matched_pair(session, settings, 970070)
    moderator = await _ctx(session, settings, 970071)
    photos = PhotoService(session, settings, photos_storage, evidence_storage)
    moderation = ModerationService(session, settings, _media(settings), photos_storage, evidence_storage)

    profile_photo = await photos.upload_profile_photo(a, _jpeg())
    pending = await moderation.pending_profile_photos(moderator)
    assert [p.id for p in pending] == [profile_photo.id]
    approved = await moderation.decide_profile_photo(moderator, profile_photo.id, approve=True)
    assert approved is not None and approved.status == "approved"

    attempt = await photos.create_verification_attempt(b)
    await photos.upload_verification_photo(b, attempt.id, _jpeg())
    verifications = await moderation.pending_verifications(moderator)
    assert [v.id for v in verifications] == [attempt.id]
    decided_attempt = await moderation.decide_verification(moderator, attempt.id, approve=False)
    assert decided_attempt.status == "rejected"

    chat = ChatService(session, settings, _media(settings))
    held = await chat.send_photo(conversation_id, a, _jpeg())
    assert held.state == "held_review"
    chat_queue = await moderation.pending_chat_photos(moderator)
    assert [m.id for m in chat_queue] == [held.message.id]
    result = await moderation.decide_chat_photo(moderator, held.message.id, approve=True)
    assert result.message.status == "held_consent"


async def test_report_evidence_purge_after_ttl(session, settings):
    _set_ids(settings, moderator="970081")
    reporter, target, _conv = await _matched_pair(session, settings, 970080)
    report = await ReportService(session, settings).create_report(
        reporter, target, "scam", details="شماره کارت فرستاد"
    )
    moderator = await _ctx(session, settings, 970081)
    service = ModerationService(session, settings)
    decided, _action = await service.decide_report(moderator, report.id, "dismissed", "مدرک کافی نبود")
    decided.decided_at = datetime.now(UTC) - timedelta(days=91)
    await session.commit()
    purged = await service.purge_report_evidence()
    assert purged == 1
    reloaded = await service.admins.get_report(report.id)
    assert reloaded is not None
    assert reloaded.details_enc is None and reloaded.resolution_note_enc is None
