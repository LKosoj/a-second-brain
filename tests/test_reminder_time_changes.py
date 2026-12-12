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


def test_explicit_year_and_unprefixed_clock():
    now = datetime(2026, 12, 31, 12, tzinfo=UTC)
    for expression, expected in [
        ("завтра 18:30", datetime(2027, 1, 1, 18, 30, tzinfo=UTC)),
        ("5 марта 2028 года в 15:00", datetime(2028, 3, 5, 15, tzinfo=UTC)),
        ("в пятницу 18:30", datetime(2027, 1, 1, 18, 30, tzinfo=UTC)),
    ]:
        parsed = parse_reminder(f"напомни {expression} дело", now)
        assert parsed == Reminder(expected, "дело")
    for expression in [
        "5 марта 2028 года в 18:7",
        "29 февраля 2027 года",
        "5 марта 2026 года",
    ]:
        assert parse_reminder(f"напомни {expression} дело", now) is None
    assert parse_reminder("напомни завтра 123 дела", now).text == "123 дела"


def test_pages_limit_preview_and_reach_last(tmp_path, monkeypatch):
    monkeypatch.setattr(handler, "_now", lambda: NOW)
    records = [
        add_reminder(
            tmp_path, 1, Reminder(NOW + timedelta(days=i + 1), "!" * 500), now=NOW
        )
        for i in range(21)
    ]
    for count in (1, 5, 6, 21):
        page = (count - 1) // 5
        text, keyboard = handler._render_list(records[:count], page)
        assert f"Страница {page + 1}/{page + 1}" in text
        assert f"{count}." in text
        assert len(text) < 2000
        assert all(
            len(button.callback_data.encode()) <= 64
            for row in keyboard.inline_keyboard
            for button in row
        )
    assert len(records[-1].text) == 500


