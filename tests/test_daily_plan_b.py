import json
from datetime import date

import pytest
from conftest import _write_vault_manifest

from d_brain.run_daily_process import build_scheduled_digest
from d_brain.services.processor import CliProcessor


@pytest.mark.parametrize("missing", [None, "   "])
def test_missing_task_is_not_marked_and_can_be_reprocessed(
    tmp_path, monkeypatch, missing
):
    day = date(2026, 12, 12)
    processor = CliProcessor(tmp_path / "vault")
    _write_vault_manifest(processor.vault_path)
    daily = processor._ensure_daily_file(day)
    daily.write_text("## 10:00 [text]\nПервая\n\n## 11:00 [text]\nВторая\n")
    snapshot = daily.read_text()
    capture = {
        "entries": [
            {
                "time": "10:00",
                "type": "text",
                "classification": "task",
                "task_content": missing,
            },
            {
                "time": "11:00",
                "type": "text",
                "classification": "task",
                "task_content": "Вторая",
            },
        ]
    }
    sent = []
    monkeypatch.setattr(processor, "_build_execute_prompt", lambda day: "")
    monkeypatch.setattr(
        processor,
        "_run_json_phase",
        lambda *a, **k: {"tasks_created": [{"id": "1", "content": "Вторая"}],
                         "thoughts_saved": [], "crm_updated": []},
    )
    monkeypatch.setattr(processor, "_normalize_saved_thoughts", lambda *a, **k: None)
    result = processor._daily_workflow._execute(day, capture, snapshot)
    assert result["missing_task_content"] == 1
    assert result["entry_counts"]["processed"] == 1
    text = daily.read_text()
    assert "already_processed" not in text.split("## 11:00")[0]
    assert "already_processed" in text.split("## 11:00")[1]
    retry = {
        "entries": [
            {
                "time": "10:00",
                "type": "text",
                "classification": "task",
                "task_content": "Первая",
            },
            {
                "time": "11:00",
                "type": "text",
                "classification": "task",
                "task_content": "Вторая",
            },
        ]
    }
    monkeypatch.setattr(
        processor, "_create_todoist_tasks", lambda tasks, **kw: sent.extend(tasks) or []
    )
    monkeypatch.setattr(
        processor, "_run_json_phase",
        lambda *a, **k: {"tasks_created": [], "thoughts_saved": [], "crm_updated": []},
    )
    snapshot = daily.read_text()
    processor._apply_entry_status_guardrails(
        day=day, capture_data=retry, snapshot=snapshot
    )
    processor._daily_workflow._execute(day, retry, snapshot)
    assert [task["content"] for task in sent] == ["Первая"]


def test_audit_dates_and_priorities_in_final_request(tmp_path, monkeypatch):
    processor = CliProcessor(tmp_path / "vault", todoist_api_key="token")
    dates = [
        "",
        "null",
        "на будущей неделе",
        "2027-02-31",
        "2028-02-29",
        "2027-03-01",
        "2027-03-02",
    ]
    issues = [
        {
            "title": str(i),
            "action": str(i),
            "due": due,
            "severity": ("high", "medium", "low")[max(0, i - 4)] if i >= 4 else "high",
        }
        for i, due in enumerate(dates)
    ]
    monkeypatch.setattr(
        processor, "_run_json_phase", lambda *a, **k: {"issues": issues}
    )
    monkeypatch.setattr(
        processor._project_catalog,
        "get_catalog",
        lambda **kw: {"available": False, "catalog": None},
    )
    monkeypatch.setattr(processor._project_router, "route_task", lambda *a, **kw: {})
    calls = []
    import subprocess

    def run(command, **kwargs):
        calls.extend(json.loads(command[-1])["tasks"])
        return subprocess.CompletedProcess(
            command, 0, json.dumps({"tasks": [{"id": str(i)} for i in range(3)]}), ""
        )

    monkeypatch.setattr("d_brain.services.todoist_tasks.run_in_process_group", run)
    result = processor.audit_cycle_result(
        cycle_name="daily", day=date(2026, 12, 12), result={}
    )
    assert len(result["issues"]) == 7
    assert [(t["priority"], t["dueString"]) for t in calls] == [
        ("p1", "2028-02-29"),
        ("p2", "2027-03-01"),
        ("p3", "2027-03-02"),
    ]
    issues[0]["due"] = "2027-01-01"
    calls.clear()
    processor.audit_cycle_result(cycle_name="daily", day=date(2026, 12, 12), result={})
    assert [t["content"] for t in calls] == ["0"]


