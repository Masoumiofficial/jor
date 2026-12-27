"""Games flow (Phase 4): pair games in matched chats and bottle rooms.

Rendering rules: a viewer only sees their own action buttons; the
truth/dare prompt is shown to the chosen player, scores use seat
labels (never Telegram identities), and every action goes through
GameService so consent/turn/timer rules hold for every path.
"""

from __future__ import annotations

import logging
from typing import Any

from aiogram import Bot, F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from dating_bot.domain.enums import UserState
from dating_bot.domain.errors import DomainError
from dating_bot.interfaces.telegram import keyboards
from dating_bot.interfaces.telegram.formatting import (
    answer_domain_error,
    make_game_service,
    make_matching_service,
    make_registration_service,
    recipient_telegram_id,
)
from dating_bot.interfaces.telegram.states import Game
from dating_bot.shared.locales import LocaleLoader
from dating_bot.shared.persian import to_persian_digits

log = logging.getLogger(__name__)
router = Router(name="games")


async def _current_user(data: dict[str, Any], telegram_id: int):
    return await make_registration_service(data).users.get_user_by_telegram_id(telegram_id)


async def _locale(data: dict[str, Any], user: Any) -> str:
    loader: LocaleLoader = data["locale_loader"]
    locale = getattr(user, "locale", None) or "fa"
    return locale if locale in loader.available_locales() else "fa"


async def _require_user(data: dict[str, Any], telegram_id: int, message: Message) -> Any | None:
    loader: LocaleLoader = data["locale_loader"]
    user = await _current_user(data, telegram_id)
    if user is None:
        await message.answer(loader.t("error.account_not_found"))
        return None
    if user.state in (UserState.SUSPENDED, UserState.BANNED, UserState.DELETED):
        await message.answer(loader.t("account.suspended", await _locale(data, user)))
        return None
    return user


async def _error_text(data: dict[str, Any], exc: DomainError, locale: str) -> str:
    loader: LocaleLoader = data["locale_loader"]
    try:
        return loader.t(exc.message_key, locale, **exc.params)
    except (KeyError, IndexError, ValueError):
        return loader.t("error.generic", locale)


def _num(loader_locale: str, value: Any) -> Any:
    return to_persian_digits(value) if loader_locale == "fa" else value


def _player_label(loader: LocaleLoader, view: Any, user_id: str, viewer_id: str, locale: str) -> str:
    if user_id == viewer_id:
        return loader.t("game.player_you", locale)
    participant = view.participant(user_id)
    seat = participant.seat_no if participant else "?"
    return loader.t("game.player_num", locale, seat=_num(locale, seat))


async def _scoreboard(loader: LocaleLoader, view: Any, viewer_id: str, locale: str) -> str:
    lines = [
        loader.t(
            "game.score_line",
            locale,
            player=_player_label(loader, view, p.user_id, viewer_id, locale),
            score=_num(locale, p.score),
        )
        for p in view.active_participants
    ]
    return loader.t("game.scoreboard", locale, lines="\n".join(lines))


def _common_keyboard(loader: LocaleLoader, view: Any, viewer_id: str, locale: str, rows: list[list[tuple[str, str]]]) -> Any:
    session_id = view.session.id
    rows = list(rows)
    rows.append([(loader.t("game.leave", locale), f"game:leave:{session_id}")])
    if view.session.room_code:
        rows.append([(loader.t("game.finish", locale), f"game:finish:{session_id}")])
    return keyboards.make_keyboard(rows)


async def _round_question(data: dict[str, Any], view: Any):
    game_round = view.current_round
    if game_round is None or not game_round.question_id:
        return None
    return await make_game_service(data).games.get_question(game_round.question_id)