@pytest.mark.asyncio
async def test_ticker_retries_mark_without_resending_and_continues(
    tmp_path, monkeypatch
):
    import asyncio

    first = add_reminder(
        tmp_path, 1, Reminder(NOW - timedelta(minutes=1), "one"), now=NOW
    )
    add_reminder(tmp_path, 1, Reminder(NOW - timedelta(minutes=1), "two"), now=NOW)
    sent = []
    real_mark = handler.mark_sent
    attempts = 0

    async def send(*args, **kwargs):
        sent.append(kwargs["text"])

    def mark(path, reminder_id, **kwargs):
        nonlocal attempts
        if reminder_id == first.id:
            attempts += 1
            if attempts < 3:
                raise OSError("disk unavailable")
        real_mark(path, reminder_id, **kwargs)

    sleeps = 0

    async def sleep(_):
        nonlocal sleeps
        sleeps += 1
        if sleeps == 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(handler, "send_text", send)
    monkeypatch.setattr(handler, "mark_sent", mark)
    monkeypatch.setattr(handler.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await handler.run_reminder_ticker(None, tmp_path, now_fn=lambda: NOW)
    assert sent == ["⏰ Напоминание: one", "⏰ Напоминание: two"]
    assert attempts == 3 and not list_pending(tmp_path)


@pytest.mark.asyncio
async def test_second_page_navigation_and_change_time(tmp_path, monkeypatch):
    from zoneinfo import ZoneInfo

    from d_brain import clock

    monkeypatch.setattr(clock, "_configured", True)
    monkeypatch.setattr(clock, "_owner_zone", ZoneInfo("Europe/Moscow"))
    records = [
        add_reminder(
            tmp_path, 1, Reminder(NOW + timedelta(days=i + 1), f"дело {i}"), now=NOW
        )
        for i in range(6)
    ]
    monkeypatch.setattr(handler, "_now", lambda: NOW)
    monkeypatch.setattr(
        handler, "get_settings", lambda: SimpleNamespace(vault_path=tmp_path)
    )
    answers, edits, replies = [], [], []

    async def ack(text="", **kwargs):
        answers.append(text)

    async def edit(message, text, **kwargs):
        edits.append((text, kwargs))

    async def reply(message, text, **kwargs):
        replies.append(text)

    async def edit_message_text(**kwargs):
        edits.append((kwargs["text"], kwargs))

    monkeypatch.setattr(handler, "edit_text", edit)
    monkeypatch.setattr(handler, "answer_text", reply)
    bot = SimpleNamespace(edit_message_text=edit_message_text)
    msg = SimpleNamespace(chat=SimpleNamespace(id=1), message_id=7, date=NOW, bot=bot)
    query = SimpleNamespace(data="rem:page:1", message=msg, answer=ack)
    state = State({})
    await handler.handle_reminder_action(query, state)
    assert "дело 5" in edits[-1][0]
    query.data = edits[-1][1]["reply_markup"].inline_keyboard[0][2].callback_data
    await handler.handle_reminder_action(query, state)
    assert state.data["reminder_id"] == records[5].id
    await handler.apply_reminder_time(msg, "завтра в 9:5", state)
    assert state.current is not None
    await handler.apply_reminder_time(msg, "5 марта 2028 года в 15:00", state)
    assert list_pending(tmp_path)[-1].due_at == datetime(2028, 3, 5, 12, tzinfo=UTC)
    assert "Страница 2/2" in edits[-1][0]
    assert "дело 5" in replies[-1] and "05.03.2028" in replies[-1]


@pytest.mark.asyncio
async def test_duplicate_postpone_is_applied_once(tmp_path, monkeypatch):
    import asyncio

    record = add_reminder(
        tmp_path, 1, Reminder(NOW + timedelta(days=1), "дело"), now=NOW
    )
    monkeypatch.setattr(handler, "_now", lambda: NOW)
    monkeypatch.setattr(
        handler, "get_settings", lambda: SimpleNamespace(vault_path=tmp_path)
    )

    async def ack(text="", **kwargs):
        answers.append(text)

    async def edit(*args, **kwargs):
        pass

    answers = []
    monkeypatch.setattr(handler, "edit_text", edit)
    _, keyboard = handler._render_list([record])
    data = keyboard.inline_keyboard[0][1].callback_data
    message = SimpleNamespace(chat=SimpleNamespace(id=1))
    await asyncio.gather(
        *(
            handler.handle_reminder_action(
                SimpleNamespace(data=data, message=message, answer=ack)
            )
            for _ in range(2)
        )
    )
    assert list_pending(tmp_path)[0].due_at == record.due_at + timedelta(days=1)
    assert sum(answer == handler._STALE for answer in answers) == 1


def test_confirmation_relative_days_at_year_boundary(tmp_path, monkeypatch):
    from zoneinfo import ZoneInfo

    from d_brain import clock

    monkeypatch.setattr(clock, "_configured", True)
    monkeypatch.setattr(clock, "_owner_zone", ZoneInfo("Europe/Moscow"))
    now = datetime(2026, 12, 31, 12, tzinfo=ZoneInfo("Europe/Moscow"))
    monkeypatch.setattr(handler, "_now", lambda: now)
    for days, expected in [
        (0, "сегодня, 31.12.2026"),
        (1, "завтра, 01.01.2027"),
        (2, "02.01.2027"),
    ]:
        record = add_reminder(
            tmp_path, 1, Reminder(now + timedelta(days=days), "текст"), now=now
        )
        text = handler.format_reminder_confirmation(record)
        assert expected in text and "12:00" in text and "текст" in text


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("завтра, в 18:30,", datetime(2026, 3, 2, 18, 30, tzinfo=UTC)),
        ("через 1 час 30 минут", NOW + timedelta(hours=1, minutes=30)),
        ("завтра в 9 вечера", datetime(2026, 3, 2, 21, tzinfo=UTC)),
        ("завтра в 9 часов вечера", datetime(2026, 3, 2, 21, tzinfo=UTC)),
        ("в 18:00 послезавтра", datetime(2026, 3, 3, 18, tzinfo=UTC)),
        ("14 декабря 2026 г. в 11:00", datetime(2026, 12, 14, 11, tzinfo=UTC)),
    ],
)
def test_requested_time_phrases(expression, expected):
    assert parse_reminder(f"напомни {expression} позвонить", NOW) == Reminder(
        expected, "позвонить"
    )


