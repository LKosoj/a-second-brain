from datetime import date
from types import SimpleNamespace

from d_brain.run_daily_process import _build_digest_takeaways, build_scheduled_digest
from d_brain.services.reflection_digest import ReflectionDigestService


def test_daily_task_events_only_on_change_or_deadline_transition():
    day = date(2026, 12, 19)
    payload = {
        "task_events": [
            {"kind": "created", "content": "Первая", "date": "2026-12-19"},
            {"kind": "updated", "content": "Вторая", "date": "2026-12-19"},
            {"kind": "completed", "content": "Третья", "date": "2026-12-19"},
            {"kind": "due", "content": "Доклад", "date": "2026-12-19"},
            {"kind": "due", "content": "Встреча", "date": "2026-12-18"},
            {"kind": "due", "content": "Старая", "date": "2026-11-18"},
            {"kind": "updated", "content": "Прошлая", "date": "2026-12-18"},
        ],
    }
    digest = build_scheduled_digest(day, {}, payload)
    assert "Создана — Первая" in digest
    assert "Изменена — Вторая" in digest
    assert "Выполнена — Третья" in digest
    assert "Срок сегодня — Доклад" in digest
    assert "Срок истёк вчера — Встреча" in digest
    assert "Старая" not in digest and "Прошлая" not in digest
    assert "ничего нового" not in digest
    assert "ничего нового" in build_scheduled_digest(date(2026, 12, 21), {}, payload)


def test_takeaways_use_current_daily_without_backlog(tmp_path, monkeypatch):
    def run(self, prompt, timeout):
        assert "Старая" not in prompt
        assert "Новая" in prompt
        assert "process_goals" not in prompt
        return '{"takeaways": ["Новая мысль"]}'

    service = ReflectionDigestService(tmp_path)
    monkeypatch.setattr(type(service.runner), "run", run)
    takeaways = _build_digest_takeaways(
        SimpleNamespace(vault_path=tmp_path, ai_cli="claude", content_language="ru"),
        date(2026, 12, 19),
        {
            "previous_daily": {"report": "Старая задача"},
            "report": "Старая задача\n\nНовая мысль",
            "daily": {
                "execute_data": {
                    "thoughts_saved": [{"title": "Новая мысль"}],
                    "observations": ["Старая просрочка"],
                    "process_goals": {"overdue": 2},
                },
            },
        },
    )
    assert takeaways == ["Новая мысль"]