async def render_view(data: dict[str, Any], view: Any, viewer_id: str, locale: str) -> tuple[str, Any]:
    loader: LocaleLoader = data["locale_loader"]
    session = view.session
    game_type_label = loader.t(f"game.type_{session.game_type}", locale)
    lines = [f"{loader.t('game.title', locale)} — {game_type_label}"]
    keyboard_rows: list[list[tuple[str, str]]] = []

    if session.status == "waiting":
        if session.room_code:
            lines.append(loader.t("game.bottle_room_hint", locale))
            lines.append(f"{session.room_code}")
        lines.append(loader.t("game.waiting_players", locale))
        if not view.participant(viewer_id) or not (view.participant(viewer_id) and view.participant(viewer_id).is_ready):  # type: ignore[union-attr]
            keyboard_rows.append([(loader.t("game.ready", locale), f"game:ready:{session.id}")])
        ready_count = sum(1 for p in view.active_participants if p.is_ready)
        lines.append(f"{_num(locale, ready_count)}/{_num(locale, len(view.active_participants))}")
        if session.host_user_id == viewer_id:
            keyboard_rows.append([(loader.t("game.start", locale), f"game:start:{session.id}")])
        lines.append(await _scoreboard(loader, view, viewer_id, locale))
        return "\n".join(lines), _common_keyboard(loader, view, viewer_id, locale, keyboard_rows)

    if session.status in ("finished", "cancelled"):
        key = "game.session_finished" if session.status == "finished" else "game.session_cancelled"
        lines.append(loader.t(key, locale))
        lines.append(await _scoreboard(loader, view, viewer_id, locale))
        if session.game_type == "compatibility":
            percent = await make_game_service(data).compatibility_percent(session.id)
            if percent is not None:
                lines.append(loader.t("game.compatibility_result", locale, percent=_num(locale, percent)))
        lines.append(loader.t("game.meeting_safety", locale))
        return "\n".join(lines), keyboards.make_keyboard([])

    # playing
    game_round = view.current_round
    if game_round is None:
        lines.append(loader.t("game.waiting_players", locale))
        return "\n".join(lines), _common_keyboard(loader, view, viewer_id, locale, keyboard_rows)
    question = await _round_question(data, view)
    phase = game_round.state.get("phase") if isinstance(game_round.state, dict) else None
    is_my_turn = game_round.current_user_id == viewer_id

    if session.game_type == "bottle":
        lines.append(f"{loader.t('game.title', locale)} #{_num(locale, game_round.round_no)}")
        if phase == "spinning":
            lines.append(loader.t("game.spinning", locale))
            if session.host_user_id == viewer_id:
                keyboard_rows.append([(loader.t("game.spin", locale), f"game:spin:{session.id}")])
        elif phase == "awaiting_choice":
            chosen = _player_label(loader, view, game_round.current_user_id or "", viewer_id, locale)
            lines.append(loader.t("game.bottle_chosen", locale, player=chosen))
            if is_my_turn:
                lines.append(loader.t("game.choose", locale))
                keyboard_rows.append(
                    [
                        (loader.t("game.choose_truth", locale), f"game:choose_truth:{session.id}"),
                        (loader.t("game.choose_dare", locale), f"game:choose_dare:{session.id}"),
                    ]
                )
            else:
                lines.append(loader.t("game.not_your_turn", locale))
        elif phase == "awaiting_response":
            chosen = _player_label(loader, view, game_round.current_user_id or "", viewer_id, locale)
            kind = game_round.state.get("question_kind")
            prompt_text = game_round.state.get("prompt") or (question.text if question else "")
            if is_my_turn:
                key = "game.prompt_truth" if kind == "truth" else "game.prompt_dare"
                lines.append(loader.t(key, locale, player=chosen, question=prompt_text))
                if kind == "dare":
                    keyboard_rows.append([(loader.t("game.done", locale), f"game:done:{session.id}")])
                keyboard_rows.append([(loader.t("game.skip", locale), f"game:skip:{session.id}")])
            else:
                lines.append(loader.t("game.not_your_turn", locale))
    elif session.game_type == "two_truths":
        is_presenter = game_round.state.get("presenter_id") == viewer_id
        options = (question.options or []) if question else []
        if is_presenter:
            lines.append(loader.t("game.two_truths_yours", locale))
        else:
            numbered = "\n".join(f"{_num(locale, i + 1)}. {opt}" for i, opt in enumerate(options))
            lines.append(loader.t("game.two_truths_prompt", locale, options=numbered))
            keyboard_rows.append(
                [(f"{_num(locale, i + 1)}", f"game:opt:{session.id}:{i}") for i in range(len(options))]
            )
        keyboard_rows.append([(loader.t("game.skip", locale), f"game:skip:{session.id}")])
    elif session.game_type == "emoji_guess":
        if is_my_turn:
            lines.append(loader.t("game.your_turn", locale))
            lines.append(loader.t("game.emoji_prompt", locale, emoji=question.text if question else ""))
            options = (question.options or []) if question else []
            keyboard_rows += [[(str(opt), f"game:opt:{session.id}:{i}")] for i, opt in enumerate(options)]
            keyboard_rows.append([(loader.t("game.skip", locale), f"game:skip:{session.id}")])
        else:
            lines.append(loader.t("game.not_your_turn", locale))
    elif session.game_type in ("this_or_that", "compatibility"):
        lines.append(question.text if question else "")
        options = (question.options or []) if question else []
        my_vote = (game_round.state.get("votes") or {}).get(viewer_id)
        if my_vote is None:
            keyboard_rows += [[(str(opt), f"game:opt:{session.id}:{i}")] for i, opt in enumerate(options)]
        else:
            lines.append(loader.t("game.vote_waiting", locale))
        keyboard_rows.append([(loader.t("game.skip", locale), f"game:skip:{session.id}")])

    lines.append(await _scoreboard(loader, view, viewer_id, locale))
    return "\n".join(lines), _common_keyboard(loader, view, viewer_id, locale, keyboard_rows)