@pytest.mark.parametrize(
    "expression",
    [
        "завтра, в 25:00",
        "завтра вечером",
        "через 1 час 90 минут",
        "завтра в 7 дня",
        "завтра в 7 ночи",
        "завтра в 7 часов ночи",
    ],
)
def test_unrecognised_time_is_not_silently_saved(expression):
    assert parse_reminder(f"напомни {expression} дело", NOW) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["read", "write"])
async def test_time_change_failure_clears_wait(tmp_path, monkeypatch, failure):
    record = add_reminder(
        tmp_path, 1, Reminder(NOW + timedelta(days=1), "дело"), now=NOW
    )
    state = State(
        {"reminder_id": record.id, "reminder_fingerprint": handler._fingerprint(record)}
    )
    message = SimpleNamespace(chat=SimpleNamespace(id=1), date=NOW)
    replies = []

    async def answer(message, text, **kwargs):
        replies.append(text)

    def fail(*args, **kwargs):
        raise OSError("test failure")

    monkeypatch.setattr(handler, "answer_text", answer)
    monkeypatch.setattr(
        handler, "get_settings", lambda: SimpleNamespace(vault_path=tmp_path)
    )
    monkeypatch.setattr(
        handler, "list_pending" if failure == "read" else "change_reminder", fail
    )
    await handler.apply_reminder_time(message, "завтра в 10", state)
    assert state.current is None
    assert "/reminders" in replies[-1]
    assert list_pending(tmp_path)[0].due_at == record.due_at


def test_year_and_evening_are_not_partly_accepted():
    assert parse_reminder("напомни 14 декабря 20267 г. в 11 дело", NOW) is None
    assert parse_reminder("напомни в 9 вечера дело", NOW) is None


@pytest.mark.asyncio
async def test_saved_time_is_confirmed_when_list_redraw_fails(tmp_path, monkeypatch):
    record = add_reminder(
        tmp_path, 1, Reminder(NOW + timedelta(days=1), "дело"), now=NOW
    )
    state = State(
        {
            "reminder_id": record.id,
            "reminder_fingerprint": handler._fingerprint(record),
            "reminder_list_page": 0,
            "reminder_list_message_id": 7,
        }
    )
    replies = []

    async def answer(message, text, **kwargs):
        replies.append(text)

    async def fail(**kwargs):
        raise OSError("redraw")

    monkeypatch.setattr(handler, "answer_text", answer)
    monkeypatch.setattr(
        handler, "get_settings", lambda: SimpleNamespace(vault_path=tmp_path)
    )
    message = SimpleNamespace(
        chat=SimpleNamespace(id=1),
        date=NOW,
        bot=SimpleNamespace(edit_message_text=fail),
    )
    await handler.apply_reminder_time(message, "завтра в 10", state)
    assert list_pending(tmp_path)[0].due_at.hour == 10
    assert "дело" in replies[-1] and "10:00" in replies[-1]


@pytest.mark.parametrize(
    ("phrase", "expected", "text"),
    [
        ("в 15:00, завтра позвонить", (13, 15, 0), "позвонить"),
        ("в 15:00 в понедельник созвон", (14, 15, 0), "созвон"),
        ("в 9:30, 15 декабря созвон", (15, 9, 30), "созвон"),
        ("через 1 час и 15 минут позвонить", (12, 13, 15), "позвонить"),
        ("в понедельник, в 15:00 созвон", (14, 15, 0), "созвон"),
        ("15 декабря, в 15:00 созвон", (15, 15, 0), "созвон"),
    ],
)
def test_audit_date_phrases(phrase, expected, text):
    now = datetime(2026, 12, 12, 12, tzinfo=UTC)
    result = parse_reminder(f"напомни {phrase}", now)
    assert result is not None
    assert (result.due_at.day, result.due_at.hour, result.due_at.minute) == expected
    assert result.text == text


@pytest.mark.parametrize(
    "phrase",
    [
        "в 9 завтра в понедельник созвон",
        "в 10:00, завтра в 18:1 позвонить",
        "в 9:30, 31 февраля созвон",
        "15 декабря, в 25:00 созвон",
    ],
)
def test_ambiguous_or_invalid_date_rejected(phrase):
    assert (
        parse_reminder(f"напомни {phrase}", datetime(2026, 12, 12, 12, tzinfo=UTC))
        is None
    )


