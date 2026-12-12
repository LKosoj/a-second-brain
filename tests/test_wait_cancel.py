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
