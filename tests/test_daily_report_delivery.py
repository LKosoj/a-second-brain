from datetime import date
from pathlib import Path

import pytest

from d_brain import run_daily_process
from d_brain.services.processor import CliProcessor


@pytest.mark.parametrize("status", [{}, {"empty_daily": True}, {"daily_error": "boom"}])
def test_disabled_notice_is_first_and_once(status):
    result = {**status, "disabled_steps_notice": "⛔ Отключены: проверка"}
    text = run_daily_process.build_scheduled_digest(date(2026, 12, 12), result, {})
    assert text.count("⛔ Отключены: проверка") == 1
    assert (
        text.index("⛔ Отключены") < text.index("За 12.12.2026")
        if "За 12.12.2026" in text
        else True
    )
    assert "⛔ Отключены" not in run_daily_process.build_scheduled_digest(
        date(2026, 12, 12), status, {}
    )


def test_notification_uses_current_results_and_buttons(tmp_path, monkeypatch):
    captured = {}
    monkeypatch.setattr(
        run_daily_process,
        "send_telegram_text_sync",
        lambda text, **kwargs: captured.update(text=text, **kwargs),
    )
    session = tmp_path / ".session"
    session.mkdir()
    (session / "execute.json").write_text('{"tasks_created": [{"content": "Старая"}]}')
    run_daily_process._notify_scheduled_digest(
        date(2026, 12, 12),
        tmp_path,
        {
            "daily": {"execute_data": {"tasks_created": [{"content": "Новая"}]}},
        },
    )
    assert "Новая" in captured["text"] and "Старая" not in captured["text"]
    buttons = captured["reply_markup"].inline_keyboard[0]
    assert [button.callback_data for button in buttons] == [
        "menu:daily:2026-12-12",
        "menu:reporttasks",
    ]


def test_reflect_failure_keeps_executed_results(tmp_path, monkeypatch):
    processor = CliProcessor(tmp_path / "vault")
    day = date(2026, 12, 12)
    daily = processor.vault_path / "daily" / f"{day}.md"
    daily.parent.mkdir(parents=True)
    daily.write_text("entry")
    monkeypatch.setattr(processor, "_ensure_daily_file", lambda day: daily)
    monkeypatch.setattr(processor, "_ensure_handoff_file", lambda: None)
    monkeypatch.setattr(processor, "_compact_handoff_file", lambda: None)
    monkeypatch.setattr(processor, "_log_graph_age_warning", lambda: None)
    monkeypatch.setattr(processor, "_daily_has_processable_entries", lambda path: True)
    workflow = processor._daily_workflow
    monkeypatch.setattr(workflow, "_capture", lambda *a, **k: ({}, 1))
    payload = {
        "entry_counts": {"processed": 1},
        "tasks_unconfirmed": [{"content": "A"}],
    }

    def execute(*args):
        workflow._execute_data = payload
        return payload

    monkeypatch.setattr(workflow, "_execute", execute)

    def fail(*args, **kwargs):
        raise ValueError("reflect failed")

    monkeypatch.setattr(workflow, "_reflect", fail)
    result = processor.process_daily(day, mode="scheduled")
    assert result["error"] == "reflect failed"
    assert result["execute_data"] == payload
    digest = run_daily_process.build_scheduled_digest(day, result, payload)
    assert "Не подтверждено, проверьте в Todoist: **1**" in digest
    assert "reflect failed" in digest


