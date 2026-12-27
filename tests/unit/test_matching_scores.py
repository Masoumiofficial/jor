from datetime import UTC, datetime, timedelta

import pytest

from dating_bot.domain.errors import ValidationError
from dating_bot.domain.validation import validate_intro_message
from dating_bot.services.discovery_service import (
    ScoreWeights,
    activity_points,
    age_points,
    city_mode_allows,
    city_points,
    compute_match_score,
    exploration_weight,
    goal_points,
    interest_points,
    quality_points,
)

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)


def test_interest_points_use_overlap_coefficient():
    assert interest_points(2, viewer_count=3, target_count=2, weight=35) == 35
    assert interest_points(1, viewer_count=4, target_count=4, weight=35) == 9
    assert interest_points(0, viewer_count=3, target_count=3, weight=35) == 0


def test_goal_points():
    assert goal_points("friendship", "friendship", None, None, 25) == 25
    assert goal_points("friendship", "marriage", None, "friendship", 25) == 12
    assert goal_points("friendship", "marriage", None, None, 25) == 10
    assert goal_points("friendship", "marriage", "marriage", "friendship", 25) == 0


def test_age_and_city_points():
    assert age_points(30, 30, 15) == 15
    assert age_points(30, 35, 15) == 10
    assert age_points(30, 50, 15) == 0
    assert city_points(1, 1, "tehran", "tehran", set(), 15) == 15
    assert city_points(1, 2, "tehran", "alborz", {(1, 2)}, 15) == 12
    assert city_points(1, 2, "tehran", "tehran", set(), 15) == 8
    assert city_points(1, 2, "tehran", "fars", set(), 15) == 2


def test_activity_and_quality_points():
    assert activity_points(NOW, 5, now=NOW) == 5
    assert activity_points(NOW - timedelta(days=10), 5, now=NOW) == 2
    assert activity_points(None, 5, now=NOW) == 0
    assert quality_points(has_approved_photo=True, photo_verified=True, bio_present=True, weight=5) == 5
    assert quality_points(has_approved_photo=False, photo_verified=False, bio_present=True, weight=5) == 1
    assert quality_points(has_approved_photo=False, photo_verified=False, bio_present=False, weight=5) == 0


def test_compute_match_score_total():
    score = compute_match_score(
        viewer_interests={"music", "travel", "books"},
        target_interests={"music", "travel"},
        viewer_goal="friendship",
        target_goal="friendship",
        viewer_seeking_goal=None,
        target_seeking_goal=None,
        viewer_age=30,
        target_age=30,
        viewer_city_id=1,
        target_city_id=1,
        viewer_province="tehran",
        target_province="tehran",
        adjacent_pairs=set(),
        target_last_seen_at=NOW,
        has_approved_photo=True,
        photo_verified=False,
        bio_present=True,
        weights=ScoreWeights(),
        now=NOW,
    )
    assert (score.interests, score.goal, score.age, score.city, score.activity, score.profile_quality) == (
        35, 25, 15, 15, 5, 3,
    )
    assert score.total == 98


def test_exploration_boosts_new_and_penalises_seen():
    new = exploration_weight(50, target_created_at=NOW, impression_count=0, now=NOW)
    old = exploration_weight(50, target_created_at=NOW - timedelta(days=90), impression_count=0, now=NOW)
    seen = exploration_weight(50, target_created_at=NOW, impression_count=20, now=NOW)
    assert new > old
    assert new > seen


def test_city_mode_allows():
    pairs = {(1, 2)}
    assert city_mode_allows("same_city", owner_city_id=1, owner_province="tehran", candidate_city_id=1, candidate_province="tehran", adjacent_pairs=pairs)
    assert not city_mode_allows("same_city", owner_city_id=1, owner_province="tehran", candidate_city_id=2, candidate_province="alborz", adjacent_pairs=pairs)
    assert city_mode_allows("adjacent", owner_city_id=1, owner_province="tehran", candidate_city_id=2, candidate_province="alborz", adjacent_pairs=pairs)
    assert city_mode_allows("same_province", owner_city_id=1, owner_province="tehran", candidate_city_id=9, candidate_province="tehran", adjacent_pairs=pairs)
    assert city_mode_allows("outside_only", owner_city_id=1, owner_province="tehran", candidate_city_id=99, candidate_province="outside_iran", adjacent_pairs=pairs)
    assert not city_mode_allows("outside_only", owner_city_id=1, owner_province="tehran", candidate_city_id=2, candidate_province="alborz", adjacent_pairs=pairs)


def test_intro_message_validation():
    assert validate_intro_message("سلام! خوشحالم که آشنا می‌شویم.") == "سلام! خوشحالم که آشنا می‌شویم."
    for bad in ("", "x" * 241, "به من در https://example.com پیام بده", "شماره‌ام 09123456789 است", "6037 9911 1234 5678"):
        with pytest.raises(ValidationError):
            validate_intro_message(bad)
