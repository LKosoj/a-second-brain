import asyncio
import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from d_brain.bot import dashboard


def test_daily_counts_and_damaged_file(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "owner_today", lambda: date(2026, 12, 12))
    daily = tmp_path / "daily"
    daily.mkdir()
    path = daily / "2026-12-12.md"
    path.write_text("## 10:00 [text]\nТекст\n\n## 11:00 [d-brain]\nСлужебное\n")
    assert "Сегодня записей: **1**" in dashboard.build_home_text(tmp_path, 1)
    stats = dashboard.build_stats_text(tmp_path, 1)
    assert "Сохранено записей: **1**" in stats
    path.write_text(
        "## 10:00 [text]\n<!-- d-brain:entry-status: already_processed -->\nТекст\n"
    )
    assert dashboard._daily_counts(tmp_path, "2026-12-12") == (1, 1)
    assert "Обработано: **1**" in dashboard.build_stats_text(tmp_path, 1)
    assert stats.index("Сохранено записей") < stats.index("За 7 дней")
    path.write_bytes(b"\xff")
    assert "недоступны" in dashboard.build_home_text(tmp_path, 1)
    assert "Сохранённые записи за сегодня недоступны" in dashboard.build_stats_text(
        tmp_path, 1
    )
    path.unlink()
    assert dashboard._daily_counts(tmp_path, "2026-12-12") == (0, 0)


def test_backup_details(tmp_path):
    assert dashboard._backup_status(tmp_path, False) == "отключено"
    archive = tmp_path / "vault-x.tar.gz.gpg"
    archive.touch()
    assert "не подтверждена" in dashboard._backup_status(tmp_path, True)
    manifest = archive.with_name(archive.name + ".manifest.json")
    manifest.write_text("{}")
    assert "сведения о файлах недоступны" in dashboard._backup_status(tmp_path, True)
    manifest.write_text(
        json.dumps({"files": 4, "skipped": 2, "unreadable": 1, "verified": True})
    )
    status = dashboard._backup_status(tmp_path, True)
    assert "файлов: 4" in status and "пропущено: 2" in status
    assert "не прочитано: 1" in status and "содержимое проверено" in status


@pytest.mark.asyncio
async def test_late_home_does_not_replace_input(tmp_path, monkeypatch):
    session = SimpleNamespace(
        current_screen="home", meeting_input_lock=asyncio.Lock(), task_loaded_at=None
    )
    monkeypatch.setattr(dashboard, "get_dashboard_session", lambda *a, **k: session)
    started = asyncio.Event()
    release = asyncio.Event()
    original = asyncio.to_thread

    async def delayed(func, *args, **kwargs):
        if func is dashboard._attention_counts:
            started.set()
            await release.wait()
        return await original(func, *args, **kwargs)

    monkeypatch.setattr(dashboard.asyncio, "to_thread", delayed)
    render = AsyncMock()
    monkeypatch.setattr(dashboard, "render_dashboard", render)
    task = asyncio.create_task(
        dashboard.render_home(AsyncMock(), chat_id=1, vault_path=tmp_path)
    )
    await started.wait()
    session.current_screen = "goal_input"
    release.set()
    await task
    render.assert_not_awaited()