async def _notify_view(bot: Bot, data: dict[str, Any], view: Any, *, exclude_user_id: str | None = None) -> None:
    for participant in view.active_participants:
        if participant.user_id == exclude_user_id or participant.left_at is not None:
            continue
        try:
            locale = "fa"
            registration = make_registration_service(data)
            target = await registration.users.get_user(participant.user_id)
            if target is not None:
                locale = await _locale(data, target)
            text, keyboard = await render_view(data, view, participant.user_id, locale)
            chat_id = await recipient_telegram_id(data, participant.user_id)
            await bot.send_message(chat_id, text, reply_markup=keyboard)
        except Exception as exc:  # noqa: BLE001 - one unreachable player must not break the rest
            log.warning("game notification failed", extra={"fields": {"error_type": type(exc).__name__}})


async def _session_id(state: FSMContext) -> str | None:
    return (await state.get_data()).get("game_session_id")


async def _show_view(message: Message, state: FSMContext, data: dict[str, Any], bot: Bot, view: Any, user: Any, locale: str) -> None:
    text, keyboard = await render_view(data, view, user.id, locale)
    await state.set_state(Game.in_game)
    await state.update_data(game_session_id=view.session.id, conversation_id=view.session.conversation_id)
    await message.answer(text, reply_markup=keyboard)


