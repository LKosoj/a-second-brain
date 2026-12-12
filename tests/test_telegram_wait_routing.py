import time
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import Chat, Message, Update, User

from d_brain.bot.main import create_dispatcher
from d_brain.bot.states import DoCommandState


@pytest.mark.parametrize("kind", ["text", "voice", "document", "photo"])
async def test_expired_do_routes_first_message_normally(kind, tmp_path, monkeypatch):
    from d_brain.bot.handlers import document, photo, text, voice

    monkeypatch.setattr(
        "d_brain.config.get_settings", lambda: SimpleNamespace(vault_path=tmp_path)
    )
    dp = create_dispatcher()
    bot = Bot(token="123456:FAKE-TOKEN-FOR-TESTS-ONLYX")
    monkeypatch.setattr(
        bot.__class__, "__call__", AsyncMock(return_value=SimpleNamespace(message_id=1))
    )
    state = FSMContext(dp.storage, StorageKey(bot_id=bot.id, chat_id=100, user_id=42))
    await state.set_state(DoCommandState.waiting_for_input)
    await state.update_data(do_entered_at=1)
    module = {"text": text, "voice": voice, "document": document, "photo": photo}[kind]
    target = next(
        h
        for h in module.router.message.handlers
        if h.callback.__name__ == f"handle_{kind}"
    )
    seen = []

    async def capture(message, **kwargs):
        seen.append(message)

    monkeypatch.setattr(target, "callback", capture)
    content = {
        "text": {"text": "обычная запись"},
        "voice": {"voice": {"file_id": "x", "file_unique_id": "x", "duration": 1}},
        "document": {"document": {"file_id": "x", "file_unique_id": "x"}},
        "photo": {
            "photo": [{"file_id": "x", "file_unique_id": "x", "width": 1, "height": 1}]
        },
    }[kind]
    message = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=100, type="private"),
        from_user=User(id=42, is_bot=False, first_name="Test"),
        **content,
    )
    try:
        await dp.feed_update(bot, Update(update_id=1, message=message))
        assert len(seen) == 1
        assert await state.get_state() is None
    finally:
        await bot.session.close()


@pytest.mark.parametrize("kind", ["text", "document", "photo"])
async def test_forwarded_command_is_captured_with_origin(kind, tmp_path, monkeypatch):
    from d_brain.bot.handlers import document, forward, photo

    monkeypatch.setattr(
        "d_brain.config.get_settings", lambda: SimpleNamespace(vault_path=tmp_path)
    )
    dp = create_dispatcher()
    bot = Bot(token="123456:FAKE-TOKEN-FOR-TESTS-ONLYX")
    state = FSMContext(dp.storage, StorageKey(bot_id=bot.id, chat_id=100, user_id=42))
    await state.set_state(DoCommandState.waiting_for_input)
    await state.update_data(do_entered_at=time.time())
    module = {"text": forward, "document": document, "photo": photo}[kind]
    target = next(
        h
        for h in module.router.message.handlers
        if h.callback.__name__ == f"handle_{'forward' if kind == 'text' else kind}"
    )
    seen = []

    async def capture(message, **kwargs):
        seen.append(message)

    monkeypatch.setattr(target, "callback", capture)
    content = {
        "text": {"text": "/do dangerous"},
        "document": {
            "caption": "/do dangerous",
            "document": {"file_id": "x", "file_unique_id": "x"},
        },
        "photo": {
            "caption": "/do dangerous",
            "photo": [{"file_id": "x", "file_unique_id": "x", "width": 1, "height": 1}],
        },
    }[kind]
    message = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=100, type="private"),
        from_user=User(id=42, is_bot=False, first_name="Test"),
        forward_origin={
            "type": "hidden_user",
            "date": datetime.now(UTC),
            "sender_user_name": "Автор",
        },
        **content,
    )
    try:
        await dp.feed_update(bot, Update(update_id=1, message=message))
        assert len(seen) == 1
        assert seen[0].forward_origin.sender_user_name == "Автор"
        assert await state.get_state() is None
    finally:
        await bot.session.close()


