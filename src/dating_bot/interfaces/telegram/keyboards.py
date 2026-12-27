"""Inline keyboards.  All labels come from locale files; callback data is
short ASCII (Telegram callback limit is 64 bytes)."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from dating_bot.domain.enums import CityMode, Gender, RelationshipGoal, SeekingGender
from dating_bot.shared.locales import LocaleLoader


def _btn(text: str, callback_data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=callback_data)


def _markup(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for row in rows:
        builder.row(*row)
    return builder.as_markup()


def back_keyboard(loader: LocaleLoader, locale: str = "fa") -> InlineKeyboardMarkup:
    return _markup([[_btn(loader.t("common.back", locale), "nav:back")]])


def consent_keyboard(loader: LocaleLoader, locale: str = "fa") -> InlineKeyboardMarkup:
    return _markup([[_btn(loader.t("consent.accept", locale), "consent:accept")]])


def gender_keyboard(loader: LocaleLoader, locale: str = "fa") -> InlineKeyboardMarkup:
    rows = [
        [
            _btn(loader.t("gender.female", locale), f"gender:{Gender.FEMALE.value}"),
            _btn(loader.t("gender.male", locale), f"gender:{Gender.MALE.value}"),
        ],
        [
            _btn(loader.t("gender.other", locale), f"gender:{Gender.OTHER.value}"),
            _btn(loader.t("gender.undisclosed", locale), f"gender:{Gender.UNDISCLOSED.value}"),
        ],
        [_btn(loader.t("common.back", locale), "nav:back")],
    ]
    return _markup(rows)


def goal_keyboard(loader: LocaleLoader, locale: str = "fa") -> InlineKeyboardMarkup:
    order = [RelationshipGoal.FRIENDSHIP, RelationshipGoal.SERIOUS, RelationshipGoal.MARRIAGE, RelationshipGoal.COMPANIONSHIP]
    rows = [[_btn(loader.t(f"goal.{goal.value}", locale), f"goal:{goal.value}")] for goal in order]
    rows.append([_btn(loader.t("common.back", locale), "nav:back")])
    return _markup(rows)


def paged_keyboard(
    loader: LocaleLoader,
    items: list[tuple[str, str]],
    *,
    page: int,
    total_pages: int,
    select_prefix: str,
    page_prefix: str,
    locale: str = "fa",
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(items), 2):
        rows.append([_btn(label, f"{select_prefix}:{value}") for value, label in items[i : i + 2]])
    if total_pages > 1:
        nav: list[InlineKeyboardButton] = []
        if page > 0:
            nav.append(_btn("◀", f"{page_prefix}:{page - 1}"))
        nav.append(_btn(f"{page + 1}/{total_pages}", f"{page_prefix}:{page}"))
        if page < total_pages - 1:
            nav.append(_btn("▶", f"{page_prefix}:{page + 1}"))
        rows.append(nav)
    rows.append([_btn(loader.t("common.back", locale), "nav:back")])
    return _markup(rows)


def interests_keyboard(
    loader: LocaleLoader,
    items: list[tuple[str, str]],
    selected: set[str],
    locale: str = "fa",
) -> InlineKeyboardMarkup:
    rows = [
        [_btn(("✓ " if code in selected else "") + label, f"interest:toggle:{code}")]
        for code, label in items
    ]
    rows.append([_btn(loader.t("common.done", locale), "interest:done")])
    rows.append([_btn(loader.t("common.back", locale), "nav:back")])
    return _markup(rows)


def bio_keyboard(loader: LocaleLoader, locale: str = "fa") -> InlineKeyboardMarkup:
    return _markup(
        [
            [_btn(loader.t("common.skip", locale), "bio:skip")],
            [_btn(loader.t("common.back", locale), "nav:back")],
        ]
    )


def photo_choice_keyboard(loader: LocaleLoader, locale: str = "fa") -> InlineKeyboardMarkup:
    return _markup(
        [
            [_btn(loader.t("profile.edit_photo", locale), "photo:upload")],
            [_btn(loader.t("step.photo.verify_start", locale), "photo:verify")],
            [_btn(loader.t("common.skip", locale), "photo:skip")],
            [_btn(loader.t("common.back", locale), "nav:back")],
        ]
    )


def age_pref_keyboard(loader: LocaleLoader, locale: str = "fa") -> InlineKeyboardMarkup:
    presets = ["18_25", "26_35", "36_50", "50_plus", "any"]
    rows = [[_btn(loader.t(f"pref.age_{preset}", locale), f"prefage:{preset}")] for preset in presets]
    rows.append([_btn(loader.t("common.back", locale), "nav:back")])
    return _markup(rows)


def city_pref_keyboard(loader: LocaleLoader, locale: str = "fa") -> InlineKeyboardMarkup:
    order = [CityMode.SAME_CITY, CityMode.ADJACENT, CityMode.SAME_PROVINCE, CityMode.ANYWHERE, CityMode.OUTSIDE_ONLY]
    rows = [[_btn(loader.t(f"pref.city_{mode.value}", locale), f"prefcity:{mode.value}")] for mode in order]
    rows.append([_btn(loader.t("common.back", locale), "nav:back")])
    return _markup(rows)


def seeking_gender_keyboard(loader: LocaleLoader, locale: str = "fa") -> InlineKeyboardMarkup:
    rows = [
        [_btn(loader.t("common.any", locale), f"prefgender:{SeekingGender.ANY.value}")],
        [
            _btn(loader.t("gender.female", locale), f"prefgender:{SeekingGender.FEMALE.value}"),
            _btn(loader.t("gender.male", locale), f"prefgender:{SeekingGender.MALE.value}"),
        ],
        [_btn(loader.t("common.back", locale), "nav:back")],
    ]
    return _markup(rows)


def goal_pref_keyboard(loader: LocaleLoader, locale: str = "fa") -> InlineKeyboardMarkup:
    order = [RelationshipGoal.FRIENDSHIP, RelationshipGoal.SERIOUS, RelationshipGoal.MARRIAGE, RelationshipGoal.COMPANIONSHIP]
    rows = [[_btn(loader.t("common.any", locale), "prefgoal:any")]]
    rows += [[_btn(loader.t(f"goal.{goal.value}", locale), f"prefgoal:{goal.value}")] for goal in order]
    rows.append([_btn(loader.t("common.back", locale), "nav:back")])
    return _markup(rows)


def review_keyboard(loader: LocaleLoader, locale: str = "fa") -> InlineKeyboardMarkup:
    return _markup(
        [
            [_btn(loader.t("common.confirm", locale), "review:confirm")],
            [_btn(loader.t("common.back", locale), "nav:back")],
        ]
    )


def resume_keyboard(loader: LocaleLoader, locale: str = "fa") -> InlineKeyboardMarkup:
    return _markup([[_btn(loader.t("profile.resume", locale), "nav:resume")]])


def profile_keyboard(
    loader: LocaleLoader,
    *,
    profile_status: str,
    is_photo_verified: bool,
    locale: str = "fa",
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [_btn(loader.t("discover.open", locale), "discover:open")],
        [
            _btn(loader.t("profile.edit_nickname", locale), "profile:edit_nickname"),
            _btn(loader.t("profile.edit_bio", locale), "profile:edit_bio"),
        ],
        [
            _btn(loader.t("profile.edit_interests", locale), "profile:edit_interests"),
            _btn(loader.t("profile.edit_preferences", locale), "profile:edit_prefs"),
        ],
        [_btn(loader.t("profile.edit_photo", locale), "profile:edit_photo")],
    ]
    if not is_photo_verified:
        rows.append([_btn(loader.t("profile.verify_photo", locale), "profile:verify")])
    rows.append([_btn(loader.t("shop.open_premium", locale), "pay:open")])
    toggle_key = "profile.show" if profile_status == "hidden" else "profile.hide"
    rows.append([_btn(loader.t(toggle_key, locale), "profile:toggle_visibility")])
    rows.append([_btn(loader.t("profile.delete_account", locale), "profile:delete")])
    return _markup(rows)


def delete_confirm_keyboard(loader: LocaleLoader, locale: str = "fa") -> InlineKeyboardMarkup:
    return _markup(
        [
            [_btn(loader.t("profile.delete_account", locale), "profile:delete_yes")],
            [_btn(loader.t("common.cancel", locale), "profile:delete_no")],
        ]
    )


def discovery_keyboard(
    loader: LocaleLoader, locale: str = "fa", *, can_undo: bool = False
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            _btn(loader.t("discover.like", locale), "discover:like"),
            _btn(loader.t("discover.pass", locale), "discover:pass"),
        ],
        [_btn(loader.t("discover.like_with_message", locale), "discover:like_message")],
        [
            _btn(loader.t("discover.report", locale), "discover:report"),
            _btn(loader.t("discover.block", locale), "discover:block"),
        ],
    ]
    if can_undo:
        rows.append([_btn(loader.t("discover.undo", locale), "discover:undo")])
    return _markup(rows)


def report_reason_keyboard(
    loader: LocaleLoader, locale: str = "fa", back_callback: str = "discover:next"
) -> InlineKeyboardMarkup:
    codes = ["spam", "scam", "harassment", "sexual", "threat", "underage", "other"]
    rows = [[_btn(loader.t(f"report.reason_{code}", locale), f"report:{code}")] for code in codes]
    rows.append([_btn(loader.t("common.back", locale), back_callback)])
    return _markup(rows)


def make_keyboard(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    """Build a keyboard from (label, callback_data) rows."""
    return _markup([[_btn(label, data) for label, data in row] for row in rows])


def conversations_keyboard(
    loader: LocaleLoader, items: list[tuple[str, str]], locale: str = "fa"
) -> InlineKeyboardMarkup:
    rows = [[_btn(label, f"chat:open:{conversation_id}")] for conversation_id, label in items]
    return _markup(rows)


def chat_keyboard(loader: LocaleLoader, locale: str = "fa") -> InlineKeyboardMarkup:
    return _markup(
        [
            [
                _btn(loader.t("chat.photo_hint", locale), "chat:photo_hint"),
                _btn(loader.t("chat.contact", locale), "chat:contact"),
            ],
            [
                _btn(loader.t("chat.games", locale), "chat:games"),
                _btn(loader.t("chat.report", locale), "chat:report"),
            ],
            [
                _btn(loader.t("chat.end", locale), "chat:end"),
                _btn(loader.t("chat.block", locale), "chat:block"),
            ],
        ]
    )


def photo_consent_keyboard(
    loader: LocaleLoader, message_id: str, locale: str = "fa"
) -> InlineKeyboardMarkup:
    return _markup(
        [
            [
                _btn(loader.t("chat.photo_accept", locale), f"photo:accept:{message_id}"),
                _btn(loader.t("chat.photo_reject", locale), f"photo:reject:{message_id}"),
            ]
        ]
    )


def contact_request_keyboard(
    loader: LocaleLoader, exchange_id: str, locale: str = "fa"
) -> InlineKeyboardMarkup:
    return _markup(
        [
            [
                _btn(loader.t("chat.contact_accept", locale), f"contact:accept:{exchange_id}"),
                _btn(loader.t("chat.contact_decline", locale), f"contact:decline:{exchange_id}"),
            ]
        ]
    )


def game_menu_keyboard(loader: LocaleLoader, *, pair_available: bool, locale: str = "fa") -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if pair_available:
        for game_type in ("bottle", "two_truths", "this_or_that", "compatibility", "emoji_guess"):
            rows.append([_btn(loader.t(f"game.type_{game_type}", locale), f"game:new:{game_type}")])
    rows.append([_btn(loader.t("game.bottle_create", locale), "game:bottle_create")])
    rows.append([_btn(loader.t("game.bottle_join", locale), "game:bottle_join")])
    return _markup(rows)


def admin_main_keyboard(
    loader: LocaleLoader,
    *,
    role: str,
    locale: str = "fa",
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    privileged = role in ("owner", "moderator")
    if privileged:
        rows.append([_btn(loader.t("admin.queue", locale), "admin:queue")])
        rows.append([_btn(loader.t("admin.photos", locale), "admin:photos")])
        rows.append([_btn(loader.t("admin.appeals", locale), "admin:appeals")])
        rows.append([_btn(loader.t("admin.search", locale), "admin:search")])
    rows.append([_btn(loader.t("admin.stats", locale), "admin:stats")])
    if role == "owner":
        rows.append([_btn(loader.t("admin.payments", locale), "admin:payments")])
        rows.append([_btn(loader.t("admin.broadcast", locale), "admin:broadcast")])
        rows.append([_btn(loader.t("admin.audit", locale), "admin:audit")])
        rows.append([_btn(loader.t("admin.admins", locale), "admin:admins")])
    return _markup(rows)


def admin_report_actions_keyboard(loader: LocaleLoader, report_id: str, locale: str = "fa") -> InlineKeyboardMarkup:
    return _markup(
        [
            [
                _btn(loader.t("admin.act_warn", locale), f"admin:act:warned:{report_id}"),
                _btn(loader.t("admin.act_suspend", locale), f"admin:act:suspended:{report_id}"),
            ],
            [
                _btn(loader.t("admin.act_ban", locale), f"admin:act:banned:{report_id}"),
                _btn(loader.t("admin.act_dismiss", locale), f"admin:act:dismissed:{report_id}"),
            ],
            [_btn(loader.t("admin.back_menu", locale), "admin:menu")],
        ]
    )


def admin_photo_keyboard(loader: LocaleLoader, kind_code: str, item_id: str, locale: str = "fa") -> InlineKeyboardMarkup:
    return _markup(
        [
            [
                _btn(loader.t("admin.photo_approve", locale), f"admin:ph:{kind_code}:1:{item_id}"),
                _btn(loader.t("admin.photo_reject", locale), f"admin:ph:{kind_code}:0:{item_id}"),
            ]
        ]
    )


def admin_appeal_keyboard(loader: LocaleLoader, appeal_id: str, locale: str = "fa") -> InlineKeyboardMarkup:
    return _markup(
        [
            [
                _btn(loader.t("admin.appeal_accept", locale), f"admin:apd:1:{appeal_id}"),
                _btn(loader.t("admin.appeal_reject", locale), f"admin:apd:0:{appeal_id}"),
            ]
        ]
    )