@router.message(Command("games"))
async def cmd_games(message: Message, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    if message.from_user is None:
        return
    user = await _require_user(data, message.from_user.id, message)
    if user is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    active = await make_matching_service(data).list_conversations(user.id)
    pair_available = bool(active)
    current = await _session_id(state)
    if current:
        try:
            view = await make_game_service(data).view(current)
            if view.session.status in ("waiting", "playing") and view.participant(user.id) is not None:
                await _show_view(message, state, data, bot, view, user, locale)
                return
        except DomainError:
            pass
    await state.update_data(conversation_id=active[0].id if active else None)
    await message.answer(
        f"{loader.t('game.title', locale)}\n{loader.t('game.desc', locale)}",
        reply_markup=keyboards.game_menu_keyboard(loader, pair_available=pair_available, locale=locale),
    )


@router.callback_query(F.data.startswith("game:new:"), StateFilter("*"))
async def game_new(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message) or callback.data is None:
        return
    user = await _current_user(data, callback.from_user.id)
    if user is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    game_type = callback.data.split(":", 2)[2]
    conversation_id = (await state.get_data()).get("conversation_id")
    if not conversation_id:
        active = await make_matching_service(data).list_conversations(user.id)
        conversation_id = active[0].id if active else None
    if not conversation_id:
        await callback.answer(loader.t("matches.empty", locale), show_alert=True)
        return
    service = make_game_service(data)
    try:
        await service.seed_questions()
        view = await service.create_pair_session(conversation_id, user.id, game_type)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer()
    await _show_view(callback.message, state, data, bot, view, user, locale)
    other = next((p for p in view.participants if p.user_id != user.id), None)
    if other is not None:
        other_locale = locale
        target = await make_registration_service(data).users.get_user(other.user_id)
        if target is not None:
            other_locale = await _locale(data, target)
        invite_keyboard = keyboards.make_keyboard(
            [
                [(loader.t("game.invite_accept", other_locale), f"game:invite_accept:{view.session.id}")],
                [(loader.t("game.invite_decline", other_locale), f"game:invite_decline:{view.session.id}")],
            ]
        )
        await _notify_direct(
            bot,
            data,
            other.user_id,
            loader.t("game.invite_received", other_locale, game=loader.t(f"game.type_{game_type}", other_locale)),
            reply_markup=invite_keyboard,
        )


async def _notify_direct(bot: Bot, data: dict[str, Any], user_id: str, text: str, reply_markup: Any = None) -> None:
    try:
        chat_id = await recipient_telegram_id(data, user_id)
        await bot.send_message(chat_id, text, reply_markup=reply_markup)
    except Exception as exc:  # noqa: BLE001
        log.warning("direct notification failed", extra={"fields": {"error_type": type(exc).__name__}})


@router.callback_query(F.data.startswith("game:invite_accept:"), StateFilter("*"))
async def game_invite_accept(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    await _invite_decide(callback, state, data, bot, accept=True)


@router.callback_query(F.data.startswith("game:invite_decline:"), StateFilter("*"))
async def game_invite_decline(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    await _invite_decide(callback, state, data, bot, accept=False)


async def _invite_decide(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot, *, accept: bool) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message) or callback.data is None:
        return
    user = await _current_user(data, callback.from_user.id)
    if user is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    session_id = callback.data.rsplit(":", 1)[1]
    service = make_game_service(data)
    try:
        await service.seed_questions()
        view = await service.respond_invite(session_id, user.id, accept=accept)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer()
    if not accept:
        await callback.message.answer(loader.t("game.session_cancelled", locale))
        await _notify_view(bot, data, view, exclude_user_id=user.id)
        return
    await _show_view(callback.message, state, data, bot, view, user, locale)
    await _notify_view(bot, data, view, exclude_user_id=user.id)


@router.callback_query(F.data == "game:bottle_create", StateFilter("*"))
async def game_bottle_create(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    user = await _current_user(data, callback.from_user.id)
    if user is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    try:
        view = await make_game_service(data).create_bottle_room(user.id)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer()
    text, keyboard = await render_view(data, view, user.id, locale)
    await state.set_state(Game.in_game)
    await state.update_data(game_session_id=view.session.id)
    await callback.message.answer(
        f"{loader.t('game.room_created', locale, code=view.session.room_code or '')}\n\n{text}",
        reply_markup=keyboard,
    )


@router.callback_query(F.data == "game:bottle_join", StateFilter("*"))
async def game_bottle_join(callback: CallbackQuery, state: FSMContext, data: dict[str, Any]) -> None:
    if callback.from_user is None or not isinstance(callback.message, Message):
        return
    user = await _current_user(data, callback.from_user.id)
    if user is None:
        return
    locale = await _locale(data, user)
    await state.set_state(Game.awaiting_room_code)
    await callback.answer()
    await callback.message.answer(data["locale_loader"].t("game.room_code_ask", locale))


@router.message(Game.awaiting_room_code, F.text)
async def game_room_code_received(message: Message, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    if message.from_user is None or message.text is None:
        return
    user = await _current_user(data, message.from_user.id)
    if user is None:
        return
    locale = await _locale(data, user)
    loader: LocaleLoader = data["locale_loader"]
    service = make_game_service(data)
    try:
        await service.seed_questions()
        view = await service.join_bottle_room(message.text.strip(), user.id)
    except DomainError as exc:
        await answer_domain_error(message, exc, data, locale)
        return
    await _show_view(message, state, data, bot, view, user, locale)
    await message.answer(loader.t("game.room_joined", locale))
    await _notify_view(bot, data, view, exclude_user_id=user.id)


async def _game_callback_view(
    callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot, *, notify_others: bool = True
) -> tuple[Any, str] | None:
    """Shared tail for simple callbacks: parse session id, load user."""
    if callback.from_user is None or not isinstance(callback.message, Message) or callback.data is None:
        return None
    user = await _current_user(data, callback.from_user.id)
    if user is None:
        return None
    return user, await _locale(data, user)


@router.callback_query(F.data.startswith("game:ready:"), StateFilter("*"))
async def game_ready(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    parsed = await _game_callback_view(callback, state, data, bot)
    if parsed is None or callback.data is None:
        return
    user, locale = parsed
    loader: LocaleLoader = data["locale_loader"]
    session_id = callback.data.rsplit(":", 1)[1]
    try:
        view = await make_game_service(data).set_ready(session_id, user.id)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer()
    await _show_view(callback.message, state, data, bot, view, user, locale)
    await _notify_view(bot, data, view, exclude_user_id=user.id)
    _ = loader


@router.callback_query(F.data.startswith("game:start:"), StateFilter("*"))
async def game_start(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    parsed = await _game_callback_view(callback, state, data, bot)
    if parsed is None or callback.data is None:
        return
    user, locale = parsed
    session_id = callback.data.rsplit(":", 1)[1]
    service = make_game_service(data)
    try:
        await service.seed_questions()
        view = await service.start_session(session_id, user.id)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer()
    await _show_view(callback.message, state, data, bot, view, user, locale)
    await _notify_view(bot, data, view, exclude_user_id=user.id)


@router.callback_query(F.data.startswith("game:spin:"), StateFilter("*"))
async def game_spin(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    parsed = await _game_callback_view(callback, state, data, bot)
    if parsed is None or callback.data is None:
        return
    user, locale = parsed
    session_id = callback.data.rsplit(":", 1)[1]
    try:
        view = await make_game_service(data).bottle_spin(session_id, user.id)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer()
    await _show_view(callback.message, state, data, bot, view, user, locale)
    await _notify_view(bot, data, view, exclude_user_id=user.id)


@router.callback_query(F.data.startswith("game:choose_truth:"), StateFilter("*"))
async def game_choose_truth(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    await _choose(callback, state, data, bot, "truth")


@router.callback_query(F.data.startswith("game:choose_dare:"), StateFilter("*"))
async def game_choose_dare(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    await _choose(callback, state, data, bot, "dare")


async def _choose(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot, choice: str) -> None:
    parsed = await _game_callback_view(callback, state, data, bot)
    if parsed is None or callback.data is None:
        return
    user, locale = parsed
    session_id = callback.data.rsplit(":", 1)[1]
    service = make_game_service(data)
    try:
        await service.seed_questions()
        view = await service.bottle_choose(session_id, user.id, choice)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer()
    await _show_view(callback.message, state, data, bot, view, user, locale)
    await _notify_view(bot, data, view, exclude_user_id=user.id)


@router.callback_query(F.data.startswith("game:opt:"), StateFilter("*"))
async def game_option(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    parsed = await _game_callback_view(callback, state, data, bot)
    if parsed is None or callback.data is None:
        return
    user, locale = parsed
    loader: LocaleLoader = data["locale_loader"]
    parts = callback.data.split(":")
    try:
        session_id = parts[2]
        option_index = int(parts[3])
    except (IndexError, ValueError):
        await callback.answer(loader.t("error.game_option_invalid", locale), show_alert=True)
        return
    service = make_game_service(data)
    try:
        view_before = await service.view(session_id)
        game_type = view_before.session.game_type
        if game_type == "two_truths":
            view, result = await service.guess_two_truths(session_id, user.id, option_index)
        elif game_type == "emoji_guess":
            view, result = await service.answer_emoji(session_id, user.id, option_index)
        elif game_type in ("this_or_that", "compatibility"):
            view, result = await service.vote_game(session_id, user.id, option_index)
        else:
            raise DomainError("game_phase_invalid")
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer()
    if result.pending:
        await callback.message.answer(loader.t("game.vote_waiting", locale))
        await state.update_data(game_session_id=session_id)
        return
    await _round_result_messages(bot, data, view, result, user, locale)
    await _show_view(callback.message, state, data, bot, view, user, locale)


async def _round_result_messages(bot: Bot, data: dict[str, Any], view: Any, result: Any, actor: Any, locale: str) -> None:
    loader: LocaleLoader = data["locale_loader"]
    lines: list[str] = []
    if result.finished_round is not None and result.finished_round.status == "finished":
        gained = result.points.get(actor.id, 0) if result.points else 0
        if result.correct is not None:
            if result.correct:
                lines.append(loader.t("game.result_correct", locale, points=_num(locale, gained)))
            else:
                question = None
                if result.finished_round.question_id:
                    question = await make_game_service(data).games.get_question(result.finished_round.question_id)
                answer_text = ""
                if question is not None and question.options and question.answer_index is not None:
                    if view.session.game_type == "two_truths":
                        answer_text = str(question.options[question.answer_index])
                    else:
                        answer_text = str(question.options[question.answer_index])
                lines.append(loader.t("game.result_wrong", locale, answer=answer_text))
        elif gained:
            lines.append(loader.t("game.result_points", locale, points=_num(locale, gained)))
        votes = (result.finished_round.state or {}).get("votes")
        if votes:
            lines.append(loader.t("game.vote_reveal", locale))
    if result.session_finished and view.session.game_type == "compatibility":
        percent = await make_game_service(data).compatibility_percent(view.session.id)
        if percent is not None:
            lines.append(loader.t("game.compatibility_result", locale, percent=_num(locale, percent)))
    if lines:
        for participant in view.active_participants:
            if participant.user_id == actor.id:
                continue
            try:
                p_locale = await _locale(data, await make_registration_service(data).users.get_user(participant.user_id))
            except Exception:  # noqa: BLE001
                p_locale = locale
            # Re-render the same result lines in the recipient's locale.
            p_loader = data["locale_loader"]
            p_lines: list[str] = []
            if result.finished_round is not None and result.finished_round.status == "finished":
                p_gained = result.points.get(participant.user_id, 0) if result.points else 0
                if result.correct is not None:
                    if result.correct:
                        p_lines.append(p_loader.t("game.result_correct", p_locale, points=_num(p_locale, p_gained)))
                    else:
                        p_lines.append(p_loader.t("game.result_wrong", p_locale, answer="…"))
                elif p_gained:
                    p_lines.append(p_loader.t("game.result_points", p_locale, points=_num(p_locale, p_gained)))
            if p_lines:
                await _notify_direct(bot, data, participant.user_id, "\n".join(p_lines))
        await _notify_direct(bot, data, actor.id, "\n".join(lines))


@router.callback_query(F.data.startswith("game:done:"), StateFilter("*"))
async def game_done(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    parsed = await _game_callback_view(callback, state, data, bot)
    if parsed is None or callback.data is None:
        return
    user, locale = parsed
    session_id = callback.data.rsplit(":", 1)[1]
    try:
        view, _result = await make_game_service(data).bottle_done(session_id, user.id)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer()
    await _show_view(callback.message, state, data, bot, view, user, locale)
    await _notify_view(bot, data, view, exclude_user_id=user.id)


@router.callback_query(F.data.startswith("game:skip:"), StateFilter("*"))
async def game_skip(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    parsed = await _game_callback_view(callback, state, data, bot)
    if parsed is None or callback.data is None:
        return
    user, locale = parsed
    session_id = callback.data.rsplit(":", 1)[1]
    try:
        view, _result = await make_game_service(data).skip_round(session_id, user.id)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer()
    await _show_view(callback.message, state, data, bot, view, user, locale)
    await _notify_view(bot, data, view, exclude_user_id=user.id)


@router.callback_query(F.data.startswith("game:leave:"), StateFilter("*"))
async def game_leave(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    parsed = await _game_callback_view(callback, state, data, bot)
    if parsed is None or callback.data is None:
        return
    user, locale = parsed
    loader: LocaleLoader = data["locale_loader"]
    session_id = callback.data.rsplit(":", 1)[1]
    try:
        view = await make_game_service(data).leave_session(session_id, user.id)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer()
    key = "game.session_finished" if view.session.status == "finished" else "game.session_cancelled"
    await callback.message.answer(loader.t(key, locale))
    await state.clear()
    await _notify_view(bot, data, view, exclude_user_id=user.id)


@router.callback_query(F.data.startswith("game:finish:"), StateFilter("*"))
async def game_finish(callback: CallbackQuery, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    parsed = await _game_callback_view(callback, state, data, bot)
    if parsed is None or callback.data is None:
        return
    user, locale = parsed
    session_id = callback.data.rsplit(":", 1)[1]
    try:
        view = await make_game_service(data).finish_session(session_id, user.id)
    except DomainError as exc:
        await callback.answer(await _error_text(data, exc, locale), show_alert=True)
        return
    await callback.answer()
    await _show_view(callback.message, state, data, bot, view, user, locale)
    await _notify_view(bot, data, view, exclude_user_id=user.id)


@router.message(Game.in_game, F.text & ~F.text.startswith("/"))
async def game_truth_answer(message: Message, state: FSMContext, data: dict[str, Any], bot: Bot) -> None:
    """Truth answers in bottle are typed replies; relay them to the room."""
    if message.from_user is None or message.text is None or message.text.startswith("/"):
        return
    user = await _current_user(data, message.from_user.id)
    session_id = await _session_id(state)
    if user is None or session_id is None:
        return
    locale = await _locale(data, user)
    service = make_game_service(data)
    try:
        view_before = await service.view(session_id)
        if view_before.session.game_type != "bottle" or view_before.current_round is None:
            return
        if view_before.current_round.state.get("phase") != "awaiting_response":
            return
        if view_before.current_round.state.get("question_kind") != "truth":
            return
        if view_before.current_round.current_user_id != user.id:
            return
        view, _result = await service.submit_truth_answer(session_id, user.id, message.text)
    except DomainError as exc:
        await answer_domain_error(message, exc, data, locale)
        return
    # Relay the (already safety-checked, encrypted-at-rest) answer text.
    relay_text = _result.answer_text or message.text
    for participant in view_before.active_participants:
        if participant.user_id != user.id:
            await _notify_direct(bot, data, participant.user_id, relay_text)
    await _show_view(message, state, data, bot, view, user, locale)
    await _notify_view(bot, data, view, exclude_user_id=user.id)