async def test_do_command_updates_menu_then_cancel_restores_it(tmp_path, monkeypatch):
    from d_brain.bot import dashboard
    from d_brain.bot.handlers import do

    settings = SimpleNamespace(vault_path=tmp_path)
    monkeypatch.setattr("d_brain.config.get_settings", lambda: settings)
    monkeypatch.setattr(do, "get_settings", lambda: settings)
    monkeypatch.setattr(do, "answer_text", AsyncMock())
    session = SimpleNamespace(dashboard_message_id=123, current_screen="home")
    monkeypatch.setattr(dashboard, "get_dashboard_session", lambda *a, **k: session)
    screens = []

    async def render_input(*args, **kwargs):
        screens.append(kwargs["text"])
        session.current_screen = "do_input"

    async def render_home(*args, **kwargs):
        screens.append("home")
        session.current_screen = "home"

    monkeypatch.setattr(dashboard, "render_input", render_input)
    monkeypatch.setattr(dashboard, "render_home", render_home)
    dp = create_dispatcher()
    bot = Bot(token="123456:FAKE-TOKEN-FOR-TESTS-ONLYX")
    state = FSMContext(dp.storage, StorageKey(bot_id=bot.id, chat_id=100, user_id=42))
    message = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=100, type="private"),
        from_user=User(id=42, is_bot=False, first_name="Test"),
        text="/do",
    )
    try:
        await dp.feed_update(bot, Update(update_id=1, message=message))
        assert await state.get_state() == DoCommandState.waiting_for_input.state
        assert "Жду поручение" in screens[-1]
        await dp.feed_update(bot, Update(update_id=2, message=message))
        assert await state.get_state() is None
        assert screens[-1] == "home"
    finally:
        await bot.session.close()


def test_do_wait_expires_at_exactly_ten_minutes(monkeypatch):
    from d_brain.bot import states

    monkeypatch.setattr(states.time, "time", lambda: 1600.0)
    assert states.do_wait_expired(1000.0)
    assert not states.do_wait_expired(1000.001)


@pytest.mark.parametrize(
    "text,expected",
    [("/do сделать задачу", "сделать задачу"), ("/etc/hosts", "/etc/hosts")],
)
async def test_do_executes_inline_or_waiting_prompt(
    tmp_path, monkeypatch, text, expected
):
    from d_brain.bot.handlers import do

    monkeypatch.setattr(
        "d_brain.config.get_settings", lambda: SimpleNamespace(vault_path=tmp_path)
    )
    run = AsyncMock()
    monkeypatch.setattr(do, "process_request", run)
    dp = create_dispatcher()
    bot = Bot(token="123456:FAKE-TOKEN-FOR-TESTS-ONLYX")
    if text == "/etc/hosts":
        state = dp.fsm.get_context(bot=bot, chat_id=100, user_id=42)
        await state.set_state(DoCommandState.waiting_for_input)
        await state.update_data(do_entered_at=time.time())
    message = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=100, type="private"),
        from_user=User(id=42, is_bot=False, first_name="Test"),
        text=text,
    )
    try:
        await dp.feed_update(bot, Update(update_id=1, message=message))
        assert run.await_count == 1
        assert run.await_args.args[1] == expected
    finally:
        await bot.session.close()


@pytest.mark.parametrize("command, expected", [("/find", "поиска"), ("/why", "/why")])
async def test_command_wait_menu_shows_deadline(
    command, expected, tmp_path, monkeypatch
):
    from d_brain.bot import dashboard
    from d_brain.bot.handlers import find, why

    settings = SimpleNamespace(vault_path=tmp_path)
    monkeypatch.setattr("d_brain.config.get_settings", lambda: settings)
    monkeypatch.setattr(find, "answer_text", AsyncMock())
    monkeypatch.setattr(why, "answer_text", AsyncMock())
    session = SimpleNamespace(dashboard_message_id=123, current_screen="home")
    monkeypatch.setattr(dashboard, "get_dashboard_session", lambda *a, **k: session)
    render = AsyncMock()
    monkeypatch.setattr(dashboard, "render_input", render)
    dp = create_dispatcher()
    bot = Bot(token="123456:FAKE-TOKEN-FOR-TESTS-ONLYX")
    message = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=100, type="private"),
        from_user=User(id=42, is_bot=False, first_name="Test"),
        text=command,
    )
    try:
        await dp.feed_update(bot, Update(update_id=1, message=message))
        text = render.await_args.kwargs["text"]
        assert expected in text
        assert "Жду до" in text
    finally:
        await bot.session.close()


@pytest.mark.parametrize("action", ["expire", "cancel", "replace", "close"])
async def test_wait_menu_timer_does_not_restore_stale_screen(
    action, tmp_path, monkeypatch
):
    import asyncio

    from d_brain.bot import dashboard
    from d_brain.bot.handlers import do
    from d_brain.bot.states import FindCommandState

    settings = SimpleNamespace(vault_path=tmp_path)
    monkeypatch.setattr("d_brain.config.get_settings", lambda: settings)
    monkeypatch.setattr(do, "answer_text", AsyncMock())
    session = SimpleNamespace(dashboard_message_id=123, current_screen="home")
    monkeypatch.setattr(dashboard, "get_dashboard_session", lambda *a, **k: session)
    restored = AsyncMock()
    monkeypatch.setattr(dashboard, "render_home", restored)

    async def render_input(*args, **kwargs):
        session.current_screen = "do_input"

    monkeypatch.setattr(dashboard, "render_input", render_input)
    original_sleep = asyncio.sleep
    release = asyncio.Event()

    async def controlled_sleep(delay):
        await release.wait()

    dp = create_dispatcher()
    bot = Bot(token="123456:FAKE-TOKEN-FOR-TESTS-ONLYX")
    state = FSMContext(dp.storage, StorageKey(bot_id=bot.id, chat_id=100, user_id=42))
    message = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=100, type="private"),
        from_user=User(id=42, is_bot=False, first_name="Test"),
        text="/do",
    )
    try:
        monkeypatch.setattr(asyncio, "sleep", controlled_sleep)
        await dp.feed_update(bot, Update(update_id=1, message=message))
        await original_sleep(0)
        if action == "cancel":
            await state.clear()
        elif action == "replace":
            await state.set_state(FindCommandState.waiting_for_input)
        elif action == "close":
            session.dashboard_message_id = None
        release.set()
        await original_sleep(0)
        await original_sleep(0)
        assert restored.await_count == (1 if action == "expire" else 0)
        if action == "expire":
            assert await state.get_state() is None
            assert restored.await_args.kwargs["preferred_message_id"] == 123
    finally:
        release.set()
        await bot.session.close()


