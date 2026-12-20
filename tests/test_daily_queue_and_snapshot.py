import json
from datetime import date

import pytest
from conftest import _write_vault_manifest

from d_brain.services.processor import CliProcessor


def test_invalid_todoist_queue_stops_execution_and_preserves_retry(
    tmp_path, monkeypatch
):
    processor = CliProcessor(tmp_path / "vault")
    _write_vault_manifest(processor.vault_path)
    day = date(2026, 12, 12)
    daily = processor._ensure_daily_file(day)
    daily.write_text("## 10:00 [text]\nЗадача Б\n")
    snapshot = daily.read_text()
    queue = processor._todoist_retry_path()
    queue.parent.mkdir(parents=True, exist_ok=True)
    queue.write_text('{"tasks": [')
    capture = {
        "entries": [
            {
                "time": "10:00",
                "type": "text",
                "classification": "task",
                "task_content": "Б",
            }
        ]
    }
    sent = []
    monkeypatch.setattr(processor, "_run_json_phase", lambda *a, **k: sent.append(1))
    with pytest.raises(RuntimeError, match="очередь Todoist"):
        processor._daily_workflow._execute(day, capture, snapshot)
    assert queue.read_text() == '{"tasks": ['
    assert daily.read_text() == snapshot
    assert sent == []
    queue.write_text(json.dumps({"tasks": [{"content": "А"}]}))
    assert processor._load_pending_todoist_tasks() == [{"content": "А"}]
    queue.unlink()
    assert processor._load_pending_todoist_tasks() == []


def test_capture_uses_snapshot_and_never_matches_service_or_other_entry(tmp_path):
    processor = CliProcessor(tmp_path / "vault")
    _write_vault_manifest(processor.vault_path)
    day = date(2026, 12, 12)
    daily = processor._ensure_daily_file(day)
    snapshot = "## 10:00 [text]\nА\n\n## 11:00 [d-brain]\nОтчёт\n"
    daily.write_text(snapshot + "\n## 12:00 [text]\nБ\n")
    prompt = processor._build_capture_prompt(day, snapshot=snapshot)
    section = prompt.split("=== CORE: today_daily ===", 1)[1].split(
        "=== END CORE: today_daily ===", 1
    )[0]
    assert "А" in section and "Б" not in section
    capture = {
        "entries": [
            {
                "time": "10:00",
                "type": "text",
                "classification": "task",
                "task_content": "А",
            },
            {
                "time": "12:00",
                "type": "text",
                "classification": "task",
                "task_content": "Б",
            },
            {
                "time": "11:00",
                "type": "d-brain",
                "classification": "task",
                "task_content": "Отчёт",
            },
        ]
    }
    processor._exclude_changed_capture_entries(day, capture, snapshot)
    assert [e["classification"] for e in capture["entries"]] == ["task", "skip", "skip"]


def test_optional_session_context_is_unavailable_when_sessions_is_file(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / ".sessions").write_text("unavailable")
    processor = CliProcessor(vault)
    assert processor._get_session_context(123) == ""
    assert (
        processor._build_conversation_memory_block("Что решили по проекту?", 123) == ""
    )


def test_invalid_task_in_queue_is_not_silently_discarded(tmp_path):
    processor = CliProcessor(tmp_path / "vault")
    queue = processor._todoist_retry_path()
    queue.parent.mkdir(parents=True)
    original = json.dumps({"tasks": [{"content": "А"}, {}]})
    queue.write_text(original)
    with pytest.raises(RuntimeError, match="очереди Todoist"):
        processor._load_pending_todoist_tasks()
    assert queue.read_text() == original


def test_entries_same_time_match_source_content_before_order(tmp_path):
    processor = CliProcessor(tmp_path / "vault")
    day = date(2026, 12, 12)
    daily = processor._get_daily_file(day)
    daily.parent.mkdir(parents=True)
    snapshot = (
        "## 10:00 [text]\n<!-- d-brain:entry-status: already_processed -->\n"
        "> Идентификатор источника: `telegram:42:1`\nА\n"
        "## 10:00 [text]\n> Идентификатор источника: `telegram:42:2`\nБ\n"
    )
    daily.write_text(snapshot)
    capture = {
        "entries": [
            {"time": "10:00", "type": "text", "content": "Б", "classification": "task"},
            {"time": "10:00", "type": "text", "content": "А", "classification": "task"},
        ]
    }
    processor._apply_entry_status_guardrails(
        day=day, capture_data=capture, snapshot=snapshot
    )
    assert [entry["classification"] for entry in capture["entries"]] == ["task", "skip"]


def test_scheduled_cycle_reports_invalid_queue(tmp_path, monkeypatch):
    from contextlib import nullcontext

    processor = CliProcessor(tmp_path / "vault")
    queue = processor._todoist_retry_path()
    queue.parent.mkdir(parents=True)
    queue.write_text("{")
    monkeypatch.setattr(processor, "_scheduled_process_lock", lambda: nullcontext())
    result = processor.run_scheduled_cycle(date(2026, 12, 12))
    assert "очередь Todoist" in result["error"]