def test_relative_minutes_cross_midnight():
    now = datetime(2026, 12, 12, 23, 30, tzinfo=UTC)
    assert parse_reminder("напомни через 1 час и 15 минут позвонить", now) == Reminder(
        datetime(2026, 12, 13, 0, 45, tzinfo=UTC), "позвонить"
    )


@pytest.mark.asyncio
async def test_naive_date_skipped_and_preserved_on_delivery(
    tmp_path, caplog, monkeypatch
):
    import json

    record = add_reminder(
        tmp_path, 1, Reminder(NOW - timedelta(minutes=1), "дело"), now=NOW
    )
    path = tmp_path / ".session" / "reminders.jsonl"
    invalid = json.loads(path.read_text().splitlines()[0])
    invalid["id"] = "broken"
    invalid["due_at"] = "2026-03-01T07:00:00"
    with path.open("a") as f:
        f.write(json.dumps(invalid) + "\n")
    assert [r.id for r in list_pending(tmp_path)] == [record.id]
    assert "Skipping corrupted reminder" in caplog.text
    sent = []

    async def send(*args, **kwargs):
        sent.append(kwargs)

    monkeypatch.setattr(handler, "send_text", send)
    await handler.run_reminder_ticker(None, tmp_path, now_fn=lambda: NOW, once=True)
    await handler.run_reminder_ticker(None, tmp_path, now_fn=lambda: NOW, once=True)
    assert len(sent) == 1
    assert any(
        json.loads(line)["id"] == "broken" for line in path.read_text().splitlines()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action,delta",
    [("a", timedelta(minutes=15)), ("b", timedelta(hours=1)), ("t", timedelta(days=1))],
)
async def test_delivery_buttons_reschedule_once_and_redeliver(
    tmp_path, monkeypatch, action, delta
):
    record = add_reminder(tmp_path, 1, Reminder(NOW, "дело"), now=NOW)
    mark_sent(tmp_path, record.id, now=NOW)
    monkeypatch.setattr(
        handler, "get_settings", lambda: SimpleNamespace(vault_path=tmp_path)
    )
    monkeypatch.setattr(handler, "_now", lambda: NOW)
    answers = []

    async def ack(text="", **kwargs):
        answers.append(text)

    async def edit(*args, **kwargs):
        pass

    monkeypatch.setattr(handler, "edit_text", edit)
    keyboard = handler._delivery_keyboard(record)
    buttons = [button for row in keyboard.inline_keyboard for button in row]
    data = next(
        b.callback_data for b in buttons if b.callback_data.split(":")[1] == action
    )
    query = SimpleNamespace(
        data=data, message=SimpleNamespace(chat=SimpleNamespace(id=1)), answer=ack
    )
    await handler.handle_reminder_action(query)
    await handler.handle_reminder_action(query)
    assert list_pending(tmp_path)[0].due_at == NOW + delta
    assert answers[-1] == handler._STALE
    sent = []

    async def send(*args, **kwargs):
        sent.append(kwargs)

    monkeypatch.setattr(handler, "send_text", send)
    await handler.run_reminder_ticker(
        None, tmp_path, now_fn=lambda: NOW + delta, once=True
    )
    await handler.run_reminder_ticker(
        None, tmp_path, now_fn=lambda: NOW + delta, once=True
    )
    assert len(sent) == 1 and sent[0]["reply_markup"]


