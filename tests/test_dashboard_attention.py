import asyncio
import json
import threading
from types import SimpleNamespace

import pytest

from d_brain.bot import dashboard


def test_attention_counts_distinguish_voice_from_old_entries(tmp_path):
    daily = tmp_path / "daily"
    daily.mkdir()
    (daily / "2026-12-11.md").write_text(
        "## 09:00 [voice]\n<!-- d-brain:entry-status: voice_unrecognized -->\naudio\n"
        "## 10:00 [text]\ntext\n"
    )
    (daily / "2026-12-12.md").write_text(
        "## 09:00 [voice]\n<!-- d-brain:entry-status: voice_unrecognized -->\naudio\n"
    )
    (tmp_path / ".session").mkdir()
    (tmp_path / ".session/todoist-retry.json").write_text(
        json.dumps({"tasks": [{"content": "A"}]})
    )
    counts = dashboard._attention_counts(tmp_path, "2026-12-12")
    assert counts == {"todoist": 1, "voice": 2, "daily": 1}
    assert len(dashboard._attention_lines(counts)) == 3
    assert any(
        b.text == "Очередь Todoist: 1"
        for row in dashboard.build_home_keyboard(attention=counts).inline_keyboard
        for b in row
    )
    assert not dashboard._attention_lines(
        dashboard._attention_counts(tmp_path / "empty", "2026-12-12")
    )


def test_attention_bad_queue_and_session_file_are_reported(tmp_path):
    (tmp_path / ".session").mkdir()
    (tmp_path / ".session/todoist-retry.json").write_text('{"tasks": [{}]}')
    (tmp_path / ".sessions").write_text("unavailable")
    assert dashboard._attention_counts(tmp_path, "2026-12-12")["todoist"] is None
    text = dashboard.build_stats_text(tmp_path, 1)
    assert "Статистика записей недоступна" in text
    assert "Очередь Todoist: сведения недоступны" in text


def test_help_distinguishes_four_inputs():
    text = dashboard.build_help_text()
    assert all(
        word in text for word in ("Заметка:", "Вопрос:", "Поручение:", "Напоминание:")
    )
    assert "без записи в дневник" in text


@pytest.mark.asyncio
async def test_delayed_calendar_does_not_replace_goal_input(tmp_path, monkeypatch):
    gate = threading.Event()
    started = threading.Event()
    shown = []
    chat_id = 983561
    dashboard.clear_dashboard_session(chat_id)

    def fetch(*args):
        started.set()
        gate.wait(5)
        return SimpleNamespace(events=(), error="")

    async def render(*args, **kwargs):
        shown.append(kwargs["text"])

    monkeypatch.setattr(dashboard, "fetch_day", fetch)
    monkeypatch.setattr(dashboard, "render_dashboard", render)
    task = asyncio.create_task(
        dashboard.render_meeting_prep(
            object(), chat_id=chat_id, vault_path=tmp_path, calendar_ics_url="test"
        )
    )
    try:
        assert await asyncio.to_thread(started.wait, 5)
        await dashboard.render_input(
            object(),
            chat_id=chat_id,
            message_id=1,
            text="Ввод цели",
            screen="goal_input",
            vault_path=tmp_path,
        )
    finally:
        gate.set()
        await task
    assert shown == ["Ввод цели"]


@pytest.mark.asyncio
async def test_goal_input_is_last_when_calendar_render_is_delayed(
    tmp_path, monkeypatch
):
    started = asyncio.Event()
    release = asyncio.Event()
    shown = []
    chat_id = 983562
    dashboard.clear_dashboard_session(chat_id)

    async def render(*args, **kwargs):
        if kwargs["session"].current_screen == "meeting_prep":
            started.set()
            await release.wait()
        shown.append(kwargs["text"])

    monkeypatch.setattr(dashboard, "render_dashboard", render)
    task = asyncio.create_task(
        dashboard.render_meeting_prep(
            object(), chat_id=chat_id, vault_path=tmp_path, calendar_ics_url=""
        )
    )
    await started.wait()
    goal = asyncio.create_task(
        dashboard.render_input(
            object(), chat_id=chat_id, message_id=1, text="Ввод цели",
            screen="goal_input", vault_path=tmp_path,
        )
    )
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(task, goal)
    assert len(shown) == 2
    assert shown[-1] == "Ввод цели"


def test_home_attention_buttons_and_return():
    counts = {"voice": 2, "daily": 0, "todoist": None}
    keyboard = dashboard.build_home_keyboard(attention=counts)
    buttons = [b for row in keyboard.inline_keyboard for b in row]
    assert any(b.callback_data == "menu:attentionhome:voice:0" for b in buttons)
    assert not any(b.callback_data == "menu:attentionhome:daily:0" for b in buttons)
    assert not any(b.callback_data == "menu:attentionhome:todoist:0" for b in buttons)
    home = dashboard.build_attention_keyboard([], "voice", 0, 0, home=True)
    stats = dashboard.build_attention_keyboard([], "voice", 0, 0)
    assert home.inline_keyboard[-1][0].callback_data == "menu:home"
    assert stats.inline_keyboard[-1][0].callback_data == "menu:stats"


def test_home_tasks_show_loaded_counts_and_refresh(tmp_path):
    from datetime import UTC, datetime

    from d_brain.services.todoist_tasks import TodoistTask

    session = dashboard.get_dashboard_session(812345)
    session.task_loaded_at = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
    session.task_items = [TodoistTask(id="1", content="A", due="2000-01-01")]
    text = dashboard.build_home_text(tmp_path, 812345)
    assert "Задачи: **1**, просрочено: **1**" in text
    assert "12.12.2026 09:00" in text
    buttons = dashboard.build_home_keyboard(tasks_loaded=True).inline_keyboard
    assert any(b.text == "🔄 Обновить задачи" and b.callback_data == "menu:tasks"
               for row in buttons for b in row)
    session.task_items = []
    text = dashboard.build_home_text(tmp_path, 812345)
    assert "Задачи: **0**, просрочено: **0**" in text
    session.task_loaded_at = None
    assert "Задачи: **0**" not in dashboard.build_home_text(tmp_path, 812345)
