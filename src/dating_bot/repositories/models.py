"""SQLAlchemy 2 ORM models (Phase 2 scope).

PHASE1 forbidden-field rule is enforced structurally here: there is no
column anywhere for a phone number, national id, real name, exact user
coordinates or raw Telegram id.  Migrations are generated from these
models and the Phase-2 test-suite asserts the forbidden names are absent.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from dating_bot.infrastructure.database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(UTC)


class Province(Base):
    __tablename__ = "provinces"

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    name_fa: Mapped[str] = mapped_column(String(64))
    name_en: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)


class City(Base):
    __tablename__ = "cities"
    __table_args__ = (UniqueConstraint("province_code", "name_fa", name="uq_city_province_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    province_code: Mapped[str] = mapped_column(
        String(32), ForeignKey("provinces.code", ondelete="CASCADE"), index=True
    )
    name_fa: Mapped[str] = mapped_column(String(64))
    name_en: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_outside_iran: Mapped[bool] = mapped_column(Boolean, default=False)


class InterestTag(Base):
    __tablename__ = "interest_tags"

    code: Mapped[str] = mapped_column(String(48), primary_key=True)
    label_fa: Mapped[str] = mapped_column(String(64))
    label_en: Mapped[str | None] = mapped_column(String(64), nullable=True)
    category: Mapped[str] = mapped_column(String(48), default="general")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class AppUser(Base):
    __tablename__ = "app_users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    state: Mapped[str] = mapped_column(String(16), default="draft", index=True)
    locale: Mapped[str] = mapped_column(String(8), default="fa")
    referral_code: Mapped[str | None] = mapped_column(String(16), unique=True, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UserIdentity(Base):
    """Encrypted Telegram id + HMAC blind index + wrapped per-user DEK."""

    __tablename__ = "user_identities"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("app_users.id", ondelete="CASCADE"), unique=True, index=True
    )
    telegram_id_enc: Mapped[str] = mapped_column(Text)
    telegram_id_hmac: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    wrapped_dek: Mapped[str] = mapped_column(Text)
    key_version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ConsentRecord(Base):
    __tablename__ = "consents"
    __table_args__ = (UniqueConstraint("user_id", "consent_type", "version", name="uq_consent_user_type_version"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True
    )
    consent_type: Mapped[str] = mapped_column(String(24))
    version: Mapped[str] = mapped_column(String(24))
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Profile(Base):
    __tablename__ = "profiles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("app_users.id", ondelete="CASCADE"), unique=True, index=True
    )
    nickname: Mapped[str | None] = mapped_column(String(30), nullable=True)
    birth_year: Mapped[int | None] = mapped_column(Integer, nullable=True)  # Jalali year only
    gender: Mapped[str | None] = mapped_column(String(16), nullable=True)
    province_code: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("provinces.code"), nullable=True
    )
    city_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("cities.id"), nullable=True)
    goal: Mapped[str | None] = mapped_column(String(24), nullable=True)
    bio: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="draft", index=True)
    onboarding_step: Mapped[str | None] = mapped_column(String(24), nullable=True)
    is_photo_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class ProfileInterest(Base):
    __tablename__ = "profile_interests"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("app_users.id", ondelete="CASCADE"), primary_key=True
    )
    tag_code: Mapped[str] = mapped_column(
        String(48), ForeignKey("interest_tags.code", ondelete="CASCADE"), primary_key=True
    )


class Preference(Base):
    __tablename__ = "preferences"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("app_users.id", ondelete="CASCADE"), unique=True, index=True
    )
    seeking_gender: Mapped[str] = mapped_column(String(16), default="any")
    age_min: Mapped[int] = mapped_column(Integer, default=18)
    age_max: Mapped[int] = mapped_column(Integer, default=50)
    city_mode: Mapped[str] = mapped_column(String(24), default="anywhere")
    seeking_goal: Mapped[str | None] = mapped_column(String(24), nullable=True)  # None == any
    only_photo_verified: Mapped[bool] = mapped_column(Boolean, default=False)  # premium advanced filter
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class ProfilePhoto(Base):
    __tablename__ = "profile_photos"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True
    )
    object_key: Mapped[str] = mapped_column(String(128), unique=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    content_type: Mapped[str] = mapped_column(String(32), default="image/jpeg")
    size_bytes: Mapped[int] = mapped_column(Integer)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    perceptual_hash: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class PhotoVerification(Base):
    """Temporary gesture photo. The object is deleted after the decision
    (and in any case by the expiry purge in the worker)."""

    __tablename__ = "photo_verifications"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True
    )
    gesture: Mapped[str] = mapped_column(String(32))
    object_key: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ProcessedUpdate(Base):
    """Idempotency registry for Telegram update_ids (VPN retry safety)."""

    __tablename__ = "processed_updates"

    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)



class CityAdjacency(Base):
    """Curated neighbouring-city pairs (reference data, no user data)."""

    __tablename__ = "city_adjacencies"
    __table_args__ = (
        UniqueConstraint("city_a_id", "city_b_id", name="uq_city_adjacency_pair"),
        CheckConstraint("city_a_id < city_b_id", name="ck_city_adjacency_canonical"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    city_a_id: Mapped[int] = mapped_column(Integer, ForeignKey("cities.id", ondelete="CASCADE"), index=True)
    city_b_id: Mapped[int] = mapped_column(Integer, ForeignKey("cities.id", ondelete="CASCADE"), index=True)


class Like(Base):
    """A one-sided like.  Never shown to the target unless it becomes a match."""

    __tablename__ = "likes"
    __table_args__ = (
        UniqueConstraint("actor_id", "target_id", name="uq_like_actor_target"),
        CheckConstraint("actor_id <> target_id", name="ck_like_not_self"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    actor_id: Mapped[str] = mapped_column(String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True)
    target_id: Mapped[str] = mapped_column(String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(24), default="like")  # like | like_with_message
    intro_message_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Conversation(Base):
    """A mutual-match conversation.  The pair is stored canonically
    (user_a_id < user_b_id) so each unordered pair has exactly one row."""

    __tablename__ = "conversations"
    __table_args__ = (
        UniqueConstraint("user_a_id", "user_b_id", name="uq_conversation_pair"),
        CheckConstraint("user_a_id < user_b_id", name="ck_conversation_canonical_pair"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_a_id: Mapped[str] = mapped_column(String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True)
    user_b_id: Mapped[str] = mapped_column(String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)  # active|closed|blocked
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_activity_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Block(Base):
    __tablename__ = "blocks"
    __table_args__ = (
        UniqueConstraint("blocker_id", "blocked_id", name="uq_block_pair"),
        CheckConstraint("blocker_id <> blocked_id", name="ck_block_not_self"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    blocker_id: Mapped[str] = mapped_column(String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True)
    blocked_id: Mapped[str] = mapped_column(String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class DiscoveryImpression(Base):
    """One shown profile card.  Recent impressions exclude re-showing."""

    __tablename__ = "discovery_impressions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    viewer_id: Mapped[str] = mapped_column(String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True)
    viewed_id: Mapped[str] = mapped_column(String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class OutboxEvent(Base):
    """Transactional outbox row consumed by the worker / notification delivery."""

    __tablename__ = "outbox_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    event_type: Mapped[str] = mapped_column(String(32), index=True)
    aggregate_id: Mapped[str] = mapped_column(String(36), index=True)
    recipient_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)  # pending|processing|sent|failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Report(Base):
    """Safety report record (queue and moderation workflow arrive in Phase 5)."""

    __tablename__ = "reports"
    __table_args__ = (CheckConstraint("reporter_id <> target_user_id", name="ck_report_not_self"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    reporter_id: Mapped[str] = mapped_column(String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True)
    target_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True)
    target_type: Mapped[str] = mapped_column(String(24), default="profile")
    conversation_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True
    )
    reason_code: Mapped[str] = mapped_column(String(24))
    details_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="new", index=True)
    # new | investigating | actioned | dismissed
    risk_score: Mapped[int] = mapped_column(Integer, default=0, index=True)
    assigned_admin_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True
    )
    decided_by_admin_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_code: Mapped[str | None] = mapped_column(String(24), nullable=True)
    # dismissed | no_action | warned | suspended | banned
    resolution_note_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Message(Base):
    """One relayed anonymous-chat message (text body encrypted with the
    sender key; media bytes encrypted before storage)."""

    __tablename__ = "messages"
    __table_args__ = (UniqueConstraint("conversation_id", "seq_no", name="uq_message_conversation_seq"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    conversation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    sender_id: Mapped[str] = mapped_column(String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True)
    seq_no: Mapped[int] = mapped_column(Integer)
    content_type: Mapped[str] = mapped_column(String(16), index=True)  # text|sticker|voice|photo
    body_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    body_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    object_key: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True)
    blur_object_key: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True)
    telegram_file_id_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    mime_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    duration_sec: Mapped[int | None] = mapped_column(Integer, nullable=True)
    emoji: Mapped[str | None] = mapped_column(String(32), nullable=True)
    photo_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    perceptual_hash: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(16), default="sent", index=True)
    # sent | held_consent | held_review | delivered | flagged | rejected | purged
    consent_status: Mapped[str] = mapped_column(String(16), default="not_required", index=True)
    # not_required | pending | accepted | declined
    safety_action: Mapped[str] = mapped_column(String(16), default="none")
    safety_codes: Mapped[list] = mapped_column(JSON, default=list)
    risk_score: Mapped[int] = mapped_column(Integer, default=0)
    purge_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MessageDelivery(Base):
    __tablename__ = "message_deliveries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    message_id: Mapped[str] = mapped_column(String(36), ForeignKey("messages.id", ondelete="CASCADE"), index=True)
    recipient_id: Mapped[str] = mapped_column(String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True)
    telegram_message_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ContactExchange(Base):
    """Username exchange: the value is revealed ONLY after the other side accepts."""

    __tablename__ = "contact_exchanges"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    conversation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    requested_by: Mapped[str] = mapped_column(String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True)
    contact_value_enc: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # pending | accepted | declined | expired
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class GameQuestion(Base):
    """Admin-reviewed question bank row (seed data; managed in Phase 5 panel)."""

    __tablename__ = "game_questions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    category: Mapped[str] = mapped_column(String(24), default="friendly", index=True)
    # friendly | funny | deep | general
    kind: Mapped[str] = mapped_column(String(24), index=True)
    # truth | dare | this_or_that | emoji_guess | two_truths | compatibility
    text: Mapped[str] = mapped_column(Text)
    options: Mapped[list | None] = mapped_column(JSON, nullable=True)
    answer_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)


class GameSession(Base):
    __tablename__ = "game_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    game_type: Mapped[str] = mapped_column(String(24), index=True)
    # bottle | two_truths | this_or_that | compatibility | emoji_guess
    status: Mapped[str] = mapped_column(String(16), default="waiting", index=True)
    # waiting | playing | finished | cancelled
    host_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True)
    conversation_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    room_code: Mapped[str | None] = mapped_column(String(8), unique=True, nullable=True, index=True)
    current_round_no: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class GameParticipant(Base):
    __tablename__ = "game_participants"
    __table_args__ = (
        UniqueConstraint("session_id", "user_id", name="uq_game_participant_user"),
        UniqueConstraint("session_id", "seat_no", name="uq_game_participant_seat"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("game_sessions.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True)
    seat_no: Mapped[int] = mapped_column(Integer)
    is_ready: Mapped[bool] = mapped_column(Boolean, default=False)
    score: Mapped[int] = mapped_column(Integer, default=0)
    left_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class GameRound(Base):
    __tablename__ = "game_rounds"
    __table_args__ = (UniqueConstraint("session_id", "round_no", name="uq_game_round_no"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("game_sessions.id", ondelete="CASCADE"), index=True)
    round_no: Mapped[int] = mapped_column(Integer)
    question_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("game_questions.id", ondelete="SET NULL"), nullable=True
    )
    current_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("app_users.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    # active | finished | skipped
    state: Mapped[dict] = mapped_column(JSON, default=dict)
    answer_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UserBadge(Base):
    __tablename__ = "user_badges"
    __table_args__ = (UniqueConstraint("user_id", "badge_code", name="uq_user_badge"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True)
    badge_code: Mapped[str] = mapped_column(String(48))
    awarded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AdminUser(Base):
    """A bot user granted an admin role (bootstrap: env allowlists)."""

    __tablename__ = "admin_users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("app_users.id", ondelete="CASCADE"), unique=True, index=True
    )
    role: Mapped[str] = mapped_column(String(16), index=True)  # owner|moderator|support
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    totp_secret_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    totp_enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    totp_last_step: Mapped[int] = mapped_column(BigInteger, default=-1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class AdminAuditLog(Base):
    """Append-only record of every privileged action (no message bodies)."""

    __tablename__ = "admin_audit_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    actor_admin_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    actor_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("app_users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    actor_role: Mapped[str] = mapped_column(String(16), default="system", index=True)
    action: Mapped[str] = mapped_column(String(48), index=True)
    target_type: Mapped[str | None] = mapped_column(String(48), nullable=True)
    target_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)


class ModerationAction(Base):
    """One warn/suspend/ban (or restore) decision against a user."""

    __tablename__ = "moderation_actions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    target_user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True
    )
    report_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("reports.id", ondelete="SET NULL"), nullable=True, index=True
    )
    admin_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    action: Mapped[str] = mapped_column(String(24), index=True)
    # warn | suspend | ban | unsuspend | unban
    reason_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Appeal(Base):
    """A suspended/banned user's request for review of a moderation action."""

    __tablename__ = "appeals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True
    )
    moderation_action_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("moderation_actions.id", ondelete="SET NULL"), nullable=True
    )
    report_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("reports.id", ondelete="SET NULL"), nullable=True
    )
    reason_enc: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # pending | accepted | rejected
    decided_by_admin_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Broadcast(Base):
    """Rate-limited announcement queued for delivery by the worker."""

    __tablename__ = "broadcasts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    created_by_admin_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("admin_users.id", ondelete="CASCADE"), index=True
    )
    text_enc: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # pending | sending | sent | failed
    recipient_user_ids: Mapped[list] = mapped_column(JSON, default=list)
    sent_count: Mapped[int] = mapped_column(Integer, default=0)
    delivered_count: Mapped[int] = mapped_column(Integer, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, default=0)
    last_error_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StarInvoice(Base):
    """A purchasable item offered to one user; payload is the internal
    unique key Telegram echoes back in pre-checkout / successful payment."""

    __tablename__ = "star_invoices"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True
    )
    payload: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    product_code: Mapped[str] = mapped_column(String(32), index=True)
    amount_stars: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(8), default="XTR")
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # pending | paid | expired | cancelled | refunded
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StarTransaction(Base):
    """One settled Telegram Stars payment. The unique Telegram charge id is
    the idempotency key: a replayed successful_payment can never grant the
    entitlement twice. user_id is nulled (anonymised) on account deletion
    while the financial row itself is kept (PHASE1 §4.2)."""

    __tablename__ = "star_transactions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    invoice_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("star_invoices.id", ondelete="SET NULL"), nullable=True, index=True
    )
    user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("app_users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    telegram_payment_charge_id: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    provider_payment_charge_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    amount_stars: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(8), default="XTR")
    status: Mapped[str] = mapped_column(String(16), default="completed", index=True)
    # completed | refunded
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Entitlement(Base):
    """A granted premium feature window (or a like-credit balance).

    Safety paths (report/block/delete/appeal) never consult this table.
    """

    __tablename__ = "entitlements"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(32), index=True)
    # premium | visibility_boost | like_credits
    source: Mapped[str] = mapped_column(String(16), default="purchase")
    # purchase | referral | welcome | admin
    source_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    credits_total: Mapped[int] = mapped_column(Integer, default=0)
    credits_used: Mapped[int] = mapped_column(Integer, default=0)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Referral(Base):
    """One invited user. Reward only after real activity + delay + cap
    checks (see ReferralService); revoked when the invited user is banned."""

    __tablename__ = "referrals"
    __table_args__ = (
        UniqueConstraint("referred_user_id", name="uq_referral_referred"),
        CheckConstraint("referrer_user_id <> referred_user_id", name="ck_referral_not_self"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    referrer_user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True
    )
    referred_user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("app_users.id", ondelete="CASCADE"), index=True
    )
    code: Mapped[str] = mapped_column(String(16), index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # pending | qualified | rewarded | rejected | revoked
    welcome_entitlement_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("entitlements.id", ondelete="SET NULL"), nullable=True
    )
    reward_entitlement_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("entitlements.id", ondelete="SET NULL"), nullable=True
    )
    qualified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rewarded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


