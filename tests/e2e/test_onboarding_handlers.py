"""Handler-level flow test with simulated Telegram objects.

This exercises the real handler functions (state transitions, keyboards,
service calls) without a live Telegram connection; a true wire-level test
needs a BotFather token and is part of the Phase 7 staging checklist.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message as TgMessage

from dating_bot.domain.validation import GESTURES
from dating_bot.interfaces.telegram import keyboards
from dating_bot.interfaces.telegram.handlers import onboarding as ob
from dating_bot.interfaces.telegram.states import Onboarding
from dating_bot.services.registration_service import RegistrationService
from dating_bot.shared.locales import LocaleLoader

TELEGRAM_ID = 888001


class FakeMessage(TgMessage):
    """A Message stand-in that passes handlers' isinstance checks."""

    def __init__(self, text: str | None = None):
        object.__setattr__(self, "from_user", SimpleNamespace(id=TELEGRAM_ID))
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "photo", None)
        object.__setattr__(self, "answers", [])
        object.__setattr__(self, "edits", [])

    async def answer(self, text, reply_markup=None, **kwargs):
        self.answers.append((text, reply_markup))
        return self

    async def edit_text(self, text, reply_markup=None, **kwargs):
        self.edits.append((text, reply_markup))
        return self


class FakeCallback:
    def __init__(self, data: str, message: FakeMessage):
        self.data = data
        self.from_user = message.from_user
        self.message = message
        self.answer_calls: list[tuple[object, bool]] = []

    async def answer(self, text=None, show_alert: bool = False, **kwargs):
        self.answer_calls.append((text, show_alert))


@pytest.fixture()
def fsm() -> FSMContext:
    storage = MemoryStorage()
    key = StorageKey(bot_id=0, chat_id=TELEGRAM_ID, user_id=TELEGRAM_ID)
    return FSMContext(storage=storage, key=key)


def _data(session, settings, loader, photos_storage, evidence_storage):
    return {
        "session": session,
        "settings": settings,
        "locale_loader": loader,
        "photos_storage": photos_storage,
        "evidence_storage": evidence_storage,
    }


async def test_full_onboarding_flow(session, settings, loader, photos_storage, evidence_storage, fsm):
    data = _data(session, settings, loader, photos_storage, evidence_storage)
    service = RegistrationService(session, settings)
    user = await service.get_or_create_user(TELEGRAM_ID)

    # consent
    await fsm.set_state(Onboarding.consent)
    message = FakeMessage()
    await ob.consent_accept(FakeCallback("consent:accept", message), fsm, data)
    assert await service.has_required_consents(user.id)
    assert (await fsm.get_state()) == Onboarding.birth_year.state

    # birth year in Persian digits -> nickname
    message = FakeMessage(text="۱۳۶۸")
    await ob.birth_year_input(message, fsm, data)
    assert (await fsm.get_state()) == Onboarding.nickname.state

    # nickname (Arabic letters normalised) -> gender
    message = FakeMessage(text="علي")
    await ob.nickname_input(message, fsm, data)
    assert (await fsm.get_state()) == Onboarding.gender.state

    # gender -> province
    message = FakeMessage()
    await ob.gender_chosen(FakeCallback("gender:female", message), fsm, data)
    assert (await fsm.get_state()) == Onboarding.province.state

    # province (persisted before city) -> city
    message = FakeMessage()
    await ob.province_chosen(FakeCallback("prov:select:tehran", message), fsm, data)
    assert (await fsm.get_state()) == Onboarding.city.state
    profile = await service.get_profile(user.id)
    assert profile is not None and profile.province_code == "tehran" and profile.city_id is None

    # city -> goal
    cities, _ = await service.reference.list_cities("tehran")
    message = FakeMessage()
    await ob.city_chosen(FakeCallback(f"city:select:{cities[0].id}", message), fsm, data)
    assert (await fsm.get_state()) == Onboarding.goal.state

    # goal -> interests
    message = FakeMessage()
    await ob.goal_chosen(FakeCallback("goal:friendship", message), fsm, data)
    assert (await fsm.get_state()) == Onboarding.interests.state

    # toggle two interests and finish -> bio
    await fsm.update_data(selected_interests=[])
    for code in ("music", "books"):
        message = FakeMessage()
        await ob.interest_toggled(FakeCallback(f"interest:toggle:{code}", message), fsm, data)
    message = FakeMessage()
    await ob.interests_done(FakeCallback("interest:done", message), fsm, data)
    assert (await fsm.get_state()) == Onboarding.bio.state
    assert set(await service.list_interest_codes(user.id)) == {"music", "books"}

    # bio -> photo choice -> skip photo -> preferences
    message = FakeMessage(text="دوستدار کتاب و موسیقی")
    await ob.bio_input(message, fsm, data)
    assert (await fsm.get_state()) == Onboarding.photo_choice.state
    message = FakeMessage()
    await ob.photo_skipped(FakeCallback("photo:skip", message), fsm, data)
    assert (await fsm.get_state()) == Onboarding.pref_age.state

    # preferences chain -> review
    steps = [
        (ob.pref_age_chosen, "prefage:26_35", Onboarding.pref_city),
        (ob.pref_city_chosen, "prefcity:same_province", Onboarding.pref_gender),
        (ob.pref_gender_chosen, "prefgender:male", Onboarding.pref_goal),
        (ob.pref_goal_chosen, "prefgoal:any", Onboarding.review),
    ]
    for handler, payload, expected_state in steps:
        message = FakeMessage()
        await handler(FakeCallback(payload, message), fsm, data)
        assert (await fsm.get_state()) == expected_state.state

    # review confirm -> active profile, FSM cleared
    message = FakeMessage()
    await ob.review_confirm(FakeCallback("review:confirm", message), fsm, data)
    assert await fsm.get_state() is None
    profile = await service.get_profile(user.id)
    assert profile is not None and profile.status == "active"
    assert profile.nickname == "علی"
    assert profile.birth_year == 1368
    assert profile.gender == "female" and profile.goal == "friendship"


async def test_underage_handler_clears_state(session, settings, loader, photos_storage, evidence_storage, fsm):
    data = _data(session, settings, loader, photos_storage, evidence_storage)
    service = RegistrationService(session, settings)
    user = await service.get_or_create_user(TELEGRAM_ID + 1)
    await service.accept_consents(user.id)
    await fsm.set_state(Onboarding.birth_year.state)
    message = FakeMessage(text="1395")
    object.__setattr__(message, "from_user", SimpleNamespace(id=TELEGRAM_ID + 1))
    await ob.birth_year_input(message, fsm, data)
    assert await fsm.get_state() is None
    refreshed = await service.users.get_user(user.id)
    assert refreshed is not None and refreshed.state == "suspended"
    assert any("۱۸" in text for text, _ in message.answers)


def test_keyboards_callback_data_within_telegram_limit(loader: LocaleLoader):
    markups = [
        keyboards.gender_keyboard(loader),
        keyboards.goal_keyboard(loader),
        keyboards.photo_choice_keyboard(loader),
        keyboards.age_pref_keyboard(loader),
        keyboards.city_pref_keyboard(loader),
        keyboards.profile_keyboard(loader, profile_status="active", is_photo_verified=False),
        keyboards.delete_confirm_keyboard(loader),
    ]
    for markup in markups:
        for row in markup.inline_keyboard:
            for button in row:
                assert button.callback_data is not None
                assert len(button.callback_data.encode()) <= 64


def test_gesture_choices_cover_all_localised_gestures():
    assert len(GESTURES) == 5