@pytest.mark.asyncio
async def test_attention_navigation_and_empty_queue(tmp_path, monkeypatch):
    from d_brain.bot.handlers import menu

    monkeypatch.setattr(menu, "owner_today", lambda: date(2026, 12, 12))
    daily = tmp_path / "daily"
    daily.mkdir()
    for day in range(1, 13):
        (daily / f"2026-11-{day:02}.md").write_text("## 10:00 [text]\nЗапись\n")
    (daily / "other.md").write_bytes(b"\xff")
    render = AsyncMock()
    monkeypatch.setattr(menu, "render_dashboard", render)
    query = SimpleNamespace(answer=AsyncMock())
    ctx = SimpleNamespace(
        data="menu:attention:daily:0",
        settings=SimpleNamespace(vault_path=tmp_path),
        query=query,
        bot=AsyncMock(),
        chat_id=1,
        session=SimpleNamespace(),
        message_id=1,
    )
    await menu._handle_core_callback(ctx)
    keyboard = render.await_args.kwargs["keyboard"].inline_keyboard
    callbacks = [button.callback_data for row in keyboard for button in row]
    assert "menu:daily:2026-11-12" in callbacks
    assert "menu:attention:daily:1" in callbacks and "menu:stats" in callbacks
    ctx.data = "menu:attention:daily:1"
    await menu._handle_core_callback(ctx)
    callbacks = [
        b.callback_data
        for row in render.await_args.kwargs["keyboard"].inline_keyboard
        for b in row
    ]
    assert (
        "menu:daily:2026-11-01" in callbacks and "menu:attention:daily:0" in callbacks
    )
    ctx.data = "menu:attention:todoist:0"
    await menu._handle_core_callback(ctx)
    assert "Нет записей" in render.await_args.kwargs["text"]
    queue = tmp_path / ".session" / "todoist-retry.json"
    queue.parent.mkdir()
    queue.write_text(json.dumps({"tasks": [{"content": "Позвонить"}]}))
    await menu._handle_core_callback(ctx)
    assert "Позвонить" in render.await_args.kwargs["text"]
    queue.write_bytes(b"\xff")
    await menu._handle_core_callback(ctx)
    assert query.answer.await_args.args[0] == "Сведения недоступны."


@pytest.mark.asyncio
async def test_input_follows_inflight_home_render(tmp_path, monkeypatch):
    session = SimpleNamespace(
        current_screen="home", meeting_input_lock=asyncio.Lock(), task_loaded_at=None
    )
    monkeypatch.setattr(dashboard, "get_dashboard_session", lambda *a, **k: session)
    monkeypatch.setattr(dashboard, "save_dashboard_session", lambda *a: None)
    entered, release = asyncio.Event(), asyncio.Event()
    texts = []

    async def render(*args, **kwargs):
        if kwargs["text"] != "Цель":
            entered.set()
            await release.wait()
        texts.append(kwargs["text"])

    monkeypatch.setattr(dashboard, "render_dashboard", render)
    home = asyncio.create_task(
        dashboard.render_home(AsyncMock(), chat_id=1, vault_path=tmp_path)
    )
    await entered.wait()
    goal = asyncio.create_task(
        dashboard.render_input(
            AsyncMock(),
            chat_id=1,
            message_id=1,
            text="Цель",
            screen="goal_input",
        )
    )
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(home, goal)
    assert texts[-1] == "Цель"


def test_stats_unreadable_session_keeps_daily_counts(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "owner_today", lambda: date(2026, 12, 12))
    monkeypatch.setattr(
        "d_brain.services.session.owner_today", lambda: date(2026, 12, 12)
    )
    daily = tmp_path / "daily"
    daily.mkdir()
    (daily / "2026-12-12.md").write_text("## 10:00 [text]\nЗапись\n")
    sessions = tmp_path / ".sessions" / "1"
    sessions.mkdir(parents=True)
    (sessions / "2026-12-12.jsonl").write_bytes(b"\xff")
    stats = dashboard.build_stats_text(tmp_path, 1)
    assert "Статистика записей недоступна" in stats
    assert "Сохранено записей: **1**" in stats


def test_stats_after_undo_and_attention_directions(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "owner_today", lambda: date(2026, 12, 12))
    monkeypatch.setattr(
        "d_brain.services.session.owner_today", lambda: date(2026, 12, 12)
    )
    sessions = tmp_path / ".sessions" / "1"
    sessions.mkdir(parents=True)
    (sessions / "2026-12-12.jsonl").write_text(
        '{"type":"text"}\n{"type":"undo"}\n'
    )
    attention = {"voice": 1, "daily": 1, "todoist": 0}
    stats = dashboard.build_stats_text(tmp_path, 1, attention=attention)
    assert "Получено сообщений: **1**" in stats
    assert "Сохранено записей: **0**" in stats
    assert "Ожидают обработки: **0**" in stats
    assert "кнопки" in stats and "/files" not in stats
    monkeypatch.setattr(dashboard, "_attention_counts", lambda *args: attention)
    assert "/files" in dashboard.build_stats_text(tmp_path, 1)
