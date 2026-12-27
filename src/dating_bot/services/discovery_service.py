"""Discovery candidate selection and transparent match scoring (Phase 3).

Hard filters (safety, preferences, blocks, recent impressions) run first.
Survivors are scored with the published weights (PHASE1 §4.5) and picked
with an exploration-weighted random choice so new/low-impression profiles
get a fair chance instead of a pure top-score feed.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from dating_bot.domain.errors import DomainError
from dating_bot.infrastructure.config import Settings
from dating_bot.repositories.discovery import MatchingRepository
from dating_bot.repositories.models import AppUser, Preference, Profile
from dating_bot.repositories.reference import ReferenceRepository
from dating_bot.repositories.users import UserRepository
from dating_bot.shared.persian import jalali_year_now


@dataclass(frozen=True)
class ScoreWeights:
    interests: int = 35
    goal: int = 25
    age: int = 15
    city: int = 15
    activity: int = 5
    profile_quality: int = 5

    @classmethod
    def from_settings(cls, settings: Settings) -> ScoreWeights:
        return cls(
            interests=settings.match_weight_interests,
            goal=settings.match_weight_goal,
            age=settings.match_weight_age,
            city=settings.match_weight_city,
            activity=settings.match_weight_activity,
            profile_quality=settings.match_weight_profile_quality,
        )


@dataclass(frozen=True)
class MatchScore:
    interests: int
    goal: int
    age: int
    city: int
    activity: int
    profile_quality: int

    @property
    def total(self) -> int:
        return self.interests + self.goal + self.age + self.city + self.activity + self.profile_quality


def approx_age(birth_year: int | None, *, current_jalali_year: int | None = None) -> int | None:
    if birth_year is None:
        return None
    return (current_jalali_year or jalali_year_now()) - birth_year


def interest_points(common: int, viewer_count: int, target_count: int, weight: int) -> int:
    if common <= 0 or viewer_count <= 0 or target_count <= 0:
        return 0
    return round(weight * common / min(viewer_count, target_count))


def goal_points(
    viewer_goal: str | None,
    target_goal: str | None,
    viewer_seeking: str | None,
    target_seeking: str | None,
    weight: int,
) -> int:
    if viewer_goal and target_goal and viewer_goal == target_goal:
        return weight
    if not viewer_seeking and not target_seeking:
        return round(weight * 0.4)
    if not viewer_seeking or not target_seeking:
        return round(weight * 0.5)
    return 0


def age_points(viewer_age: int | None, target_age: int | None, weight: int) -> int:
    if viewer_age is None or target_age is None:
        return 0
    diff = abs(viewer_age - target_age)
    return round(weight * max(0.0, 1.0 - diff / 15.0))


def _canonical_city_pair(a: int | None, b: int | None) -> tuple[int, int] | None:
    if a is None or b is None:
        return None
    return (a, b) if a < b else (b, a)


def city_points(
    viewer_city_id: int | None,
    target_city_id: int | None,
    viewer_province: str | None,
    target_province: str | None,
    adjacent_pairs: set[tuple[int, int]],
    weight: int,
) -> int:
    if viewer_city_id is not None and viewer_city_id == target_city_id:
        return weight
    pair = _canonical_city_pair(viewer_city_id, target_city_id)
    if pair is not None and pair in adjacent_pairs:
        return round(weight * 0.8)
    if viewer_province and viewer_province == target_province:
        return round(weight * 0.53)
    return round(weight * 0.13)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def activity_points(last_seen_at: datetime | None, weight: int, *, now: datetime | None = None) -> int:
    seen = _as_utc(last_seen_at)
    if seen is None:
        return 0
    days = ((now or datetime.now(UTC)) - seen).days
    if days <= 1:
        return weight
    if days <= 7:
        return round(weight * 0.8)
    if days <= 30:
        return round(weight * 0.4)
    return 0


def quality_points(
    *, has_approved_photo: bool, photo_verified: bool, bio_present: bool, weight: int
) -> int:
    raw = (2 if has_approved_photo else 0) + (2 if photo_verified else 0) + (1 if bio_present else 0)
    return round(weight * raw / 5)


def exploration_weight(
    score_total: int,
    *,
    target_created_at: datetime | None,
    impression_count: int,
    now: datetime | None = None,
) -> float:
    """Higher score helps, but new and rarely-seen profiles get a boost."""
    weight = 1.0 + max(score_total, 0) / 25.0
    created = _as_utc(target_created_at)
    if created is not None:
        age_days = ((now or datetime.now(UTC)) - created).days
        if age_days <= 14:
            weight *= 1.8
        elif age_days <= 30:
            weight *= 1.3
    weight /= 1.0 + max(impression_count, 0) * 0.15
    return max(weight, 0.05)


def gender_allows(seeking: str | None, candidate_gender: str | None) -> bool:
    return seeking in (None, "any") or candidate_gender == seeking


def age_allows(age: int | None, minimum: int | None, maximum: int | None) -> bool:
    if minimum is None or maximum is None:
        return True
    return age is not None and minimum <= age <= maximum


def city_mode_allows(
    mode: str | None,
    *,
    owner_city_id: int | None,
    owner_province: str | None,
    candidate_city_id: int | None,
    candidate_province: str | None,
    adjacent_pairs: set[tuple[int, int]],
) -> bool:
    if mode in (None, "anywhere"):
        return True
    if mode == "same_city":
        return owner_city_id is not None and owner_city_id == candidate_city_id
    if mode == "adjacent":
        if owner_city_id is not None and owner_city_id == candidate_city_id:
            return True
        pair = _canonical_city_pair(owner_city_id, candidate_city_id)
        return pair is not None and pair in adjacent_pairs
    if mode == "same_province":
        return owner_province is not None and owner_province == candidate_province
    if mode == "outside_only":
        return candidate_province == "outside_iran"
    return True


def compute_match_score(
    *,
    viewer_interests: set[str],
    target_interests: set[str],
    viewer_goal: str | None,
    target_goal: str | None,
    viewer_seeking_goal: str | None,
    target_seeking_goal: str | None,
    viewer_age: int | None,
    target_age: int | None,
    viewer_city_id: int | None,
    target_city_id: int | None,
    viewer_province: str | None,
    target_province: str | None,
    adjacent_pairs: set[tuple[int, int]],
    target_last_seen_at: datetime | None,
    has_approved_photo: bool,
    photo_verified: bool,
    bio_present: bool,
    weights: ScoreWeights,
    now: datetime | None = None,
) -> MatchScore:
    common = len(viewer_interests & target_interests)
    return MatchScore(
        interests=interest_points(common, len(viewer_interests), len(target_interests), weights.interests),
        goal=goal_points(viewer_goal, target_goal, viewer_seeking_goal, target_seeking_goal, weights.goal),
        age=age_points(viewer_age, target_age, weights.age),
        city=city_points(
            viewer_city_id, target_city_id, viewer_province, target_province, adjacent_pairs, weights.city
        ),
        activity=activity_points(target_last_seen_at, weights.activity, now=now),
        profile_quality=quality_points(
            has_approved_photo=has_approved_photo,
            photo_verified=photo_verified,
            bio_present=bio_present,
            weight=weights.profile_quality,
        ),
    )


@dataclass(frozen=True)
class CandidateView:
    profile: Profile
    target_user: AppUser
    age: int | None
    score: MatchScore
    common_interest_codes: tuple[str, ...]
    target_interest_codes: tuple[str, ...]
    primary_photo_key: str | None

    @property
    def user_id(self) -> str:
        return self.profile.user_id


class DiscoveryService:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.users = UserRepository(session, settings)
        self.matching = MatchingRepository(session)
        self.reference = ReferenceRepository(session)

    async def get_next_candidate(
        self, viewer_id: str, *, rng: random.Random | None = None
    ) -> CandidateView | None:
        viewer_profile = await self.users.get_profile(viewer_id)
        viewer_user = await self.users.get_user(viewer_id)
        if viewer_user is None:
            raise DomainError("account_not_found")
        if viewer_profile is None or viewer_profile.status != "active":
            raise DomainError("profile_not_active")
        viewer_age = approx_age(viewer_profile.birth_year)
        if viewer_age is None:
            raise DomainError("profile_not_active")

        viewer_interests = set(await self.users.list_interest_codes(viewer_id))
        viewer_pref = await self.users.get_preference(viewer_id)
        adjacent_pairs = await self.reference.list_adjacent_pairs()
        weights = ScoreWeights.from_settings(self.settings)
        now = datetime.now(UTC)
        since = now - timedelta(days=self.settings.discovery_impression_ttl_days)
        from dating_bot.repositories.payments import PaymentRepository

        payments = PaymentRepository(self.session)
        boosted_ids = await payments.list_users_with_active_kind("visibility_boost", now)
        verified_only = bool(getattr(viewer_pref, "only_photo_verified", False)) and bool(
            await payments.has_active_kind(viewer_id, "premium", now)
        )
        rows = await self.matching.list_candidate_profiles(
            viewer_id, since=_as_utc(since) or since, limit=self.settings.discovery_shortlist_limit
        )

        # Pass 1: hard filters only (profile/preference data already loaded).
        eligible: list[tuple[Profile, AppUser, Preference | None, int | None]] = []
        for target_profile, target_user, target_pref in rows:
            target_id = target_profile.user_id
            if not gender_allows(
                viewer_pref.seeking_gender if viewer_pref else None, target_profile.gender
            ):
                continue
            if not gender_allows(
                target_pref.seeking_gender if target_pref else None, viewer_profile.gender
            ):
                continue
            target_age = approx_age(target_profile.birth_year)
            if viewer_pref and not age_allows(target_age, viewer_pref.age_min, viewer_pref.age_max):
                continue
            if target_pref and not age_allows(viewer_age, target_pref.age_min, target_pref.age_max):
                continue
            if viewer_pref and viewer_pref.seeking_goal and viewer_pref.seeking_goal != target_profile.goal:
                continue
            if target_pref and target_pref.seeking_goal and target_pref.seeking_goal != viewer_profile.goal:
                continue
            if not city_mode_allows(
                viewer_pref.city_mode if viewer_pref else None,
                owner_city_id=viewer_profile.city_id,
                owner_province=viewer_profile.province_code,
                candidate_city_id=target_profile.city_id,
                candidate_province=target_profile.province_code,
                adjacent_pairs=adjacent_pairs,
            ):
                continue
            if not city_mode_allows(
                target_pref.city_mode if target_pref else None,
                owner_city_id=target_profile.city_id,
                owner_province=target_profile.province_code,
                candidate_city_id=viewer_profile.city_id,
                candidate_province=viewer_profile.province_code,
                adjacent_pairs=adjacent_pairs,
            ):
                continue

            if verified_only and not target_profile.is_photo_verified:
                continue
            eligible.append((target_profile, target_user, target_pref, target_age))

        # Pass 2: one batched query each for interests/photos/impressions
        # (Phase 8; replaces up to 3 queries per candidate).
        eligible_ids = [profile.user_id for profile, _user, _pref, _age in eligible]
        interests_map = await self.matching.list_interest_codes_for_users(eligible_ids)
        photos_map = await self.matching.list_approved_photos_for_users(eligible_ids)
        impressions_map = await self.matching.count_impressions_for_users(eligible_ids)

        scored: list[tuple[float, CandidateView]] = []
        for target_profile, target_user, target_pref, target_age in eligible:
            target_id = target_profile.user_id
            target_interests = set(interests_map.get(target_id, ()))
            approved = photos_map.get(target_id, [])
            primary = next((p for p in approved if p.is_primary), approved[0] if approved else None)
            score = compute_match_score(
                viewer_interests=viewer_interests,
                target_interests=target_interests,
                viewer_goal=viewer_profile.goal,
                target_goal=target_profile.goal,
                viewer_seeking_goal=viewer_pref.seeking_goal if viewer_pref else None,
                target_seeking_goal=target_pref.seeking_goal if target_pref else None,
                viewer_age=viewer_age,
                target_age=target_age,
                viewer_city_id=viewer_profile.city_id,
                target_city_id=target_profile.city_id,
                viewer_province=viewer_profile.province_code,
                target_province=target_profile.province_code,
                adjacent_pairs=adjacent_pairs,
                target_last_seen_at=target_user.last_seen_at,
                has_approved_photo=primary is not None,
                photo_verified=target_profile.is_photo_verified,
                bio_present=bool(target_profile.bio),
                weights=weights,
                now=now,
            )
            impressions = impressions_map.get(target_id, 0)
            view = CandidateView(
                profile=target_profile,
                target_user=target_user,
                age=target_age,
                score=score,
                common_interest_codes=tuple(sorted(viewer_interests & target_interests)),
                target_interest_codes=tuple(sorted(target_interests)),
                primary_photo_key=primary.object_key if primary else None,
            )
            weight = exploration_weight(
                score.total,
                target_created_at=target_user.created_at,
                impression_count=impressions,
                now=now,
            )
            if target_id in boosted_ids:
                # Paid visibility only reweights among already-eligible
                # candidates; it never bypasses a hard safety filter.
                weight *= float(self.settings.boost_weight_multiplier)
            scored.append((weight, view))

        if not scored:
            return None
        chosen = (rng or random.Random()).choices(
            [view for _, view in scored], weights=[weight for weight, _ in scored], k=1
        )[0]
        await self.matching.add_impression(viewer_id, chosen.user_id)
        await self.session.commit()
        return chosen