@pytest.mark.asyncio
async def test_delivery_edit_cancel_done_and_other_chat(tmp_path, monkeypatch):
    record = add_reminder(tmp_path, 1, Reminder(NOW, "дело"), now=NOW)
    mark_sent(tmp_path, record.id, now=NOW)
    monkeypatch.setattr(
        handler, "get_settings", lambda: SimpleNamespace(vault_path=tmp_path)
    )
    monkeypatch.setattr(handler, "_now", lambda: NOW)
    answers = []

    async def ack(text="", **kwargs):
        answers.append(text)

    async def noop(*args, **kwargs):
        pass

    monkeypatch.setattr(handler, "edit_text", noop)
    monkeypatch.setattr(handler, "answer_text", noop)

    def data(action):
        return f"rem:{action}:{record.id}:{handler._fingerprint(record)}"

    message = SimpleNamespace(chat=SimpleNamespace(id=2), date=NOW)
    query = SimpleNamespace(data=data("a"), message=message, answer=ack)
    await handler.handle_reminder_action(query)
    assert answers[-1] == handler._STALE
    message.chat.id = 1
    query.data = data("e")
    state = State({})
    await handler.handle_reminder_action(query, state)
    await handler.handle_reminder_time_input(SimpleNamespace(text="-"), state)
    assert state.current is None and not list_pending(tmp_path)
    await handler.handle_reminder_action(query, state)
    await handler.apply_reminder_time(message, "в 15:00, завтра", state)
    assert len(list_pending(tmp_path)) == 1
    await handler.handle_reminder_action(query, state)
    assert answers[-1] == handler._STALE

    other = add_reminder(tmp_path, 1, Reminder(NOW, "готово"), now=NOW)
    mark_sent(tmp_path, other.id, now=NOW)
    query.data = f"rem:g:{other.id}:{handler._fingerprint(other)}"
    await handler.handle_reminder_action(query, state)
    await handler.handle_reminder_action(query, state)
    assert answers[-1] == handler._STALE


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["a", "g", "e"])
async def test_delivery_button_pressed_before_send_returns(
    tmp_path, monkeypatch, action
):
    add_reminder(tmp_path, 1, Reminder(NOW, "дело"), now=NOW)
    monkeypatch.setattr(
        handler, "get_settings", lambda: SimpleNamespace(vault_path=tmp_path)
    )
    monkeypatch.setattr(handler, "_now", lambda: NOW)

    async def noop(*args, **kwargs):
        pass

    monkeypatch.setattr(handler, "edit_text", noop)
    monkeypatch.setattr(handler, "answer_text", noop)
    answers = []

    async def ack(text="", **kwargs):
        answers.append(text)

    state = State({})
    message = SimpleNamespace(chat=SimpleNamespace(id=1), date=NOW)

    async def send(*args, **kwargs):
        buttons = [b for row in kwargs["reply_markup"].inline_keyboard for b in row]
        data = next(
            b.callback_data for b in buttons if b.callback_data.split(":")[1] == action
        )
        query = SimpleNamespace(data=data, message=message, answer=ack)
        await handler.handle_reminder_action(query, state)
        assert answers[-1] != handler._STALE

    monkeypatch.setattr(handler, "send_text", send)
    await handler.run_reminder_ticker(None, tmp_path, now_fn=lambda: NOW, once=True)
    if action == "a":
        assert list_pending(tmp_path)[0].due_at == NOW + timedelta(minutes=15)
    elif action == "g":
        assert not list_pending(tmp_path)
        assert answers[-1] == "Готово"
    else:
        await handler.apply_reminder_time(message, "через 1 час", state)
        assert list_pending(tmp_path)[0].due_at == NOW + timedelta(hours=1)


@pytest.mark.asyncio
async def test_ambiguous_time_requires_choice_and_old_button_is_stale(
    tmp_path, monkeypatch
):
    from unittest.mock import AsyncMock

    state = State({})
    message = SimpleNamespace(chat=SimpleNamespace(id=1), date=NOW)
    answer = AsyncMock()
    monkeypatch.setattr(handler, "answer_text", answer)
    monkeypatch.setattr(
        handler, "get_settings", lambda: SimpleNamespace(vault_path=tmp_path)
    )
    monkeypatch.setattr(handler, "_now", lambda: NOW)
    assert await handler.offer_ambiguous_reminder(
        message, "напомни завтра в 9,30 позвонить", state
    )
    assert not list_pending(tmp_path)
    markup = answer.await_args.kwargs["reply_markup"]
    assert [row[0].text[-5:] for row in markup.inline_keyboard[:2]] == [
        "09:00",
        "09:30",
    ]
    callback = SimpleNamespace(
        data=markup.inline_keyboard[1][0].callback_data,
        message=message,
        answer=AsyncMock(),
    )
    await handler.choose_ambiguous_reminder(callback, state)
    assert len(list_pending(tmp_path)) == 1
    assert list_pending(tmp_path)[0].text == "позвонить"
    await handler.choose_ambiguous_reminder(callback, state)
    assert len(list_pending(tmp_path)) == 1
    callback.answer.assert_awaited_with(handler._STALE)


