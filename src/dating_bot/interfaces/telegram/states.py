from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class Onboarding(StatesGroup):
    consent = State()
    birth_year = State()
    nickname = State()
    gender = State()
    province = State()
    city = State()
    goal = State()
    interests = State()
    bio = State()
    photo_choice = State()
    photo_upload = State()
    verification_upload = State()
    pref_age = State()
    pref_city = State()
    pref_gender = State()
    pref_goal = State()
    review = State()


class Discovery(StatesGroup):
    browsing = State()
    awaiting_intro = State()
    report_reason = State()


class Chat(StatesGroup):
    in_chat = State()
    awaiting_contact = State()
    report_reason = State()


class Game(StatesGroup):
    in_game = State()
    awaiting_room_code = State()


class ProfileEdit(StatesGroup):
    nickname = State()
    bio = State()
    interests = State()
    photo_upload = State()
    verification_upload = State()
    delete_confirm = State()


class AdminPanel(StatesGroup):
    awaiting_totp_code = State()
    awaiting_totp_enroll_code = State()
    awaiting_action_reason = State()
    awaiting_message_search = State()
    awaiting_broadcast_text = State()
    awaiting_export_reason = State()


class Appeal(StatesGroup):
    awaiting_reason = State()
