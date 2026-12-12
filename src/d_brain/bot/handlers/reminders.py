"""Handler for "напомни ..." reminders and the ``/reminders`` list (аудит, пункт 13).

Parsing and storage live in ``services/reminders.py`` (no aiogram
dependency there, mirroring the rest of the codebase's bot -> services
direction). This module owns the Telegram-facing pieces: the text trigger,
the ``/reminders`` listing, and the periodic ticker that sends due
reminders (started from ``bot/main.py``).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import cast

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from d_brain.bot.conversations import is_reply_to_bot
from d_brain.bot.replies import answer_text, edit_text, send_text
from d_brain.bot.states import (
    ReminderTimeState,
    wait_deadline,
    wait_expired,
    wait_started_at,
)
from d_brain.clock import owner_now, to_owner
from d_brain.config import get_settings
from d_brain.services.reminders import (
    Reminder,
    ReminderRecord,
    add_reminder,
    ambiguous_reminder_choices,
    change_reminder,
    is_pending_at,
    is_reminder_request,
    list_pending,
    list_sent,
    mark_sent,
    parse_reminder,
    postponed_due_at,
)

router = Router(name="reminders")
logger = logging.getLogger(__name__)


# Telegram caps one keyboard at 100 buttons and the list at one message.
_MAX_LISTED = 5
_STALE = "Список устарел, откройте /reminders заново"


def format_reminder_confirmation(record: ReminderRecord) -> str:
    due = to_owner(record.due_at)
    days = (due.date() - _now().date()).days
    relative = "сегодня, " if days == 0 else "завтра, " if days == 1 else ""
    return (
        f"⏰ Напомню\nДата: {relative}{due:%d.%m.%Y}\n"
        f"Время: {due:%H:%M}\nТекст: {record.text}"
    )


async def create_reminder_from_text(
    message: Message, text: str, *, caption: str = ""
) -> ReminderRecord | None:
    """Parse and save a reminder; None when no time expression was understood.

    Raises when saving fails -- each caller words that failure itself.
    """
    settings = get_settings()
    now = to_owner(message.date)
    reminder = parse_reminder(text, now)
    if reminder is None:
        return None
    if caption:
        reminder.text += f"\n\n{caption}"
    return await asyncio.to_thread(
        add_reminder, settings.vault_path, message.chat.id, reminder, now=now
    )


# No StateFilter(None): after a why/brief/find wait expires and raises
# SkipHandler, this router still sees the stale state from the middleware and
# would drop the reminder. Wait handlers sit earlier in bot/main.py and take
# their own text first; a reply to the bot continues the dialog, as in voice.py.
@router.message(
    lambda m: (
        m.text is not None and is_reminder_request(m.text) and not is_reply_to_bot(m)
    ),
)
async def handle_reminder_text(
    message: Message, state: FSMContext | None = None
) -> None:
    """Parse a "напомни ..." message and save it, or explain why it failed."""
    if not message.text or not message.from_user:
        return

    if state is not None and await offer_ambiguous_reminder(
        message, message.text, state
    ):
        return

    # Same shape as text.py: an exception that escapes into aiogram's
    # dispatcher is only logged there and the user gets no reply at all.
    try:
        record = await create_reminder_from_text(message, message.text)
    except Exception:
        logger.exception("Failed to save reminder")
        try:
            await answer_text(
                message,
                "Не удалось подтвердить сохранение. Проверьте /reminders "
                "и при необходимости попробуйте снова.",
                parse_mode=None,
            )
        except Exception:
            logger.exception("Failed to deliver reminder failure report")
        return
    if record is None:
        await answer_text(
            message,
            "Не понял время, пример: напомни завтра в 9 позвонить Ивану",
            parse_mode=None,
        )
        return
    await answer_text(
        message,
        format_reminder_confirmation(record),
        parse_mode=None,
        reply_markup=reminder_confirmation_keyboard(record),
    )


def _fingerprint(record: ReminderRecord, target: datetime | None = None) -> str:
    """Short digest of the fields a button acts on.

    Postponing changes ``due_at``, so buttons from before the change stop
    matching and cannot hit a record that has since moved.
    """
    raw = f"{record.id}|{record.due_at.isoformat()}|{record.text}"
    if target is not None:
        raw += f"|{target.isoformat()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]


def reminder_confirmation_keyboard(record: ReminderRecord) -> InlineKeyboardMarkup:
    fingerprint = _fingerprint(record)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Изменить время",
                    callback_data=f"rem:n:{record.id}:{fingerprint}",
                ),
                InlineKeyboardButton(
                    text="Отменить", callback_data=f"rem:x:{record.id}:{fingerprint}"
                ),
            ]
        ]
    )


async def offer_ambiguous_reminder(
    message: Message, text: str, state: FSMContext, *, caption: str = ""
) -> bool:
    choices = ambiguous_reminder_choices(text, to_owner(message.date))
    if choices is None:
        return False
    first, second = choices
    token = secrets.token_hex(8)
    await state.clear()
    entered_at = wait_started_at()
    await state.update_data(
        reminder_choice_token=token,
        reminder_entered_at=entered_at,
        reminder_choice_text=second.text + (f"\n\n{caption}" if caption else ""),
        reminder_choice_times=[first.due_at.isoformat(), second.due_at.isoformat()],
    )
    await state.set_state(ReminderTimeState.waiting_for_input)
    rows = [
        [
            InlineKeyboardButton(
                text=f"{item.due_at:%d.%m %H:%M}",
                callback_data=f"rem:q:{token}:{index}",
            )
        ]
        for index, item in enumerate((first, second))
    ]
    rows.append(
        [InlineKeyboardButton(text="Отменить", callback_data=f"rem:q:{token}:x")]
    )
    await answer_text(
        message,
        f"Уточни время для «{second.text}». Выбери вариант или введи "
        "время вручную; для отмены нажми кнопку или отправь «-».\n"
        f"Жду до {wait_deadline(entered_at)} по твоему времени.",
        parse_mode=None,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )
    return True


@router.callback_query(F.data.startswith("rem:q:"))
async def choose_ambiguous_reminder(query: CallbackQuery, state: FSMContext) -> None:
    parts = (query.data or "").split(":")
    data = await state.get_data()
    if (
        len(parts) != 4
        or await state.get_state() != ReminderTimeState.waiting_for_input.state
        or data.get("reminder_choice_token") != parts[2]
        or wait_expired(data.get("reminder_entered_at"))
    ):
        await query.answer(_STALE)
        return
    if parts[3] == "x":
        await state.clear()
        await query.answer("Отменено")
        return
    if parts[3] not in ("0", "1") or query.message is None:
        await query.answer(_STALE)
        return
    due = datetime.fromisoformat(data["reminder_choice_times"][int(parts[3])])
    await state.clear()
    try:
        record = await asyncio.to_thread(
            add_reminder,
            get_settings().vault_path,
            query.message.chat.id,
            Reminder(due_at=due, text=data["reminder_choice_text"]),
            now=_now(),
        )
    except Exception:
        logger.exception("Failed to save reminder choice")
        await query.answer("Не удалось подтвердить сохранение. Проверь /reminders.")
        return
    await query.answer()
    await answer_text(
        cast(Message, query.message),
        format_reminder_confirmation(record),
        parse_mode=None,
        reply_markup=reminder_confirmation_keyboard(record),
    )


@router.callback_query(F.data.startswith("rem:w:"))
async def cancel_reminder_wait(query: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    if await state.get_state() != ReminderTimeState.waiting_for_input.state or data.get(
        "reminder_wait_token"
    ) != (query.data or "").removeprefix("rem:w:"):
        await query.answer(_STALE)
        return
    await state.clear()
    await query.answer("Изменение отменено")


def _parse_time_input(text: str, now: datetime) -> Reminder | None:
    expression = text.strip()
    parsed = parse_reminder(f"напомни {expression} напоминание", now)
    if parsed is None and expression and expression[0].isdigit():
        parsed = parse_reminder(f"напомни в {expression} напоминание", now)
    return parsed if parsed is not None and parsed.text == "напоминание" else None


async def apply_reminder_time(message: Message, text: str, state: FSMContext) -> None:
    data = await state.get_data()
    if data.get("reminder_choice_token"):
        expression = text.strip()
        if expression == "-":
            await state.clear()
            await answer_text(message, "Отменено", parse_mode=None)
            return
        parsed = _parse_time_input(expression, to_owner(message.date))
        if parsed is None:
            await answer_text(
                message, "Не понял время. Например: завтра в 9:30", parse_mode=None
            )
            return
        await state.clear()
        try:
            created = await asyncio.to_thread(
                add_reminder,
                get_settings().vault_path,
                message.chat.id,
                Reminder(due_at=parsed.due_at, text=data["reminder_choice_text"]),
                now=to_owner(message.date),
            )
        except Exception:
            logger.exception("Failed to save reminder choice")
            await answer_text(
                message,
                "Не удалось подтвердить сохранение. Проверь /reminders.",
                parse_mode=None,
            )
            return
        await answer_text(
            message,
            format_reminder_confirmation(created),
            parse_mode=None,
            reply_markup=reminder_confirmation_keyboard(created),
        )
        return
    try:
        pending = await _pending_for_chat(message.chat.id)
        if data.get("reminder_sent"):
            pending += [
                r
                for r in await asyncio.to_thread(list_sent, get_settings().vault_path)
                if r.chat_id == message.chat.id
            ]
    except Exception:
        logger.exception("Failed to read reminder for time change")
        await state.clear()
        await answer_text(
            message,
            "Не удалось открыть напоминание. Попробуйте снова через /reminders.",
            parse_mode=None,
        )
        return
    record = next((r for r in pending if r.id == data.get("reminder_id")), None)
    if record is None or _fingerprint(record) != data.get("reminder_fingerprint"):
        await state.clear()
        await answer_text(message, _STALE, parse_mode=None)
        return
    now = to_owner(message.date)
    parsed = _parse_time_input(text, now)
    if parsed is None:
        await answer_text(
            message, "Не понял время. Например: завтра в 9:30", parse_mode=None
        )
        return
    try:
        updated = await asyncio.to_thread(
            change_reminder,
            get_settings().vault_path,
            record.id,
            message.chat.id,
            record.due_at,
            parsed.due_at,
            sent=None if data.get("reminder_sent") else False,
        )
    except Exception:
        logger.exception("Failed to change reminder time")
        await state.clear()
        await answer_text(
            message,
            "Не удалось подтвердить изменение. Проверьте /reminders "
            "и при необходимости попробуйте снова.",
            parse_mode=None,
        )
        return
    await state.clear()
    if updated is None:
        await answer_text(message, _STALE, parse_mode=None)
        return
    if "reminder_list_page" in data:
        try:
            pending = await _pending_for_chat(message.chat.id)
            list_text, keyboard = _render_list(pending, data["reminder_list_page"])
            await cast(Bot, message.bot).edit_message_text(
                chat_id=message.chat.id,
                message_id=data["reminder_list_message_id"],
                text=list_text,
                parse_mode=None,
                reply_markup=keyboard,
            )
        except Exception:
            logger.exception("Failed to redraw reminders list")
        await answer_text(
            message, format_reminder_confirmation(updated), parse_mode=None
        )
        return
    await answer_text(
        message,
        format_reminder_confirmation(updated),
        parse_mode=None,
        reply_markup=reminder_confirmation_keyboard(updated),
    )


async def handle_reminder_time_input(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    if wait_expired(data.get("reminder_entered_at")):
        await state.clear()
        raise SkipHandler
    if message.text is None:
        raise SkipHandler
    text = message.text.strip()
    if text.startswith("/"):
        await state.clear()
        raise SkipHandler
    if text == "-":
        await state.clear()
        await answer_text(message, "Изменение отменено", parse_mode=None)
        return
    await apply_reminder_time(message, text, state)


def create_wait_router() -> Router:
    wait_router = Router(name="reminder-time-wait")
    wait_router.message.register(
        handle_reminder_time_input, ReminderTimeState.waiting_for_input
    )
    return wait_router


def _render_list(
    pending: list[ReminderRecord],
    page: int = 0,
) -> tuple[str, InlineKeyboardMarkup | None]:
    if not pending:
        return "Нет активных напоминаний", InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="Домой", callback_data="menu:home")]
            ]
        )
    ordered = sorted(pending, key=lambda r: r.due_at)
    pages = (len(ordered) + _MAX_LISTED - 1) // _MAX_LISTED
    page = max(0, min(page, pages - 1))
    shown = ordered[page * _MAX_LISTED : (page + 1) * _MAX_LISTED]
    lines = [f"Ожидающие напоминания: {len(ordered)}. Страница {page + 1}/{pages}"]
    rows: list[list[InlineKeyboardButton]] = []
    now = _now()
    for index, record in enumerate(shown, page * _MAX_LISTED + 1):
        preview = record.text.replace("\n", " ").replace("![", "! [")
        if len(preview) > 300:
            preview = preview[:299] + "…"
        due = to_owner(record.due_at)
        days = (due.date() - now.date()).days
        weekdays = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
        relative = (
            "сегодня, "
            if days == 0
            else "завтра, "
            if days == 1
            else f"{weekdays[due.weekday()]}, "
            if 1 < days < 7
            else ""
        )
        lines.append(f"{index}. {relative}{due:%d.%m.%Y %H:%M}: {preview}")
        fingerprint = _fingerprint(record)
        target = postponed_due_at(record.due_at, now)
        postpone_fingerprint = _fingerprint(record, target)
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"✖ {index}",
                    callback_data=f"rem:c:{record.id}:{fingerprint}:{page}",
                ),
                InlineKeyboardButton(
                    text=f"{'Завтра' if record.due_at <= now else '+1 день'} {index}",
                    callback_data=f"rem:p:{record.id}:{postpone_fingerprint}:{page}",
                ),
                InlineKeyboardButton(
                    text=f"Время {index}",
                    callback_data=f"rem:n:{record.id}:{fingerprint}:{page}",
                ),
            ]
        )
    navigation = []
    if page:
        navigation.append(
            InlineKeyboardButton(text="← Назад", callback_data=f"rem:page:{page - 1}")
        )
    if page + 1 < pages:
        navigation.append(
            InlineKeyboardButton(text="Вперёд →", callback_data=f"rem:page:{page + 1}")
        )
    if navigation:
        rows.append(navigation)
    rows.append([InlineKeyboardButton(text="Домой", callback_data="menu:home")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def _pending_for_chat(chat_id: int) -> list[ReminderRecord]:
    settings = get_settings()
    return [
        record
        for record in await asyncio.to_thread(list_pending, settings.vault_path)
        if record.chat_id == chat_id
    ]


@router.message(Command("reminders"))
async def handle_reminders_list(message: Message) -> None:
    """List every reminder still pending for this chat."""
    try:
        pending = await _pending_for_chat(message.chat.id)
    except Exception:
        logger.exception("Failed to read reminders")
        try:
            await answer_text(
                message,
                "Не удалось открыть напоминания. Попробуйте /reminders ещё раз.",
                parse_mode=None,
            )
        except Exception:
            logger.exception("Failed to deliver reminders failure report")
        return
    text, keyboard = _render_list(pending)
    await answer_text(message, text, parse_mode=None, reply_markup=keyboard)


@router.callback_query(F.data.startswith("rem:"))
async def handle_reminder_action(
    query: CallbackQuery, state: FSMContext | None = None
) -> None:
    """Cancel or postpone one reminder from the /reminders list."""
    parts = (query.data or "").split(":")
    if (
        len(parts) == 3
        and parts[1] == "page"
        and parts[2].isdigit()
        and query.message is not None
    ):
        try:
            pending = await _pending_for_chat(query.message.chat.id)
        except Exception:
            logger.exception("Failed to read reminders page")
            await query.answer(
                "Не удалось открыть список. Попробуйте /reminders ещё раз."
            )
            return
        page = int(parts[2])
        if page >= (len(pending) + _MAX_LISTED - 1) // _MAX_LISTED:
            await query.answer(_STALE)
            return
        text, keyboard = _render_list(pending, page)
        await query.answer()
        await edit_text(
            cast(Message, query.message), text, parse_mode=None, reply_markup=keyboard
        )
        return
    if (
        len(parts) not in (4, 5)
        or parts[1] not in ("c", "p", "n", "x", "a", "b", "t", "g", "e")
        or (len(parts) == 5 and not parts[4].isdigit())
    ):
        await query.answer("Некорректная кнопка")
        return
    _, action, reminder_id, fingerprint = parts[:4]
    page = int(parts[4]) if len(parts) == 5 else 0
    chat = query.message.chat if query.message is not None else None
    if chat is None:
        await query.answer(_STALE)
        return

    settings = get_settings()
    try:
        sent_action = action in ("a", "b", "t", "g", "e")
        now = _now()
        pending = await _pending_for_chat(chat.id)
        if sent_action:
            pending = [r for r in pending if r.due_at <= now] + [
                r
                for r in await asyncio.to_thread(list_sent, settings.vault_path)
                if r.chat_id == chat.id
            ]
        record = next((r for r in pending if r.id == reminder_id), None)
        if (
            record is None
            or _fingerprint(
                record, postponed_due_at(record.due_at, now) if action == "p" else None
            )
            != fingerprint
        ):
            await query.answer(_STALE)
            return

        if action in ("n", "e"):
            if state is None:
                await query.answer(_STALE)
                return
            entered_at = wait_started_at()
            token = secrets.token_hex(8)
            await state.clear()
            await state.update_data(
                reminder_id=record.id,
                reminder_fingerprint=fingerprint,
                reminder_wait_token=token,
                reminder_entered_at=entered_at,
                reminder_sent=sent_action,
            )
            if len(parts) == 5:
                await state.update_data(
                    reminder_list_page=page,
                    reminder_list_message_id=cast(Message, query.message).message_id,
                )
            await state.set_state(ReminderTimeState.waiting_for_input)
            wait_keyboard = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="Отменить", callback_data=f"rem:w:{token}"
                        )
                    ]
                ]
            )
            await query.answer()
            await answer_text(
                cast(Message, query.message),
                "Введите новое время, например «завтра в 9:30». "
                "Для отмены отправьте «-».\n"
                f"Жду до {wait_deadline(entered_at)} по твоему времени.",
                parse_mode=None,
                reply_markup=wait_keyboard,
            )
            return
        # A button on the same reminder supersedes the pending time edit.
        if (
            state is not None
            and await state.get_state() == ReminderTimeState.waiting_for_input.state
            and (await state.get_data()).get("reminder_id") == reminder_id
        ):
            await state.clear()
        if action == "x":
            changed = await asyncio.to_thread(
                change_reminder,
                settings.vault_path,
                record.id,
                chat.id,
                record.due_at,
                None,
            )
            await query.answer("Отменено" if changed else _STALE)
            if changed:
                await edit_text(
                    cast(Message, query.message),
                    "Напоминание отменено",
                    parse_mode=None,
                )
            return
        target = (
            now + timedelta(minutes=15)
            if action == "a"
            else now + timedelta(hours=1)
            if action == "b"
            else postponed_due_at(record.due_at, now)
            if action in ("p", "t")
            else None
        )
        changed = await asyncio.to_thread(
            change_reminder,
            settings.vault_path,
            record.id,
            chat.id,
            record.due_at,
            target,
            sent=None if sent_action else False,
        )
        result = (
            (
                f"Перенесено на {target:%d.%m %H:%M}"
                if target
                else "Готово"
                if action == "g"
                else "Отменено"
            )
            if changed
            else _STALE
        )
    except Exception:
        logger.exception("Failed to apply reminder action %s", action)
        await query.answer("Не удалось подтвердить действие. Проверьте /reminders.")
        return

    await query.answer(result)
    if sent_action:
        if changed:
            await edit_text(
                cast(Message, query.message),
                f"⏰ Напоминание: {record.text}\n\n{result}",
                parse_mode=None,
            )
        return
    # The action is already done; a failed redraw is only worth a log line.
    try:
        pending = await _pending_for_chat(chat.id)
        text, keyboard = _render_list(pending, page)
        await edit_text(query.message, text, parse_mode=None, reply_markup=keyboard)  # type: ignore[arg-type]
    except Exception:
        logger.exception("Failed to redraw reminders list")


def _delivery_keyboard(record: ReminderRecord) -> InlineKeyboardMarkup:
    fingerprint = _fingerprint(record)

    def button(label: str, action: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(
            text=label, callback_data=f"rem:{action}:{record.id}:{fingerprint}"
        )

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [button("Через 15 мин", "a"), button("Через час", "b")],
            [button("Завтра", "t"), button("Готово", "g")],
            [button("Изменить время", "e")],
        ]
    )


def _now() -> datetime:
    return owner_now()


async def run_reminder_ticker(
    bot: Bot,
    vault_path: Path | str,
    *,
    now_fn: Callable[[], datetime] = _now,
    interval: float = 60.0,
    once: bool = False,
) -> None:
    """Send every due reminder once per tick and mark it sent.

    A failed send is logged and left pending: ``mark_sent`` only runs after
    ``send_text`` succeeds, so the next tick retries it instead of the
    ticker itself dying. The whole tick body is also guarded: a corrupted
    ``reminders.jsonl`` (e.g. a ``UnicodeDecodeError`` from ``_read_all``'s
    unguarded ``read_text``) must not kill this background task forever --
    it is logged and retried on the next tick too. ``asyncio.CancelledError``
    is deliberately not caught here, so shutdown (``task.cancel()`` in
    ``bot/main.py``) still stops the loop.
    """
    delivered: set[tuple[str, datetime]] = set()
    while True:
        try:
            now = now_fn()
            records = await asyncio.to_thread(list_pending, vault_path)
            delivered.intersection_update(
                (record.id, record.due_at) for record in records
            )
            for record in records:
                if record.due_at > now:
                    continue
                # The list was read a moment ago; the owner may have cancelled
                # or postponed this one since, and that must win over sending.
                if not await asyncio.to_thread(
                    is_pending_at, vault_path, record.id, record.due_at
                ):
                    continue
                key = (record.id, record.due_at)
                try:
                    if key not in delivered:
                        await send_text(
                            bot,
                            chat_id=record.chat_id,
                            text=f"⏰ Напоминание: {record.text}",
                            parse_mode=None,
                            reply_markup=_delivery_keyboard(record),
                        )
                        delivered.add(key)
                except Exception:
                    logger.exception("Failed to send reminder %s", record.id)
                    continue
                try:
                    await asyncio.to_thread(
                        mark_sent, vault_path, record.id, now=now, due_at=record.due_at
                    )
                    delivered.discard(key)
                except Exception:
                    logger.exception("Failed to mark reminder %s sent", record.id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Reminder ticker tick failed")

        if once:
            return
        await asyncio.sleep(interval)
