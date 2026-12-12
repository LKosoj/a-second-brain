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
        b.text == "Подробнее"
        for row in dashboard.build_home_keyboard(attention=True).inline_keyboard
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