def test_digest_shows_old_and_new_queue_once_and_yesterday_issue():
    old = {"content": "Старая"}
    new = {"content": "Новая"}
    result = {
        "empty_daily": True,
        "retry_tasks_pending": [old, new],
        "retry_tasks_created": [{"content": "Доставлена"}],
        "previous_daily": {
            "execute_data": {"tasks_pending": [old], "missing_task_content": 1}
        },
    }
    digest = build_scheduled_digest(
        date(2026, 12, 12), result, {"tasks_pending": [new]}
    )
    assert "ждёт повтора): **1**" in digest
    assert "Вчера — Ждут повтора: Старая" in digest
    assert "Вчера — требуют внимания" in digest
    assert "Доставлена" in digest


def test_old_queue_delivered_by_audit_is_reported_as_retry(tmp_path, monkeypatch):
    processor = CliProcessor(tmp_path / "vault")
    task = {"content": "Старая", "priority": 2, "due_hint": "2026-12-13"}
    processor._save_pending_todoist_tasks([task])
    monkeypatch.setattr(processor, "_retry_pending_todoist_tasks", lambda: [])
    monkeypatch.setattr(
        processor,
        "process_daily",
        lambda *a, **k: {
            "empty_daily": True,
            "report": "",
            "processed_entries": 0,
        },
    )

    def audit(**kwargs):
        queued = processor._load_pending_todoist_tasks()
        processor._save_pending_todoist_tasks([])
        return {
            "retried_pending": queued,
            "tasks_created": ([{"content": "Старая", "id": "1"}] if queued else []),
        }

    monkeypatch.setattr(processor, "_safe_audit_cycle_result", audit)
    monkeypatch.setattr(
        processor, "_run_control_plane_maintenance_workflow", lambda name: {}
    )
    monkeypatch.setattr(processor, "_refresh_qmd_index", lambda: None)
    result = processor._run_scheduled_cycle_locked(date(2026, 12, 12))
    assert result["retry_tasks_created"] == [{"content": "Старая", "id": "1"}]
    assert result["retry_tasks_pending"] == []
    assert result["audit_tasks_created"] == []
    assert "Старая" in build_scheduled_digest(date(2026, 12, 12), result, {})


def test_processed_duplicate_does_not_claim_later_duplicate(tmp_path):
    day = date(2026, 12, 12)
    processor = CliProcessor(tmp_path / "vault")
    _write_vault_manifest(processor.vault_path)
    daily = processor._ensure_daily_file(day)
    daily.write_text(
        "## 10:00 [text]\n<!-- d-brain:entry-status: already_processed -->\n"
        "Одинаково\n\n"
        "## 10:00 [text]\nОдинаково\n"
    )
    snapshot = daily.read_text()
    capture = {
        "entries": [
            {
                "time": "10:00",
                "type": "text",
                "classification": "skip",
                "skip_reason": "entry_status:already_processed",
            },
            {"time": "10:00", "type": "text", "classification": "note"},
        ]
    }
    claimed = processor._claim_capture_entries(day, capture, snapshot=snapshot)
    assert len(claimed) == 1
    daily.write_text(snapshot + "\n## 10:00 [text]\nОдинаково\n")
    processor._mark_daily_entries_processed(day, claimed)
    blocks = daily.read_text().split("## 10:00 [text]")[1:]
    assert ["already_processed" in block for block in blocks] == [True, True, False]


def test_catch_up_separates_old_queue_from_yesterday(tmp_path, monkeypatch):
    day = date(2026, 12, 12)
    processor = CliProcessor(tmp_path / "vault")
    old = {"content": "Старая", "priority": 1}
    processor._save_pending_todoist_tasks([old])
    previous_data = {
        "tasks_created": [
            {"content": "Старая", "id": "1"},
            {"content": "Вчерашняя", "id": "2"},
        ]
    }

    def process_previous(*args, **kwargs):
        processor._save_pending_todoist_tasks([])
        return {"execute_data": previous_data}

    monkeypatch.setattr(processor, "_daily_has_processable_entries", lambda path: True)
    monkeypatch.setattr(processor, "process_daily", process_previous)
    monkeypatch.setattr(
        processor, "_run_scheduled_cycle_locked", lambda *a, **k: {"report": ""}
    )
    result = processor.run_scheduled_cycle(day, catch_up=True)
    assert [t["content"] for t in result["retry_tasks_created"]] == ["Старая"]
    assert [t["content"] for t in previous_data["tasks_created"]] == ["Вчерашняя"]