def test_restored_queue_sends_old_and_new_once(tmp_path, monkeypatch):
    from d_brain.services.todoist_tasks import TodoistCreateResult, TodoistCreateStatus

    processor = CliProcessor(tmp_path / "vault")
    queue = processor._todoist_retry_path()
    queue.parent.mkdir(parents=True)
    queue.write_text(json.dumps({"tasks": [{"content": "А"}]}))
    sent = []

    def create(tasks, **kwargs):
        sent.extend(task["content"] for task in tasks)
        return TodoistCreateResult(TodoistCreateStatus.CREATED, [], "test")

    monkeypatch.setattr("d_brain.services.processor.create_todoist_tasks", create)
    processor._create_todoist_tasks([{"content": "Б"}])
    assert sent == ["А", "Б"]
    assert processor._load_pending_todoist_tasks() == []


def test_ambiguous_source_text_is_deferred_and_missing_content_keeps_order(tmp_path):
    processor = CliProcessor(tmp_path / "vault")
    day = date(2026, 12, 12)
    daily = processor._get_daily_file(day)
    daily.parent.mkdir(parents=True)
    snapshot = "## 10:00 [text]\nА\n## 10:00 [text]\nБ\n"
    daily.write_text(snapshot)
    ambiguous = {
        "entries": [
            {
                "time": "10:00",
                "type": "text",
                "content": "Перефразировано",
                "classification": "task",
            }
        ]
    }
    processor._exclude_changed_capture_entries(day, ambiguous, snapshot)
    assert ambiguous["entries"][0]["classification"] == "skip"
    ordered = {
        "entries": [
            {"time": "10:00", "type": "text", "classification": "task"},
            {"time": "10:00", "type": "text", "classification": "task"},
        ]
    }
    processor._exclude_changed_capture_entries(day, ordered, snapshot)
    assert [entry["classification"] for entry in ordered["entries"]] == ["skip", "skip"]
    partial = {"entries": [{"time": "10:00", "type": "text", "classification": "task"}]}
    processor._exclude_changed_capture_entries(day, partial, snapshot)
    assert partial["entries"][0]["classification"] == "skip"
    same = snapshot.replace("Б", "А")
    daily.write_text(same)
    ordered = {
        "entries": [
            {"time": "10:00", "type": "text", "classification": "task"},
            {"time": "10:00", "type": "text", "classification": "task"},
        ]
    }
    processor._exclude_changed_capture_entries(day, ordered, same)
    assert [entry["classification"] for entry in ordered["entries"]] == ["task", "task"]


@pytest.mark.parametrize("second_content", ["Б", None])
def test_duplicate_model_entries_never_claim_different_source_text(
    tmp_path, second_content
):
    processor = CliProcessor(tmp_path / "vault")
    day = date(2026, 12, 12)
    daily = processor._get_daily_file(day)
    daily.parent.mkdir(parents=True)
    snapshot = (
        "## 10:00 [text]\nА\n"
        "## 10:00 [text]\n> Источник: [Открыть](https://t.me/c/42/2)\n"
        "> Идентификатор источника: `telegram:42:2`\nБ\n"
    )
    daily.write_text(snapshot)
    capture = {
        "entries": [
            {"time": "10:00", "type": "text", "content": "Б", "classification": "task"},
            {
                "time": "10:00",
                "type": "text",
                "content": second_content,
                "classification": "task",
                "task_content": "Б",
            },
        ]
    }
    processor._exclude_changed_capture_entries(day, capture, snapshot)
    assert [entry["classification"] for entry in capture["entries"]] == ["task", "skip"]
    assert len(processor._claim_capture_entries(day, capture, snapshot=snapshot)) == 1


def test_incomplete_classification_of_identical_entries_defers_until_retry(tmp_path):
    processor = CliProcessor(tmp_path / "vault")
    day = date(2026, 12, 12)
    daily = processor._get_daily_file(day)
    daily.parent.mkdir(parents=True)
    snapshot = (
        "## 10:00 [text]\n<!-- d-brain:entry-status: already_processed -->\nА\n"
        "## 10:00 [text]\nА\n"
    )
    daily.write_text(snapshot)
    task = {
        "time": "10:00",
        "type": "text",
        "classification": "task",
        "task_content": "А",
    }
    partial = {"entries": [task.copy()]}
    processor._apply_entry_status_guardrails(
        day=day, capture_data=partial, snapshot=snapshot
    )
    processor._exclude_changed_capture_entries(day, partial, snapshot)
    assert partial["entries"][0]["skip_reason"] == "entry_changed_or_unrecognized"
    assert not processor._claim_capture_entries(day, partial, snapshot=snapshot)
    complete = {"entries": [task.copy(), task.copy()]}
    processor._apply_entry_status_guardrails(
        day=day, capture_data=complete, snapshot=snapshot
    )
    processor._exclude_changed_capture_entries(day, complete, snapshot)
    assert [entry["classification"] for entry in complete["entries"]] == [
        "skip",
        "task",
    ]
    assert len(processor._claim_capture_entries(day, complete, snapshot=snapshot)) == 1


