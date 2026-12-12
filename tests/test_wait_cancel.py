from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from d_brain.bot.handlers import brief, do, find, why


@pytest.mark.parametrize("flow", ["do", "why", "find", "brief"])
async def test_wait_prompt_has_deadline_and_button_for_its_own_wait(monkeypatch, flow):
    storage = MemoryStorage()
    state = FSMContext(storage, StorageKey(bot_id=1, chat_id=1, user_id=1))
    module = {"do": do, "why": why, "find": find, "brief": brief}[flow]
    answer = AsyncMock()
    monkeypatch.setattr(module, "answer_text", answer)
    message = SimpleNamespace()

    async def start():
        if flow == "brief":
            await brief.start_brief_flow(message, state, "topic")
        else:
            await getattr(module, f"start_{flow}_flow")(message, state)

    await start()
    assert "Жду до " in answer.await_args.args[1]
    first = answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
    assert first.text == "Отменить"
    await start()
    second = answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
    assert first.callback_data != second.callback_data
    stale = SimpleNamespace(data=first.callback_data, answer=AsyncMock())
    await do.cancel_wait(stale, state)
    assert await state.get_state() is not None
    assert stale.answer.await_args.args[0] == "Кнопка устарела"
    current = SimpleNamespace(data=second.callback_data, answer=AsyncMock())
    await do.cancel_wait(current, state)
    assert await state.get_state() is None


async def test_goal_edit_cancel_only_applies_to_its_own_prompt(monkeypatch, tmp_path):
    from d_brain.bot import dashboard
    from d_brain.bot.handlers import menu

    state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=1, user_id=1))
    render = AsyncMock()
    monkeypatch.setattr(menu, "render_input", render)
    ctx = SimpleNamespace(
        data="menu:goaledit",
        query=SimpleNamespace(answer=AsyncMock()),
        state=state,
        bot=AsyncMock(),
        chat_id=1,
        message_id=2,
        settings=SimpleNamespace(vault_path=tmp_path),
    )
    await menu._handle_goal_callback(ctx)
    first = render.await_args.kwargs
    assert "заменит" in first["text"] and "Жду до" in first["text"]
    assert dashboard.navigation_row(first["back"])[0][0] == "Отменить"
    await menu._handle_goal_callback(ctx)
    second = render.await_args.kwargs
    await do.cancel_wait(SimpleNamespace(data=first["back"], answer=AsyncMock()), state)
    assert await state.get_state() == menu.GoalEditState.waiting_for_text.state
    await do.cancel_wait(
        SimpleNamespace(data=second["back"], answer=AsyncMock()), state
    )
    assert await state.get_state() is None