@pytest.mark.asyncio
async def test_ambiguous_time_can_be_cancelled_or_entered_manually(
    tmp_path, monkeypatch
):
    from unittest.mock import AsyncMock

    state = State({})
    message = SimpleNamespace(chat=SimpleNamespace(id=1), date=NOW)
    monkeypatch.setattr(handler, "answer_text", AsyncMock())
    monkeypatch.setattr(
        handler, "get_settings", lambda: SimpleNamespace(vault_path=tmp_path)
    )
    await handler.offer_ambiguous_reminder(message, "напомни завтра в 9,30 дело", state)
    await handler.apply_reminder_time(message, "-", state)
    assert not list_pending(tmp_path)
    await handler.offer_ambiguous_reminder(message, "напомни завтра в 9,30 дело", state)
    await handler.apply_reminder_time(message, "завтра в 10", state)
    assert len(list_pending(tmp_path)) == 1
    assert list_pending(tmp_path)[0].text == "дело"


@pytest.mark.asyncio
async def test_ambiguous_double_choice_saves_once(tmp_path, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage

    state = FSMContext(
        storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=1, user_id=1)
    )
    message = SimpleNamespace(chat=SimpleNamespace(id=1), date=NOW)
    answer = AsyncMock()
    monkeypatch.setattr(handler, "answer_text", answer)
    monkeypatch.setattr(
        handler, "get_settings", lambda: SimpleNamespace(vault_path=tmp_path)
    )
    monkeypatch.setattr(handler, "_now", lambda: NOW)
    await handler.offer_ambiguous_reminder(message, "напомни завтра в 9,30 дело", state)
    button = answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
    callbacks = [
        SimpleNamespace(data=button.callback_data, message=message, answer=AsyncMock())
        for _ in range(2)
    ]
    await asyncio.gather(
        *(handler.choose_ambiguous_reminder(callback, state) for callback in callbacks)
    )
    assert len(list_pending(tmp_path)) == 1


@pytest.mark.asyncio
async def test_ambiguous_choice_reports_save_error(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    state = State({})
    message = SimpleNamespace(chat=SimpleNamespace(id=1), date=NOW)
    answer = AsyncMock()
    monkeypatch.setattr(handler, "answer_text", answer)
    monkeypatch.setattr(
        handler, "get_settings", lambda: SimpleNamespace(vault_path=tmp_path)
    )
    await handler.offer_ambiguous_reminder(message, "напомни завтра в 9,30 дело", state)
    button = answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
    callback = SimpleNamespace(
        data=button.callback_data, message=message, answer=AsyncMock()
    )
    def fail(*args, **kwargs):
        raise OSError("save failed")

    monkeypatch.setattr(handler, "add_reminder", fail)
    await handler.choose_ambiguous_reminder(callback, state)
    assert "Не удалось" in callback.answer.await_args.args[0]


@pytest.mark.parametrize(
    "phrase",
    [
        "напомни мне завтра в 9,30 позвонить",
        "Напомни, пожалуйста, завтра в 9,30 позвонить",
        "напомни завтра 9,30 позвонить",
    ],
)
async def test_ambiguous_time_with_intro_words_requires_choice(phrase, monkeypatch):
    from unittest.mock import AsyncMock

    state = State({})
    message = SimpleNamespace(chat=SimpleNamespace(id=1), date=NOW)
    answer = AsyncMock()
    monkeypatch.setattr(handler, "answer_text", answer)
    assert await handler.offer_ambiguous_reminder(message, phrase, state)
    assert "позвонить" in answer.await_args.args[1]
    buttons = answer.await_args.kwargs["reply_markup"].inline_keyboard
    assert [row[0].text[-5:] for row in buttons[:2]] == ["09:00", "09:30"]
