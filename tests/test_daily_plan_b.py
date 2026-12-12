import json
from datetime import date

import pytest
from conftest import _write_vault_manifest

from d_brain.run_daily_process import _build_scheduled_digest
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
        lambda *a, **k: {"tasks_created": [{"content": "Вторая"}]},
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
    monkeypatch.setattr(processor, "_run_json_phase", lambda *a, **k: {})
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
    digest = _build_scheduled_digest(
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
    assert "Старая" in _build_scheduled_digest(date(2026, 12, 12), result, {})