async def test_button_wait_menu_returns_home_when_expired(tmp_path, monkeypatch):
    import asyncio

    from aiogram.types import CallbackQuery

    from d_brain.bot import dashboard
    from d_brain.bot.handlers import do, menu

    settings = SimpleNamespace(vault_path=tmp_path)
    monkeypatch.setattr("d_brain.config.get_settings", lambda: settings)
    monkeypatch.setattr(menu, "get_settings", lambda: settings)
    monkeypatch.setattr(do, "get_settings", lambda: settings)
    session = SimpleNamespace(dashboard_message_id=123, current_screen="home")
    monkeypatch.setattr(dashboard, "get_dashboard_session", lambda *a, **k: session)
    monkeypatch.setattr(menu, "get_dashboard_session", lambda *a, **k: session)
    restored = AsyncMock()
    monkeypatch.setattr(dashboard, "render_home", restored)

    async def render_input(*args, **kwargs):
        session.current_screen = "do_input"

    monkeypatch.setattr(do, "render_input", render_input)
    original_sleep = asyncio.sleep
    release = asyncio.Event()

    async def controlled_sleep(delay):
        await release.wait()

    monkeypatch.setattr(asyncio, "sleep", controlled_sleep)
    dp = create_dispatcher()
    bot = Bot(token="123456:FAKE-TOKEN-FOR-TESTS-ONLYX")
    monkeypatch.setattr(bot.__class__, "__call__", AsyncMock())
    user = User(id=42, is_bot=False, first_name="Test")
    message = Message(
        message_id=123, date=datetime.now(UTC), chat=Chat(id=100, type="private")
    )
    callback = CallbackQuery(
        id="1", from_user=user, chat_instance="1", message=message, data="menu:do"
    )
    try:
        await dp.feed_update(bot, Update(update_id=1, callback_query=callback))
        await original_sleep(0)
        release.set()
        await original_sleep(0)
        await original_sleep(0)
        assert restored.await_count == 1
        assert restored.await_args.kwargs["preferred_message_id"] == 123
    finally:
        release.set()
        await bot.session.close()


@pytest.mark.parametrize(
    "wait_state,key,command",
    [
        ("goal", "goal_entered_at", "/help"),
        ("find", "find_entered_at", "/stats"),
        ("reminder", "reminder_entered_at", "/help"),
    ],
)
async def test_new_command_clears_previous_wait_before_dispatch(
    wait_state, key, command, tmp_path, monkeypatch
):
    from d_brain.bot.handlers import commands, menu
    from d_brain.bot.states import FindCommandState, ReminderTimeState

    monkeypatch.setattr(
        "d_brain.config.get_settings", lambda: SimpleNamespace(vault_path=tmp_path)
    )
    dp = create_dispatcher()
    bot = Bot(token="123456:FAKE-TOKEN-FOR-TESTS-ONLYX")
    state = FSMContext(dp.storage, StorageKey(bot_id=bot.id, chat_id=100, user_id=42))
    states = {
        "goal": menu.GoalEditState.waiting_for_text,
        "find": FindCommandState.waiting_for_input,
        "reminder": ReminderTimeState.waiting_for_input,
    }
    await state.set_state(states[wait_state])
    await state.update_data(**{key: time.time()})
    target = next(
        h
        for h in commands.router.message.handlers
        if h.callback.__name__ == ("cmd_help" if command == "/help" else "cmd_stats")
    )
    seen = []

    async def capture(message, **kwargs):
        seen.append(await state.get_state())

    monkeypatch.setattr(target, "callback", capture)
    message = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=100, type="private"),
        from_user=User(id=42, is_bot=False, first_name="Test"),
        text=command,
    )
    try:
        await dp.feed_update(bot, Update(update_id=1, message=message))
        assert seen == [None]
        assert await state.get_data() == {}
    finally:
        await bot.session.close()