__all__ = [
    "AdminAuditLog",
    "AdminUser",
    "AppUser",
    "Appeal",
    "Block",
    "Broadcast",
    "City",
    "CityAdjacency",
    "ConsentRecord",
    "ContactExchange",
    "Conversation",
    "DiscoveryImpression",
    "Entitlement",
    "GameParticipant",
    "GameQuestion",
    "GameRound",
    "GameSession",
    "InterestTag",
    "Like",
    "Message",
    "MessageDelivery",
    "ModerationAction",
    "OutboxEvent",
    "PhotoVerification",
    "Preference",
    "ProcessedUpdate",
    "Profile",
    "ProfileInterest",
    "ProfilePhoto",
    "Province",
    "Referral",
    "Report",
    "StarInvoice",
    "StarTransaction",
    "UserBadge",
    "UserIdentity",
]

# Helpful composite index for the discovery query built in Phase 3.
Index("ix_profiles_discovery", Profile.status, Profile.province_code, Profile.city_id)
Index("ix_likes_target_created", Like.target_id, Like.created_at)
Index("ix_impressions_viewer_created", DiscoveryImpression.viewer_id, DiscoveryImpression.created_at)
Index("ix_outbox_status_created", OutboxEvent.status, OutboxEvent.created_at)
Index("ix_reports_status_created", Report.status, Report.created_at)
Index("ix_reports_queue", Report.status, Report.risk_score, Report.created_at)
Index("ix_audit_actor_created", AdminAuditLog.actor_user_id, AdminAuditLog.created_at)
Index("ix_audit_action_created", AdminAuditLog.action, AdminAuditLog.created_at)
Index("ix_appeals_status_created", Appeal.status, Appeal.created_at)
Index("ix_actions_target_created", ModerationAction.target_user_id, ModerationAction.created_at)
Index("ix_messages_conversation_seq", Message.conversation_id, Message.seq_no)
Index("ix_messages_sender_created", Message.sender_id, Message.created_at)
Index("ix_entitlements_user_kind_ends", Entitlement.user_id, Entitlement.kind, Entitlement.ends_at)
Index("ix_star_invoices_user_created", StarInvoice.user_id, StarInvoice.created_at)
Index("ix_star_tx_user_created", StarTransaction.user_id, StarTransaction.created_at)
Index("ix_referrals_referrer_status", Referral.referrer_user_id, Referral.status)