def test_cycle_assigns_retried_tasks_to_daily(
    tmp_path: Path, monkeypatch, write_vault_manifest
):
    processor = CliProcessor(tmp_path / "vault")
    write_vault_manifest(processor.vault_path)
    pending = [
        {"content": "A", "due_hint": "today"},
        {"content": "A", "due_hint": "tomorrow"},
    ]
    data = {
        "tasks_pending": pending,
        "deferred_task_entries": ["a", "a"],
        "entry_counts": {"processed": 0, "deferred": 2, "reviewed": 2, "skipped": 0},
    }
    daily = {
        "execute_data": data,
        "entry_counts": data["entry_counts"],
        "processed_entries": 0,
        "report": "",
    }
    monkeypatch.setattr(processor, "process_daily", lambda *a, **k: daily)
    audit = {
        "retried_pending": pending,
        "tasks_created": [
            {"content": "A", "id": "1"},
            {"content": "Проверка", "id": "2"},
        ],
        "tasks_unconfirmed": [{"content": "A", "due_hint": "tomorrow"}],
    }
    monkeypatch.setattr(
        processor,
        "_safe_audit_cycle_result",
        lambda **kw: audit if kw["cycle_name"] == "daily" else {},
    )
    monkeypatch.setattr(
        processor, "_run_control_plane_maintenance_workflow", lambda name: {}
    )
    monkeypatch.setattr(processor, "_refresh_qmd_index", lambda: None)
    result = processor.run_scheduled_cycle(date(2026, 12, 12))
    assert data["tasks_pending"] == []
    assert data["entry_counts"]["deferred"] == 0
    assert data["entry_counts"]["processed"] == 2
    assert data["tasks_created"] == [{"content": "A", "id": "1"}]
    assert data["tasks_unconfirmed"] == [{"content": "A", "due_hint": "tomorrow"}]
    assert result["audit_tasks_created"] == [{"content": "Проверка", "id": "2"}]


@pytest.mark.parametrize("succeeded", [True, False])
def test_yesterday_retry_is_reported_for_yesterday(
    tmp_path, monkeypatch, succeeded, write_vault_manifest
):
    processor = CliProcessor(tmp_path / "vault")
    write_vault_manifest(processor.vault_path)
    day = date(2026, 12, 12)
    task = {"content": "Проверить макет"}
    previous = {
        "entry_counts": {"reviewed": 1, "deferred": 1, "processed": 0, "skipped": 0},
        "tasks_pending": [task],
        "deferred_task_entries": ["проверить макет"],
    }
    monkeypatch.setattr(processor, "_daily_has_processable_entries", lambda path: True)
    monkeypatch.setattr(processor, "_load_pending_todoist_tasks", lambda: [task])
    monkeypatch.setattr(
        processor,
        "_retry_pending_todoist_tasks",
        lambda: [{**task, "id": "1"}] if succeeded else [],
    )
    today_data = {"tasks_created": [{**task, "id": "2"}]}
    monkeypatch.setattr(
        processor,
        "process_daily",
        lambda target, **kw: (
            {"execute_data": today_data}
            if target == day
            else {"execute_data": previous, "entry_counts": previous["entry_counts"]}
        ),
    )
    monkeypatch.setattr(processor, "_safe_audit_cycle_result", lambda **kw: {})
    monkeypatch.setattr(
        processor, "_run_control_plane_maintenance_workflow", lambda name: {}
    )
    monkeypatch.setattr(processor, "_refresh_qmd_index", lambda: None)
    result = processor.run_scheduled_cycle(day, catch_up=True)
    digest = run_daily_process.build_scheduled_digest(day, result, {})
    assert today_data["tasks_created"] == [{**task, "id": "2"}]
    if not succeeded:
        assert "Вчера — Ждут повтора: Проверить макет" in digest
        assert "Вчера — Созданы задачи" not in digest
        return
    assert "Вчера — Созданы задачи: Проверить макет" in digest
    assert "Ждут повтора" not in digest
    assert "Вчера: обработано 1, пропущено 0, отложено 0" in digest


def test_execute_marks_completed_work_before_report_file_failure(tmp_path, monkeypatch):
    processor = CliProcessor(tmp_path / "vault")
    day = date(2026, 12, 12)
    marked = []
    monkeypatch.setattr(processor, "_build_execute_prompt", lambda day: "execute")
    monkeypatch.setattr(processor, "_exclude_changed_capture_entries", lambda *a: None)
    monkeypatch.setattr(processor, "_claim_capture_entries", lambda *a, **k: ["entry"])
    monkeypatch.setattr(
        processor,
        "_run_json_phase",
        lambda *a, **k: {
            "tasks_created": [{"content": "Проверить макет", "id": "1"}],
            "thoughts_saved": [],
            "crm_updated": [],
        },
    )
    monkeypatch.setattr(
        processor,
        "_mark_daily_entries_processed",
        lambda day, entries: marked.extend(entries),
    )

    def save(name, value):
        if name == "execute.json":
            raise OSError("disk full")

    monkeypatch.setattr(processor, "_write_session_json", save)
    with pytest.raises(OSError, match="disk full"):
        processor._daily_workflow._execute(day, {"entries": []}, "")
    assert marked == ["entry"]