def test_full_command_reports_unconfirmed_on_empty_day(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from d_brain.bot.handlers import process as handler

    result = {
        "empty_daily": True,
        "daily": {"empty_daily": True},
        "retry_tasks_unconfirmed": [{"content": "Проверить задачу"}],
    }
    captured = {}

    async def answer(*args, **kwargs):
        return object()

    async def edit(message, text, **kwargs):
        captured.update(text=text, **kwargs)

    class Processor:
        def run_scheduled_cycle(self, day):
            return result

    monkeypatch.setattr(handler, "_build_processor", lambda: Processor())
    monkeypatch.setattr(handler, "answer_text", answer)
    monkeypatch.setattr(handler, "edit_rich_text", edit)
    message = SimpleNamespace(from_user=SimpleNamespace(id=1))
    asyncio.run(handler.run_full_process(message))
    assert "Проверить задачу" in captured["text"]
    assert "Не подтверждено" in captured["text"]
    button = captured["reply_markup"].inline_keyboard[0][0]
    assert button.callback_data == "menu:reporttasks"


def test_partial_catch_up_keeps_old_relative_due_and_task_origin(tmp_path, monkeypatch):
    from d_brain.services.todoist_tasks import TodoistCreateResult, TodoistCreateStatus

    day = date(2026, 12, 12)
    processor = CliProcessor(tmp_path / "vault", todoist_api_key="token")
    old = {"content": "Старая", "priority": 1, "due_hint": "завтра"}
    new = {"content": "Вчерашняя", "priority": 1}
    processor._save_pending_todoist_tasks([old])
    sent = []

    def create(tasks, **kwargs):
        sent.append(tasks)
        return TodoistCreateResult(
            TodoistCreateStatus.CREATED, [{"content": "Вчерашняя", "id": "2"}],
            "fingerprint", unconfirmed=[tasks[0]],
        )

    monkeypatch.setattr("d_brain.services.processor.create_todoist_tasks", create)

    def process_previous(*args, **kwargs):
        created = processor._create_todoist_tasks([new])
        return {"execute_data": {
            "tasks_created": created,
            "tasks_unconfirmed": list(processor._todoist_unconfirmed),
        }}

    monkeypatch.setattr(processor, "_daily_has_processable_entries", lambda path: True)
    monkeypatch.setattr(processor, "process_daily", process_previous)
    monkeypatch.setattr(
        processor, "_run_scheduled_cycle_locked", lambda *a, **k: {"report": ""}
    )
    result = processor.run_scheduled_cycle(day, catch_up=True)
    assert sent[0][0]["due_hint"] == ""
    assert result["retry_tasks_unconfirmed"] == [old]
    previous = result["previous_daily"]["execute_data"]
    assert previous["tasks_created"] == [{"content": "Вчерашняя", "id": "2"}]
    assert previous["tasks_unconfirmed"] == []
    assert processor._load_pending_todoist_tasks() == []
    assert len(sent) == 1


def test_digest_shows_empty_maintenance_error_and_no_empty_entries_section():
    result = {
        "daily_error": "daily failed",
        "daily": {"error": "daily failed"},
        "periodic_cycles": [{"name": "maintenance.test", "result": {"error": ""}}],
    }
    digest = build_scheduled_digest(date(2026, 12, 12), result, {})
    assert "maintenance.test: ошибка (`unknown error`)" in digest
    assert "**Записи**" not in digest
    assert "\n\n\n" not in digest


def test_digest_has_single_blank_line_between_previous_and_entries():
    result = {
        "empty_daily": True,
        "previous_daily": {"execute_data": {"tasks_created": [{"content": "A"}]}},
    }
    digest = build_scheduled_digest(date(2026, 12, 12), result, {})
    assert "Вчера — Созданы задачи: A\n\n**Записи**" in digest
    assert "\n\n\n" not in digest


def test_partial_unconfirmed_matches_last_and_preserves_unmatched(
    tmp_path, monkeypatch
):
    from d_brain.services.todoist_tasks import TodoistCreateResult, TodoistCreateStatus

    processor = CliProcessor(tmp_path / "vault", todoist_api_key="token")
    first = {"content": "Задача", "due_hint": "сегодня"}
    second = {"content": "Задача", "due_hint": "завтра"}
    processor._save_pending_todoist_tasks([first, second])
    extra = {"content": "Неизвестный ответ"}

    def create(tasks, **kwargs):
        assert tasks[0] == tasks[1]
        return TodoistCreateResult(
            TodoistCreateStatus.CREATED, [{"content": "Задача", "id": "1"}],
            "fingerprint", unconfirmed=[tasks[1], extra],
        )

    monkeypatch.setattr("d_brain.services.processor.create_todoist_tasks", create)
    processor._create_todoist_tasks([])
    assert processor._todoist_unconfirmed == [second, extra]
