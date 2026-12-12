from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from aiogram.dispatcher.event.bases import SkipHandler

from d_brain.bot.handlers import reminders as handler
from d_brain.bot.states import ReminderTimeState
from d_brain.services.reminders import (
    Reminder,
    add_reminder,
    change_reminder,
    list_pending,
    mark_sent,
    parse_reminder,
)

NOW = datetime(2026, 3, 1, 8, tzinfo=UTC)


@pytest.mark.parametrize(
    "expression",
    [
        "в 123",
        "в 9:5",
        "в 12abc",
        "завтра в 123",
        "завтра в 9:5",
        "завтра в 12abc",
        "5 марта в 9:5",
        "в пятницу в 12abc",
        "через 2 часаabc",
        "через 2 днейabc",
        "в 24:00",
        "в 23:60",
        "31 февраля",
    ],
)
def test_invalid_time_is_never_partly_accepted(expression):
    assert parse_reminder(f"напомни {expression} дело", NOW) is None


@pytest.mark.parametrize("expression", ["в 12.30", "завтра в 12.30", "5 марта в 12.30"])
def test_dot_minutes(expression):
    result = parse_reminder(f"напомни {expression} дело", NOW)
    assert result is not None and (result.due_at.hour, result.due_at.minute) == (12, 30)
    assert result.text == "дело"


def test_relative_punctuation_and_leap_year():
    result = parse_reminder("напомни через 2 часа, позвонить", NOW)
    assert result == Reminder(NOW + timedelta(hours=2), "позвонить")
    leap = parse_reminder("напомни 29 февраля в 12:30 дело", NOW)
    assert leap is not None and leap.due_at == datetime(2028, 2, 29, 12, 30, tzinfo=UTC)
    leap = parse_reminder("напомни 29 февраля дело", datetime(2028, 3, 1, tzinfo=UTC))
    assert leap is not None and leap.due_at.year == 2032


class State:
    def __init__(self, data):
        self.data = data
        self.current = ReminderTimeState.waiting_for_input.state

    async def get_data(self):
        return self.data

    async def get_state(self):
        return self.current

    async def clear(self):
        self.current = None
        self.data = {}

    async def update_data(self, **kwargs):
        self.data.update(kwargs)

    async def set_state(self, value):
        self.current = value.state


@pytest.mark.asyncio
async def test_change_time_preserves_text_and_rejects_bad_input(tmp_path, monkeypatch):
    record = add_reminder(
        tmp_path, 1, Reminder(NOW + timedelta(days=1), "Позвонить"), now=NOW
    )
    state = State(
        {"reminder_id": record.id, "reminder_fingerprint": handler._fingerprint(record)}
    )
    message = SimpleNamespace(chat=SimpleNamespace(id=1), date=NOW)
    replies = []

    async def answer(message, text, **kwargs):
        replies.append((text, kwargs))

    monkeypatch.setattr(handler, "answer_text", answer)
    monkeypatch.setattr(
        handler, "get_settings", lambda: SimpleNamespace(vault_path=tmp_path)
    )
    await handler.apply_reminder_time(message, "завтра в 9:5", state)
    assert list_pending(tmp_path)[0].due_at == record.due_at
    assert state.current is not None
    await handler.apply_reminder_time(message, "29 февраля в 12:30", state)
    saved = list_pending(tmp_path)[0]
    assert saved.text == "Позвонить" and saved.due_at.year == 2028
    assert saved.due_at.hour == 12 and saved.due_at.minute == 30
    assert state.current is None and replies[-1][1]["reply_markup"]


def test_change_rejects_other_chat_stale_and_sent(tmp_path):
    record = add_reminder(tmp_path, 1, Reminder(NOW + timedelta(days=1), "A"), now=NOW)
    old = record.due_at
    assert change_reminder(tmp_path, record.id, 2, old, None) is None
    new = old + timedelta(days=1)
    assert change_reminder(tmp_path, record.id, 1, old, new) is not None
    assert change_reminder(tmp_path, record.id, 1, old, None) is None
    mark_sent(tmp_path, record.id, now=NOW)
    assert change_reminder(tmp_path, record.id, 1, new, None) is None


@pytest.mark.asyncio
async def test_wait_expiration_and_commands_do_not_capture_notes():
    state = State({"reminder_entered_at": 0})
    with pytest.raises(SkipHandler):
        await handler.handle_reminder_time_input(SimpleNamespace(text="заметка"), state)
    assert state.current is None
    state = State({})
    with pytest.raises(SkipHandler):
        await handler.handle_reminder_time_input(SimpleNamespace(text="/find"), state)
    assert state.current is None


@pytest.mark.asyncio
async def test_confirmation_buttons_target_one_current_reminder(tmp_path, monkeypatch):
    first = add_reminder(
        tmp_path, 1, Reminder(NOW + timedelta(days=1), "Первое"), now=NOW
    )
    second = add_reminder(
        tmp_path, 1, Reminder(NOW + timedelta(days=2), "Второе"), now=NOW
    )
    monkeypatch.setattr(
        handler, "get_settings", lambda: SimpleNamespace(vault_path=tmp_path)
    )
    monkeypatch.setattr(handler, "_now", lambda: NOW)
    answers = []

    async def ack(text="", **kwargs):
        answers.append(text)

    async def reply(*args, **kwargs):
        return None

    monkeypatch.setattr(handler, "answer_text", reply)
    monkeypatch.setattr(handler, "edit_text", reply)
    markup = handler.reminder_confirmation_keyboard(first)
    assert [button.text for button in markup.inline_keyboard[0]] == [
        "Изменить время",
        "Отменить",
    ]
    message = SimpleNamespace(chat=SimpleNamespace(id=1))
    query = SimpleNamespace(
        data=markup.inline_keyboard[0][0].callback_data, message=message, answer=ack
    )
    state = State({})
    await handler.handle_reminder_action(query, state)
    assert state.data["reminder_id"] == first.id
    query.data = markup.inline_keyboard[0][1].callback_data
    await handler.handle_reminder_action(query, state)
    assert [record.id for record in list_pending(tmp_path)] == [second.id]
    assert state.current is None
    await handler.handle_reminder_action(query, state)
    assert answers[-1] == handler._STALE
    query.data = (
        handler.reminder_confirmation_keyboard(second)
        .inline_keyboard[0][1]
        .callback_data
    )
    query.message = SimpleNamespace(chat=SimpleNamespace(id=2))
    await handler.handle_reminder_action(query, state)
    assert answers[-1] == handler._STALE
    assert list_pending(tmp_path)[0].id == second.id