def test_invalid_categories_do_not_mark_entries(tmp_path, monkeypatch):
    processor = CliProcessor(tmp_path / "vault")
    _write_vault_manifest(processor.vault_path)
    day = date(2026, 12, 12)
    daily = processor._ensure_daily_file(day)
    snapshot = (
        "## 10:00 [text]\nА\n\n## 11:00 [text]\nБ\n\n"
        "## 12:00 [text]\nПозвонить\n"
    )
    daily.write_text(snapshot)
    capture = {"entries": [
        {"time": "10:00", "type": "text", "classification": "bad"},
        {"time": "11:00", "type": "text", "classification": ""},
        {"time": "12:00", "type": "text", "classification": "task",
         "task_content": "Позвонить"},
    ]}
    monkeypatch.setattr(processor, "_build_execute_prompt", lambda day: "execute")
    monkeypatch.setattr(
        processor, "_run_json_phase",
        lambda *a, **k: {"tasks_created": [], "thoughts_saved": [], "crm_updated": []},
    )
    monkeypatch.setattr(processor, "_reconcile_capture_todoist_tasks", lambda *a: None)
    monkeypatch.setattr(processor, "_write_session_json", lambda *a: None)
    monkeypatch.setattr(processor, "_normalize_saved_thoughts", lambda *a, **k: None)
    result = processor._daily_workflow._execute(day, capture, snapshot)
    assert result["entry_counts"] == {
        "reviewed": 3, "processed": 1, "skipped": 0, "deferred": 2,
    }
    blocks = daily.read_text().split("## ")
    assert "already_processed" not in blocks[1]
    assert "already_processed" not in blocks[2]
    assert "already_processed" in blocks[3]


def test_oversized_daily_stops_before_classification(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    _write_vault_manifest(vault, overrides={"context_budget_bytes": 1000})
    processor = CliProcessor(vault)
    day = date(2026, 12, 12)
    daily = processor._ensure_daily_file(day)
    daily.write_text("## 10:00 [text]\n" + "Ж" * 2000)
    original = daily.read_bytes()
    calls = []
    monkeypatch.setattr(processor, "_run_json_phase", lambda *a, **k: calls.append(1))
    result = processor.process_daily(day)
    assert "не помещается" in result["error"]
    assert calls == []
    assert daily.read_bytes() == original


@pytest.mark.parametrize("response", [{}, {"error": "failed"},
                                      {"error": "failed", "tasks_created": [],
                                       "thoughts_saved": [], "crm_updated": []}])
def test_execute_empty_result_does_not_mark_idea(tmp_path, monkeypatch, response):
    processor = CliProcessor(tmp_path / "vault")
    _write_vault_manifest(processor.vault_path)
    day = date(2026, 12, 12)
    daily = processor._ensure_daily_file(day)
    snapshot = "## 10:00 [text]\nИдея\n"
    daily.write_text(snapshot)
    capture = {"entries": [{"time": "10:00", "type": "text", "classification": "idea"}]}
    monkeypatch.setattr(processor, "_build_execute_prompt", lambda day: "execute")
    monkeypatch.setattr(processor, "_run_json_phase", lambda *a, **k: response)
    with pytest.raises(ValueError):
        processor._daily_workflow._execute(day, capture, snapshot)
    assert "already_processed" not in daily.read_text()


def test_daily_phases_only_receive_pending_owner_entries(tmp_path):
    processor = CliProcessor(tmp_path / "vault")
    _write_vault_manifest(processor.vault_path)
    day = date(2026, 12, 12)
    daily = processor._ensure_daily_file(day)
    daily.with_name("2026-12-11.md").write_text("## 09:00 [text]\nYesterday-only\n")
    old = (
        "## 10:00 [plaud]\n<!-- d-brain:entry-status: already_processed -->\n"
        "Old-recording\n"
        "## 11:00 [text]\nНедельный дайджест: [[summaries/old-week]]\n"
        "## 12:00 [d-brain]\nOld-report\n"
    )
    daily.write_text(old)
    assert not processor._daily_has_processable_entries(daily)
    new = "## 10:00 [plaud]\nNew-recording\n"
    daily.write_text(old + new)
    assert processor._pending_daily_snapshot(daily) == new
    for consumer in ("capture", "execute", "preview", "reflect"):
        context = processor._build_injected_context(consumer=consumer, target_day=day)
        assert "New-recording" in context
        for stale in ("Yesterday-only", "Old-recording", "old-week", "Old-report"):
            assert stale not in context
    context = processor._build_injected_context(consumer="question", target_day=day)
    assert "Yesterday-only" in context and "Old-recording" in context
