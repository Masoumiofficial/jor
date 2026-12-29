import io
import random
from datetime import UTC, datetime, timedelta

import pytest
from PIL import Image
from sqlalchemy import select

from dating_bot.domain.errors import DomainError
from dating_bot.repositories.models import DiscoveryImpression
from dating_bot.services.discovery_service import DiscoveryService
from dating_bot.services.photo_service import PhotoService
from dating_bot.services.registration_service import RegistrationService


async def make_user(
    session,
    settings,
    telegram_id: int,
    *,
    nickname: str,
    birth_year: int = 1375,
    gender: str = "female",
    province: str = "tehran",
    city: str = "تهران",
    goal: str = "friendship",
    interests=("music",),
    bio: str | None = "سلام",
    preferences: dict | None = None,
) -> str:
    service = RegistrationService(session, settings)
    user = await service.get_or_create_user(telegram_id)
    await service.accept_consents(user.id)
    await service.set_birth_year(user.id, birth_year)
    await service.set_nickname(user.id, nickname)
    await service.set_gender(user.id, gender)
    found = await service.reference.find_city(province, city)
    assert found is not None, f"city not seeded: {province}/{city}"
    await service.set_location(user.id, province, found.id)
    await service.set_goal(user.id, goal)
    await service.set_interests(user.id, list(interests))
    if bio is not None:
        await service.set_bio(user.id, bio)
    if preferences:
        await service.set_preferences(user.id, **preferences)
    await service.complete_profile(user.id)
    return user.id


def _jpeg() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (80, 64), (80, 120, 200)).save(buffer, format="JPEG")
    return buffer.getvalue()


async def test_score_breakdown_is_transparent(session, settings):
    viewer = await make_user(session, settings, 900001, nickname="بیننده", interests=("music", "travel", "books"))
    target = await make_user(session, settings, 900002, nickname="هدف", interests=("music", "travel"))
    candidate = await DiscoveryService(session, settings).get_next_candidate(viewer, rng=random.Random(1))
    assert candidate is not None and candidate.user_id == target
    assert candidate.score.interests == 35
    assert candidate.score.goal == 25
    assert candidate.score.age == 15
    assert candidate.score.city == 15
    assert candidate.score.activity == 0  # never seen yet
    assert candidate.score.profile_quality == 1  # bio only
    assert candidate.score.total == 91
    assert candidate.common_interest_codes == ("music", "travel")
    assert candidate.primary_photo_key is None  # no photo uploaded


async def test_approved_photo_is_the_card_photo(session, settings, photos_storage, evidence_storage):
    viewer = await make_user(session, settings, 900011, nickname="بیننده۲")
    target = await make_user(session, settings, 900012, nickname="عکس‌دار")
    photos = PhotoService(session, settings, photos_storage, evidence_storage)
    photo = await photos.upload_profile_photo(target, _jpeg())
    candidate = await DiscoveryService(session, settings).get_next_candidate(viewer, rng=random.Random(1))
    assert candidate is not None and candidate.primary_photo_key is None  # pending is not public
    await photos.decide_profile_photo(photo.id, approve=True)
    # Backdate the impression so the same target can be shown again in this test.
    rows = (await session.scalars(select(DiscoveryImpression))).all()
    for row in rows:
        row.created_at = datetime.now(UTC) - timedelta(days=31)
    await session.commit()
    candidate = await DiscoveryService(session, settings).get_next_candidate(viewer, rng=random.Random(1))
    assert candidate is not None and candidate.primary_photo_key == photo.object_key
    assert candidate.score.profile_quality == 3  # approved photo (2) + bio (1)


async def test_reciprocal_gender_and_goal_filters(session, settings):
    viewer = await make_user(
        session, settings, 900021, nickname="بیننده۳", gender="female",
        preferences={"seeking_gender": "male", "seeking_goal": "marriage"},
    )
    await make_user(session, settings, 900022, nickname="زن", gender="female", goal="marriage")
    await make_user(
        session, settings, 900023, nickname="مرد ناهماهنگ", gender="male", goal="marriage",
        preferences={"seeking_gender": "male"},
    )
    wanted = await make_user(session, settings, 900024, nickname="مرد مناسب", gender="male", goal="marriage")
    candidate = await DiscoveryService(session, settings).get_next_candidate(viewer, rng=random.Random(2))
    assert candidate is not None and candidate.user_id == wanted


async def test_age_preference_filter(session, settings):
    viewer = await make_user(
        session, settings, 900031, nickname="بیننده۴",
        preferences={"age_min": 25, "age_max": 35},
    )
    await make_user(session, settings, 900032, nickname="چهل‌ساله", birth_year=1365)
    wanted = await make_user(session, settings, 900033, nickname="بیست‌وشش", birth_year=1379)
    candidate = await DiscoveryService(session, settings).get_next_candidate(viewer, rng=random.Random(3))
    assert candidate is not None and candidate.user_id == wanted


async def test_city_modes_same_city_and_adjacent(session, settings):
    viewer = await make_user(
        session, settings, 900041, nickname="تهرانی", preferences={"city_mode": "adjacent"}
    )
    await make_user(session, settings, 900042, nickname="مشهدی", province="razavi_khorasan", city="مشهد")
    wanted = await make_user(session, settings, 900043, nickname="کرجی", province="alborz", city="کرج")
    candidate = await DiscoveryService(session, settings).get_next_candidate(viewer, rng=random.Random(4))
    assert candidate is not None and candidate.user_id == wanted
    assert candidate.score.city == 12  # adjacent tier of 15


async def test_impression_prevents_repeat_until_ttl(session, settings):
    viewer = await make_user(session, settings, 900051, nickname="بیننده۵")
    target = await make_user(session, settings, 900052, nickname="تنها")
    service = DiscoveryService(session, settings)
    first = await service.get_next_candidate(viewer, rng=random.Random(5))
    assert first is not None and first.user_id == target
    assert await service.get_next_candidate(viewer, rng=random.Random(5)) is None
    rows = (await session.scalars(select(DiscoveryImpression))).all()
    assert len(rows) == 1
    rows[0].created_at = datetime.now(UTC) - timedelta(days=31)
    await session.commit()
    again = await service.get_next_candidate(viewer, rng=random.Random(5))
    assert again is not None and again.user_id == target


async def test_incomplete_viewer_cannot_discover(session, settings):
    service = RegistrationService(session, settings)
    user = await service.get_or_create_user(900061)
    with pytest.raises(DomainError) as excinfo:
        await DiscoveryService(session, settings).get_next_candidate(user.id, rng=random.Random(6))
    assert excinfo.value.code == "profile_not_active"
