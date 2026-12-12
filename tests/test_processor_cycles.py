from datetime import date
from pathlib import Path
from typing import Any

import pytest
from conftest import _markdown_section, _write_vault_manifest

from d_brain.run_daily_process import _build_scheduled_digest
from d_brain.services.processor import (
    JOB_HEALTH_DISABLE_THRESHOLD,
    SCHEDULED_MODE,
    CliProcessor,
    load_job_health,
    save_job_health,
)
from d_brain.services.vault_lock import vault_write_lock


@pytest.fixture(autouse=True)
def _cycle_manifest(tmp_path: Path) -> None:
    _write_vault_manifest(tmp_path / "vault")


def _write_handoff_observations(handoff_path: Path, bullets: list[str]) -> None:
    """Replace the trailing Observations section, as a concurrent writer would."""
    head = handoff_path.read_text(encoding="utf-8").split("## Observations")[0]
    handoff_path.write_text(
        head + "## Observations\n" + "\n".join(bullets) + "\n", encoding="utf-8"
    )


def _setup_weekly_digest_context(
    vault_path: Path,
    *,
    target_day: date | None = None,
) -> None:
    day = target_day or date.today()
    iso_year, iso_week, _ = day.isocalendar()
    goals_path = vault_path / "goals"
    goals_path.mkdir(parents=True, exist_ok=True)
    (vault_path / "MEMORY.md").write_text("memory\n", encoding="utf-8")
    (goals_path / "2-monthly.md").write_text("monthly\n", encoding="utf-8")
    (goals_path / "1-yearly.md").write_text("yearly\n", encoding="utf-8")
    (goals_path / "3-weekly.md").write_text(
        (f"---\nweek: {iso_year}-W{iso_week:02d}\n---\n\n# Weekly Focus\n"),
        encoding="utf-8",
    )


def test_generate_weekly_refreshes_qmd_after_summary_write(tmp_path: Path) -> None:
    vault_path = tmp_path / "vault"
    (vault_path / "summaries").mkdir(parents=True)
    (vault_path / "MOC").mkdir()
    (vault_path / "MOC" / "MOC-weekly.md").write_text(
        (
            "---\n"
            "type: note\n"
            "description: Weekly summary index\n"
            "last_accessed: 2026-04-04\n"
            "relevance: 1.0\n"
            "tier: active\n"
            "---\n\n"
            "# Weekly Summary\n\n## Previous Weeks\n"
        ),
        encoding="utf-8",
    )
    _setup_weekly_digest_context(vault_path)

    processor = CliProcessor(vault_path)
    maintenance = {"qmd": False}
    processor._run_prompt = lambda prompt: "📅 **Недельный дайджест**"  # type: ignore[method-assign]
    processor._refresh_qmd_index = lambda: maintenance.__setitem__("qmd", True)  # type: ignore[method-assign]

    result = processor.generate_weekly_digest()

    assert result["report"] == "📅 **Недельный дайджест**"
    assert maintenance == {"qmd": True}
    assert any((vault_path / "summaries").glob("*-summary.md"))
    moc = (vault_path / "MOC" / "MOC-weekly.md").read_text(encoding="utf-8")
    assert 'type: "index"' in moc


def test_periodic_summary_uses_derived_profile(tmp_path: Path) -> None:
    vault_path = tmp_path / "vault"
    summary_path = CliProcessor(vault_path)._save_monthly_summary(
        "# Monthly\n\nBody.", date(2026, 4, 30)
    )

    content = summary_path.read_text(encoding="utf-8")
    assert "type: monthly-summary" in content
    assert "description: monthly summary for 2026-04" in content
    assert "last_accessed: 2026-04-30" in content
    assert "relevance: 1.0" in content
    assert "tier: active" in content


def test_weekly_summary_description_is_localized(tmp_path: Path) -> None:
    vault_path = tmp_path / "vault"
    summary_path = CliProcessor(
        vault_path, content_language="ru"
    )._save_weekly_summary("# Неделя\n", date(2026, 4, 3))

    content = summary_path.read_text(encoding="utf-8")
    assert "description: Недельный дайджест за 2026-W14" in content


def test_generate_weekly_prompt_reads_core_context_and_forbids_goal_rewrites(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    vault_path.mkdir(parents=True)
    _setup_weekly_digest_context(vault_path)

    processor = CliProcessor(vault_path, content_language="en")
    captured: dict[str, str] = {}
    processor._save_weekly_summary = lambda report_markdown, week_date: (  # type: ignore[method-assign]
        vault_path / "summaries" / f"{week_date.isoformat()}-summary.md"
    )
    processor._update_weekly_moc = lambda summary_path: None  # type: ignore[method-assign]
    processor._refresh_qmd_index = lambda: None  # type: ignore[method-assign]

    def fake_run(prompt: str) -> str:
        captured["prompt"] = prompt
        return "📅 **Недельный дайджест**"

    processor._run_prompt = fake_run  # type: ignore[method-assign]

    result = processor.generate_weekly_digest()

    prompt = captured["prompt"]
    assert result["report"] == "📅 **Недельный дайджест**"
    assert "in English" in prompt
    assert "MEMORY.md" in prompt
    assert "goals/3-weekly.md" in prompt
    assert "goals/2-monthly.md" in prompt
    assert "goals/1-yearly.md" in prompt
    assert ".session/handoff.md" in prompt
    assert "find-tasks-by-date" in prompt
    assert '"overdueOption": "overdue-only"' in prompt
    assert "Process goals are already included; do not add them again." in prompt
    assert '"overdueOption": "exclude-overdue"' in prompt
    assert "Do not rewrite goal files automatically." in prompt
    assert "Return ONLY markdown, not HTML." in prompt
    assert "Start with one short markdown heading for the digest." in prompt


def test_generate_weekly_normalizes_meta_preamble_and_markdown_output(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    (vault_path / "summaries").mkdir(parents=True)
    _setup_weekly_digest_context(vault_path)
    processor = CliProcessor(vault_path)
    processor._save_weekly_summary = lambda report_markdown, week_date: (  # type: ignore[method-assign]
        vault_path / "summaries" / f"{week_date.isoformat()}-summary.md"
    )
    processor._update_weekly_moc = lambda summary_path: None  # type: ignore[method-assign]
    processor._refresh_qmd_index = lambda: None  # type: ignore[method-assign]
    processor._run_prompt = lambda prompt: (  # type: ignore[method-assign]
        "Вот готовый Telegram HTML-дайджест:\n\n"
        "📅 **Недельный дайджест**\n\n"
        "*Короткий итог*"
    )

    result = processor.generate_weekly_digest(refresh_qmd=False)

    assert result["report"].startswith("📅 **Недельный дайджест**")
    assert "Вот готовый" not in result["report"]
    assert "*Короткий итог*" in result["report"]


def test_generate_weekly_prompt_is_localized_for_russian(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    _setup_weekly_digest_context(vault_path)
    processor = CliProcessor(vault_path)
    captured: dict[str, str] = {}
    processor._save_weekly_summary = lambda report_markdown, week_date: (  # type: ignore[method-assign]
        vault_path / "summaries" / f"{week_date.isoformat()}-summary.md"
    )
    processor._update_weekly_moc = lambda summary_path: None  # type: ignore[method-assign]
    processor._refresh_qmd_index = lambda: None  # type: ignore[method-assign]

    def fake_run(prompt: str) -> str:
        captured["prompt"] = prompt
        return "📅 **Недельный дайджест**"

    processor._run_prompt = fake_run  # type: ignore[method-assign]

    processor.generate_weekly_digest(refresh_qmd=False)

    prompt = captured["prompt"]
    assert "ПРАВИЛА НЕДЕЛЬНОГО РАЗБОРА:" in prompt
    assert "ПРАВИЛА РАБОТЫ С TODOIST:" in prompt
    assert '"overdueOption": "overdue-only"' in prompt
    assert "не прибавляй их отдельно" in prompt
    assert '"overdueOption": "exclude-overdue"' in prompt
    assert "ПОРЯДОК РАБОТЫ:" in prompt
    assert "WEEKLY REVIEW RULES" not in prompt


def test_generate_weekly_blocks_when_weekly_goals_need_rollover(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    goals_path = vault_path / "goals"
    goals_path.mkdir(parents=True)
    (vault_path / "MEMORY.md").write_text("memory\n", encoding="utf-8")
    (goals_path / "2-monthly.md").write_text("monthly\n", encoding="utf-8")
    (goals_path / "1-yearly.md").write_text("yearly\n", encoding="utf-8")
    (goals_path / "3-weekly.md").write_text(
        "---\nweek: 2026-W15\n---\n\n# Weekly Focus\n",
        encoding="utf-8",
    )

    processor = CliProcessor(vault_path)

    result = processor.generate_weekly_digest(day=date(2026, 4, 17), refresh_qmd=False)

    assert result["processed_entries"] == 0
    assert result["rollover_required"] is True
    assert "нужен rollover goals/3-weekly.md с 2026-W15 на 2026-W16" in result["error"]


def test_rollover_weekly_goals_switches_to_next_iso_week(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    goals_path = vault_path / "goals"
    goals_path.mkdir(parents=True)
    (vault_path / "MEMORY.md").write_text("memory\n", encoding="utf-8")
    (goals_path / "3-weekly.md").write_text(
        (
            "---\n"
            "type: weekly\n"
            "updated: 2026-05-08\n"
            "last_accessed: 2026-05-08\n"
            "week: 2026-W19\n"
            "---\n\n"
            "# Weekly Focus\n\n"
            "## ONE Big Thing\n\n"
            "> **If I accomplish nothing else, I will:**\n"
            "> Старый фокус недели.\n\n"
            "<!-- This is read by the bot during daily processing -->\n\n"
            "---\n\n"
            "## Week at a Glance\n\n"
            "**Week:** 19 of 53\n\n"
            "---\n\n"
            "## End of Week Review\n\n"
            "### Next Week Focus\n\n"
            "> Новый фокус следующей недели.\n\n"
            "---\n\n"
            "## Links\n\n"
            "- Previous: 2026-W18\n\n"
            "---\n\n"
            "*Week Started: 2026-05-04*\n"
        ),
        encoding="utf-8",
    )

    processor = CliProcessor(vault_path)

    result = processor.rollover_weekly_goals(
        day=date(2026, 5, 10),
        refresh_qmd=False,
    )

    content = (goals_path / "3-weekly.md").read_text(encoding="utf-8")
    assert result["processed_entries"] == 1
    assert result["from_week"] == "2026-W19"
    assert result["to_week"] == "2026-W20"
    assert "updated: 2026-05-10" in content
    assert "last_accessed: 2026-05-10" in content
    assert "week: 2026-W20" in content
    assert "> Новый фокус следующей недели." in content
    assert "> Старый фокус недели." not in content
    assert "**Week:** 20 of 53" in content
    assert "- Previous: 2026-W19" in content
    assert "*Week Started: 2026-05-11*" in content
    assert processor._weekly_rollover_guard(date(2026, 5, 11)) is None


def test_rollover_weekly_goals_updates_russian_template(tmp_path: Path) -> None:
    vault_path = tmp_path / "vault"
    goals_path = vault_path / "goals"
    goals_path.mkdir(parents=True)
    (vault_path / "MEMORY.md").write_text("memory\n", encoding="utf-8")
    (goals_path / "3-weekly.md").write_text(
        (
            "---\n"
            "type: weekly\n"
            "updated: 2026-07-17\n"
            "last_accessed: 2026-07-18\n"
            "week: 2026-W29\n"
            "---\n\n"
            "# Фокус недели\n\n"
            "## Главное\n\n"
            "> **Если я выполню только одно, то:**\n"
            "> Старый фокус недели.\n\n"
            "<!-- This is read by the bot during daily processing -->\n\n"
            "---\n\n"
            "## Неделя в целом\n\n"
            "**Неделя:** 29 из 53\n\n"
            "---\n\n"
            "## План по дням\n\n"
            "### Пятница\n\n"
            "- [ ] Подвести статус W29: что подтверждено.\n\n"
            "---\n\n"
            "## Итоги недели\n\n"
            "### Фокус следующей недели\n\n"
            "> Новый фокус следующей недели.\n\n"
            "---\n\n"
            "## Ссылки\n\n"
            "- Предыдущая неделя: 2026-W28\n\n"
            "---\n\n"
            "*Неделя началась: 2026-07-13*\n"
        ),
        encoding="utf-8",
    )

    processor = CliProcessor(vault_path)

    result = processor.rollover_weekly_goals(
        day=date(2026, 7, 19),
        refresh_qmd=False,
    )

    content = (goals_path / "3-weekly.md").read_text(encoding="utf-8")
    assert result["from_week"] == "2026-W29"
    assert result["to_week"] == "2026-W30"
    assert "updated: 2026-07-19" in content
    assert "last_accessed: 2026-07-19" in content
    assert "week: 2026-W30" in content
    assert "> Новый фокус следующей недели." in content
    assert "> Старый фокус недели." not in content
    assert "**Неделя:** 30 из 53" in content
    assert "- [ ] Подвести статус W30: что подтверждено." in content
    assert "- Предыдущая неделя: 2026-W29" in content
    assert "*Неделя началась: 2026-07-20*" in content


def test_generate_weekly_system_reflection_skip_uses_content_language(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    (vault_path / ".session").mkdir(parents=True)
    (vault_path / ".session" / "handoff.md").write_text(
        (
            "---\n"
            "type: note\n"
            "last_accessed: 2026-04-05\n"
            "relevance: 1.0\n"
            "tier: active\n"
            "---\n\n"
            "# Передача сессии\n\n"
            "## Last Session\n(none)\n\n"
            "## Key Decisions\n- (none)\n\n"
            "## In Progress\n- (none)\n\n"
            "## Next Steps\n- (none)\n\n"
            "## Observations\n- (none)\n"
        ),
        encoding="utf-8",
    )

    processor = CliProcessor(vault_path, content_language="en")

    result = processor.generate_weekly_system_reflection(refresh_qmd=False)

    assert "System Reflection" in result["report"]
    assert "No new system signals." in result["report"]


def test_generate_weekly_system_reflection_skips_without_observations(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    (vault_path / ".session").mkdir(parents=True)
    (vault_path / ".session" / "handoff.md").write_text(
        (
            "---\n"
            "type: note\n"
            "last_accessed: 2026-04-05\n"
            "relevance: 1.0\n"
            "tier: active\n"
            "---\n\n"
            "# Передача сессии\n\n"
            "## Last Session\n(none)\n\n"
            "## Key Decisions\n- (none)\n\n"
            "## In Progress\n- (none)\n\n"
            "## Next Steps\n- (none)\n\n"
            "## Observations\n- (none)\n"
        ),
        encoding="utf-8",
    )

    processor = CliProcessor(vault_path)

    result = processor.generate_weekly_system_reflection(refresh_qmd=False)

    assert result["skipped"] is True
    assert result["created_reflection"] is False
    assert result["processed_entries"] == 0
    assert result["carry_forward_observations"] == []
    assert result["report"].startswith("🛠 **Системная рефлексия**")


def test_weekly_system_reflection_can_check_later_fixes(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    session = vault / ".session"
    session.mkdir(parents=True)
    (session / "handoff.md").write_text(
        "# Handoff\n\n## Observations\n- [friction] QMD touch failed\n",
        encoding="utf-8",
    )
    daily = vault / "daily"
    daily.mkdir()
    for day in ("2026-10-11", "2026-10-12", "2026-10-15", "2026-10-19"):
        (daily / f"{day}.md").write_text(
            "QMD touch fixed and verified\n", encoding="utf-8"
        )
    processor = CliProcessor(vault)
    prompts: list[str] = []

    def run_phase(prompt: str, *, phase_name: str) -> dict[str, Any]:
        prompts.append(prompt)
        return {"create_reflection": False}

    processor._run_json_phase = run_phase  # type: ignore[method-assign]
    processor.generate_weekly_system_reflection(
        day=date(2026, 10, 18), refresh_qmd=False
    )

    prompt = prompts[0]
    assert "daily/2026-10-12.md" in prompt
    assert "daily/2026-10-15.md" in prompt
    assert "daily/2026-10-11.md" not in prompt
    assert "daily/2026-10-19.md" not in prompt
    assert "read the listed daily sources for later fixes" in prompt
    assert "A later verified fix supersedes an earlier failure" in prompt
    assert "Work only from the supplied observations" not in prompt


def test_generate_weekly_system_reflection_writes_note_and_updates_handoff(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    session_path = vault_path / ".session"
    graph_path = vault_path / ".graph"
    daily_path = vault_path / "daily"
    rules_path = vault_path / ".claude" / "rules"
    session_path.mkdir(parents=True)
    graph_path.mkdir(parents=True)
    daily_path.mkdir(parents=True)
    rules_path.mkdir(parents=True)
    (daily_path / f"{date.today().isoformat()}.md").write_text(
        f"# {date.today().isoformat()}\n",
        encoding="utf-8",
    )
    (rules_path / "weekly-reflection.md").write_text(
        "weekly reflection rule",
        encoding="utf-8",
    )
    (graph_path / "health-history.json").write_text(
        '[{"date":"2026-04-05","score":0.9}]',
        encoding="utf-8",
    )
    (session_path / "handoff.md").write_text(
        (
            "---\n"
            "type: note\n"
            "last_accessed: 2026-04-05\n"
            "relevance: 1.0\n"
            "tier: active\n"
            "---\n\n"
            "# Передача сессии\n\n"
            "## Last Session\nDone.\n\n"
            "## Key Decisions\n- keep\n\n"
            "## In Progress\n- weekly\n\n"
            "## Next Steps\n- reflect\n\n"
            "## Observations\n"
            "- [pattern] existing pattern\n"
            "- [idea] keep this\n"
        ),
        encoding="utf-8",
    )

    processor = CliProcessor(vault_path)
    refresh_calls = {"count": 0}
    processor._refresh_qmd_index = lambda: refresh_calls.__setitem__(  # type: ignore[method-assign]
        "count",
        refresh_calls["count"] + 1,
    )
    processor._run_json_phase = lambda prompt, phase_name: {  # type: ignore[method-assign]
        "create_reflection": True,
        "title": "System Reflection",
        "report_highlights": ["Найден повторяющийся сигнал."],
        "watch_next_week": ["Проверить broken link"],
        "reflection_markdown": "## Friction Patterns\n- repeated issue\n",
        "carry_forward_observations": ["- [idea] keep this"],
    }

    result = processor.generate_weekly_system_reflection(refresh_qmd=True)

    assert result["created_reflection"] is True
    assert result["processed_observations"] == 1
    assert result["carry_forward_observations"] == ["- [idea] keep this"]
    assert refresh_calls["count"] == 1
    assert "### Ключевые выводы" in result["report"]
    assert "Проверить broken link" in result["report"]

    note_paths = list(
        (vault_path / "thoughts" / "reflections").glob("*-system-reflection.md")
    )
    assert len(note_paths) == 1
    note_content = note_paths[0].read_text(encoding="utf-8")
    assert "# System Reflection" in note_content
    assert "## Friction Patterns" in note_content
    assert "type: reflection" in note_content
    assert "tags: [system, weekly-reflection]" in note_content
    assert "created:" in note_content
    assert "updated:" in note_content

    handoff_content = (session_path / "handoff.md").read_text(encoding="utf-8")
    observations_block = _markdown_section(handoff_content, "Observations")
    assert observations_block == "- [idea] keep this"

    daily_content = (daily_path / f"{date.today().isoformat()}.md").read_text(
        encoding="utf-8"
    )
    assert "Системная рефлексия:" in daily_content
    assert "Обработано наблюдений: 1" in daily_content


def test_weekly_reflection_preserves_observation_added_during_llm(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    session_path = vault_path / ".session"
    daily_path = vault_path / "daily"
    session_path.mkdir(parents=True)
    daily_path.mkdir(parents=True)
    today = date.today().isoformat()
    (daily_path / f"{today}.md").write_text(
        f"# {today}\n",
        encoding="utf-8",
    )
    snapshot = [
        "- [pattern] process this",
        "- [idea] carry this",
    ]
    concurrent = "- [friction] added during LLM"
    (session_path / "handoff.md").write_text(
        (
            "---\n"
            "type: note\n"
            f"last_accessed: {today}\n"
            "relevance: 1.0\n"
            "tier: active\n"
            "---\n\n"
            "# Передача сессии\n\n"
            "## Last Session\nDone.\n\n"
            "## Key Decisions\n- keep\n\n"
            "## In Progress\n- weekly\n\n"
            "## Next Steps\n- reflect\n\n"
            "## Observations\n"
            f"{snapshot[0]}\n"
            f"{snapshot[1]}\n"
        ),
        encoding="utf-8",
    )
    processor = CliProcessor(vault_path)

    def fake_llm(prompt: str, phase_name: str) -> dict[str, Any]:
        del prompt, phase_name
        _write_handoff_observations(
            session_path / "handoff.md", [*snapshot, concurrent]
        )
        return {
            "create_reflection": False,
            "title": "",
            "report_markdown": "",
            "reflection_markdown": "",
            "carry_forward_observations": [snapshot[1]],
        }

    processor._run_json_phase = fake_llm  # type: ignore[method-assign]

    result = processor.generate_weekly_system_reflection(refresh_qmd=False)

    assert result["processed_observations"] == 0
    assert result["carry_forward_observations"] == [*snapshot, concurrent]
    observations = _markdown_section(
        (session_path / "handoff.md").read_text(encoding="utf-8"),
        "Observations",
    )
    assert snapshot[0] in observations
    assert snapshot[1] in observations
    assert concurrent in observations


def test_weekly_reflection_preserves_same_text_concurrent_observation(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    session_path = vault_path / ".session"
    daily_path = vault_path / "daily"
    session_path.mkdir(parents=True)
    daily_path.mkdir(parents=True)
    today = date.today().isoformat()
    (daily_path / f"{today}.md").write_text(f"# {today}\n", encoding="utf-8")
    snapshot = [
        "- [pattern] same text",
        "- [idea] carry this",
    ]
    (session_path / "handoff.md").write_text(
        (
            "---\n"
            "type: note\n"
            f"last_accessed: {today}\n"
            "relevance: 1.0\n"
            "tier: active\n"
            "---\n\n"
            "# Передача сессии\n\n"
            "## Last Session\nDone.\n\n"
            "## Key Decisions\n- keep\n\n"
            "## In Progress\n- weekly\n\n"
            "## Next Steps\n- reflect\n\n"
            "## Observations\n"
            f"{snapshot[0]}\n"
            f"{snapshot[1]}\n"
        ),
        encoding="utf-8",
    )
    processor = CliProcessor(vault_path)

    def fake_llm(prompt: str, phase_name: str) -> dict[str, Any]:
        del prompt, phase_name
        handoff_path = session_path / "handoff.md"
        with vault_write_lock(vault_path) as lock:
            current = handoff_path.read_text(encoding="utf-8")
            concurrent = current.replace(
                f"{snapshot[0]}\n{snapshot[1]}",
                f"{snapshot[0]}\n{snapshot[0]}\n{snapshot[1]}",
                1,
            )
            assert concurrent != current
            processor._write_vault_markdown(
                handoff_path,
                concurrent,
                lock=lock,
            )
        return {
            "create_reflection": False,
            "title": "",
            "report_markdown": "",
            "reflection_markdown": "",
            "carry_forward_observations": [snapshot[1]],
        }

    processor._run_json_phase = fake_llm  # type: ignore[method-assign]

    result = processor.generate_weekly_system_reflection(refresh_qmd=False)

    assert result["processed_observations"] == 0
    assert result["carry_forward_observations"] == snapshot
    observations = _markdown_section(
        (session_path / "handoff.md").read_text(encoding="utf-8"),
        "Observations",
    )
    assert observations.splitlines().count(snapshot[0]) == 2
    assert snapshot[1] in observations


def test_weekly_reflection_removes_processed_snapshot_without_concurrency(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    session_path = vault_path / ".session"
    daily_path = vault_path / "daily"
    session_path.mkdir(parents=True)
    daily_path.mkdir(parents=True)
    today = date.today().isoformat()
    (daily_path / f"{today}.md").write_text(f"# {today}\n", encoding="utf-8")
    snapshot = [
        "- [pattern] process this",
        "- [idea] carry this",
    ]
    (session_path / "handoff.md").write_text(
        (
            "---\n"
            "type: note\n"
            f"last_accessed: {today}\n"
            "relevance: 1.0\n"
            "tier: active\n"
            "---\n\n"
            "# Передача сессии\n\n"
            "## Last Session\nDone.\n\n"
            "## Key Decisions\n- keep\n\n"
            "## In Progress\n- weekly\n\n"
            "## Next Steps\n- reflect\n\n"
            "## Observations\n"
            f"{snapshot[0]}\n"
            f"{snapshot[1]}\n"
        ),
        encoding="utf-8",
    )
    processor = CliProcessor(vault_path)
    processor._run_json_phase = lambda prompt, phase_name: {  # type: ignore[method-assign]
        "create_reflection": False,
        "title": "",
        "report_markdown": "",
        "reflection_markdown": "",
        "carry_forward_observations": [snapshot[1]],
    }

    result = processor.generate_weekly_system_reflection(refresh_qmd=False)

    assert result["processed_observations"] == 1
    assert result["carry_forward_observations"] == [snapshot[1]]
    observations = _markdown_section(
        (session_path / "handoff.md").read_text(encoding="utf-8"),
        "Observations",
    )
    assert snapshot[0] not in observations
    assert snapshot[1] in observations


def test_weekly_reflection_records_itself_in_handoff_last_session(
    tmp_path: Path,
) -> None:
    """The reflection rewrites handoff's ``Observations`` and leaves the
    rest of the file describing whatever ran before it, so the one document
    the next session reads for continuity never mentioned that a weekly
    reflection had happened at all. The record is appended, not written
    over: the daily reflect phase fills that same section earlier in the
    same scheduled run."""
    vault_path = tmp_path / "vault"
    session_path = vault_path / ".session"
    daily_path = vault_path / "daily"
    session_path.mkdir(parents=True)
    daily_path.mkdir(parents=True)
    today = date.today().isoformat()
    (daily_path / f"{today}.md").write_text(f"# {today}\n", encoding="utf-8")
    (session_path / "handoff.md").write_text(
        (
            "---\n"
            "type: note\n"
            f"last_accessed: {today}\n"
            "relevance: 1.0\n"
            "tier: active\n"
            "---\n\n"
            "# Передача сессии\n\n"
            "## Last Session\nDaily processing done.\n\n"
            "## Key Decisions\n- keep\n\n"
            "## In Progress\n- weekly\n\n"
            "## Next Steps\n- reflect\n\n"
            "## Observations\n- [pattern] process this\n"
        ),
        encoding="utf-8",
    )
    processor = CliProcessor(vault_path)
    processor._run_json_phase = lambda prompt, phase_name: {  # type: ignore[method-assign]
        "create_reflection": True,
        "title": "Трение в очереди",
        "report_markdown": "",
        "reflection_markdown": "## Friction\nSomething recurring.",
        "carry_forward_observations": [],
    }

    processor.generate_weekly_system_reflection(refresh_qmd=False)

    last_session = _markdown_section(
        (session_path / "handoff.md").read_text(encoding="utf-8"),
        "Last Session",
    )
    year, week, _ = date.today().isocalendar()
    assert "Daily processing done." in last_session
    note_rel_path = f"thoughts/reflections/{year}-W{week:02d}-system-reflection.md"
    assert note_rel_path in last_session
    assert "Обработано наблюдений: 1" in last_session


def test_weekly_reflection_handoff_record_is_not_repeated_on_a_second_run(
    tmp_path: Path,
) -> None:
    """Two reflections on one day (a manual re-run after the scheduled one)
    must not leave the same sentence in "Last Session" twice."""
    vault_path = tmp_path / "vault"
    session_path = vault_path / ".session"
    daily_path = vault_path / "daily"
    session_path.mkdir(parents=True)
    daily_path.mkdir(parents=True)
    today = date.today().isoformat()
    (daily_path / f"{today}.md").write_text(f"# {today}\n", encoding="utf-8")
    (session_path / "handoff.md").write_text(
        (
            "---\n"
            "type: note\n"
            f"last_accessed: {today}\n"
            "relevance: 1.0\n"
            "tier: active\n"
            "---\n\n"
            "# Передача сессии\n\n"
            "## Last Session\n(none)\n\n"
            "## Key Decisions\n- keep\n\n"
            "## In Progress\n- weekly\n\n"
            "## Next Steps\n- reflect\n\n"
            "## Observations\n- [pattern] process this\n"
        ),
        encoding="utf-8",
    )
    processor = CliProcessor(vault_path)
    processor._run_json_phase = lambda prompt, phase_name: {  # type: ignore[method-assign]
        "create_reflection": False,
        "title": "",
        "report_markdown": "",
        "reflection_markdown": "",
        "carry_forward_observations": ["- [pattern] process this"],
    }

    processor.generate_weekly_system_reflection(refresh_qmd=False)
    processor.generate_weekly_system_reflection(refresh_qmd=False)

    last_session = _markdown_section(
        (session_path / "handoff.md").read_text(encoding="utf-8"),
        "Last Session",
    )
    assert last_session.count("нерешённые наблюдения") == 1
    assert "(none)" not in last_session


def test_generate_weekly_system_reflection_retains_unresolved_observations(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    session_path = vault_path / ".session"
    graph_path = vault_path / ".graph"
    daily_path = vault_path / "daily"
    rules_path = vault_path / ".claude" / "rules"
    session_path.mkdir(parents=True)
    graph_path.mkdir(parents=True)
    daily_path.mkdir(parents=True)
    rules_path.mkdir(parents=True)
    today = date.today().isoformat()
    (daily_path / f"{today}.md").write_text(f"# {today}\n", encoding="utf-8")
    (rules_path / "weekly-reflection.md").write_text(
        "weekly reflection rule",
        encoding="utf-8",
    )
    (graph_path / "health-history.json").write_text("[]", encoding="utf-8")
    (session_path / "handoff.md").write_text(
        (
            "---\n"
            "type: note\n"
            "last_accessed: 2026-04-05\n"
            "relevance: 1.0\n"
            "tier: active\n"
            "---\n\n"
            "# Передача сессии\n\n"
            "## Last Session\nDone.\n\n"
            "## Key Decisions\n- keep\n\n"
            "## In Progress\n- weekly\n\n"
            "## Next Steps\n- reflect\n\n"
            "## Observations\n"
            "- [pattern] keep this\n"
        ),
        encoding="utf-8",
    )

    processor = CliProcessor(vault_path)
    processor._refresh_qmd_index = lambda: None  # type: ignore[method-assign]
    processor._run_json_phase = lambda prompt, phase_name: {  # type: ignore[method-assign]
        "create_reflection": False,
        "title": "",
        "report_markdown": "",
        "reflection_markdown": "",
        "carry_forward_observations": [],
    }

    result = processor.generate_weekly_system_reflection(refresh_qmd=False)

    assert result["created_reflection"] is False
    assert result["carry_forward_observations"] == ["- [pattern] keep this"]
    assert "оставлены на следующий недельный проход" in result["report"]

    daily_content = (daily_path / f"{today}.md").read_text(encoding="utf-8")
    assert "нерешённые наблюдения" in daily_content
    assert "Перенесено наблюдений: 1" in daily_content


def test_graph_health_delta_covers_only_the_reported_week(tmp_path: Path) -> None:
    processor = CliProcessor(tmp_path / "vault")
    history = [
        {
            "date": "2026-07-13T18:10:37+00:00",
            "health_score": 99.7,
            "total_links": 3991,
            "orphans": 9,
            "weakly_connected": 2,
        },
        {
            "date": "2026-08-03T21:04:07+03:00",
            "health_score": 99.8,
            "total_links": 4600,
            "orphans": 1,
            "weakly_connected": 4,
        },
        {
            "date": "2026-08-09T21:09:23+03:00",
            "health_score": 98.5,
            "total_links": 4205,
            "orphans": 3,
            "weakly_connected": 163,
        },
    ]

    window = processor._graph_health_window(
        history,
        start=date(2026, 8, 3),
        end=date(2026, 8, 9),
    )

    assert len(window) == 2
    line = processor._graph_health_delta_line(window)
    assert line.startswith("2026-08-03 → 2026-08-09: ")
    assert "связи -395" in line


def test_build_weekly_system_report_markdown_is_deterministic(
    tmp_path: Path,
) -> None:
    processor = CliProcessor(tmp_path / "vault")

    report = processor._build_weekly_system_report_markdown(
        title="System Reflection 2026-W14",
        highlights=["Resolved md-native weekly contract."],
        watch_items=["Fix 1 broken link next week."],
        graph_history=[
            {
                "health_score": 65.5,
                "total_links": 251,
                "orphans": 11,
                "weakly_connected": 197,
            },
            {
                "health_score": 94.2,
                "total_links": 468,
                "orphans": 0,
                "weakly_connected": 13,
            },
        ],
        carry_forward_count=0,
    )

    assert report.startswith("## 🛠 System Reflection 2026-W14")
    assert "### Ключевые выводы" in report
    assert "65.5 → 94.2 (+28.7)" in report
    assert "Fix 1 broken link next week." in report
    assert "### Наблюдения на перенос" in report


def test_generate_weekly_system_reflection_clears_identical_carry_forward(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    session_path = vault_path / ".session"
    graph_path = vault_path / ".graph"
    daily_path = vault_path / "daily"
    rules_path = vault_path / ".claude" / "rules"
    session_path.mkdir(parents=True)
    graph_path.mkdir(parents=True)
    daily_path.mkdir(parents=True)
    rules_path.mkdir(parents=True)
    today = date.today().isoformat()
    (daily_path / f"{today}.md").write_text(f"# {today}\n", encoding="utf-8")
    (rules_path / "weekly-reflection.md").write_text("rule", encoding="utf-8")
    (graph_path / "health-history.json").write_text("[]", encoding="utf-8")
    observations = [
        "- [pattern] first signal",
        "- [pattern] second signal",
    ]
    (session_path / "handoff.md").write_text(
        (
            "---\n"
            "type: note\n"
            f"last_accessed: {today}\n"
            "relevance: 1.0\n"
            "tier: active\n"
            "---\n\n"
            "# Передача сессии\n\n"
            "## Last Session\nDone.\n\n"
            "## Key Decisions\n- keep\n\n"
            "## In Progress\n- weekly\n\n"
            "## Next Steps\n- reflect\n\n"
            "## Observations\n"
            f"{observations[0]}\n"
            f"{observations[1]}\n"
        ),
        encoding="utf-8",
    )

    processor = CliProcessor(vault_path)
    processor._refresh_qmd_index = lambda: None  # type: ignore[method-assign]
    processor._run_json_phase = lambda prompt, phase_name: {  # type: ignore[method-assign]
        "create_reflection": True,
        "title": "System Reflection",
        "report_html": "🛠 <b>Системная рефлексия</b>\n\nDone.",
        "reflection_markdown": "## Patterns\n- grouped\n",
        "carry_forward_observations": observations,
    }

    result = processor.generate_weekly_system_reflection(refresh_qmd=False)

    assert result["carry_forward_observations"] == []
    assert result["processed_observations"] == 2
    handoff_content = (session_path / "handoff.md").read_text(encoding="utf-8")
    assert _markdown_section(handoff_content, "Observations") == "- (none)"


def test_run_monthly_cycle_uses_markdown_contract_and_saves_summary(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    (vault_path / "summaries").mkdir(parents=True)
    (vault_path / "goals").mkdir(parents=True)
    (vault_path / "goals" / "0-vision-3y.md").write_text("vision", encoding="utf-8")
    (vault_path / "goals" / "1-yearly-2027.md").write_text("yearly", encoding="utf-8")
    (vault_path / "goals" / "2-monthly.md").write_text("monthly", encoding="utf-8")
    (vault_path / "goals" / "3-weekly.md").write_text("weekly", encoding="utf-8")
    (vault_path / "MEMORY.md").write_text("memory", encoding="utf-8")
    processor = CliProcessor(vault_path, content_language="en")
    captured: dict[str, str] = {}
    refresh_calls = {"count": 0}
    processor._refresh_qmd_index = lambda: refresh_calls.__setitem__(  # type: ignore[method-assign]
        "count",
        refresh_calls["count"] + 1,
    )

    def fake_run(prompt: str) -> str:
        captured["prompt"] = prompt
        return (
            "# Monthly Review\n\n"
            "- **Progress**\n"
            "- Saved `summaries/2027-12-monthly-review.md` and updated `MEMORY.md`.\n"
        )

    processor._run_prompt = fake_run  # type: ignore[method-assign]

    result = processor.run_monthly_cycle(day=date(2027, 12, 31), refresh_qmd=True)

    assert "Return ONLY markdown, not HTML." in captured["prompt"]
    assert "Do not create or edit files yourself." in captured["prompt"]
    assert "in English" in captured["prompt"]
    assert "Read weekly summaries for the same month" in captured["prompt"]
    assert result["summary_path"] == "summaries/2027-12-summary.md"
    assert result["searchable_write"] is True
    assert "2027-12-monthly-review.md" not in result["report"]
    assert "MEMORY.md" not in result["report"]
    assert "2027-12-monthly-review.md" not in (
        vault_path / "summaries" / "2027-12-summary.md"
    ).read_text(encoding="utf-8")
    assert refresh_calls["count"] == 1


def test_run_yearly_cycle_marks_vision_rollover_due(tmp_path: Path) -> None:
    vault_path = tmp_path / "vault"
    (vault_path / "summaries").mkdir(parents=True)
    (vault_path / "goals").mkdir(parents=True)
    (vault_path / "goals" / "0-vision-3y.md").write_text(
        "period: 2026-2028\n",
        encoding="utf-8",
    )
    (vault_path / "goals" / "1-yearly-2028.md").write_text("yearly", encoding="utf-8")
    (vault_path / "goals" / "2-monthly.md").write_text("monthly", encoding="utf-8")
    (vault_path / "MEMORY.md").write_text("memory", encoding="utf-8")
    processor = CliProcessor(vault_path)
    captured: dict[str, str] = {}
    processor._refresh_qmd_index = lambda: None  # type: ignore[method-assign]

    def fake_run(prompt: str) -> str:
        captured["prompt"] = prompt
        return (
            "# Годовой обзор\n\n"
            "- Итог\n"
            "- Сохранено в `summaries/2028-yearly-review.md`, обновлены "
            "`MEMORY.md` и `handoff.md`.\n"
        )

    processor._run_prompt = fake_run  # type: ignore[method-assign]

    result = processor.run_yearly_cycle(day=date(2028, 12, 31), refresh_qmd=False)

    assert "drafted (2029-2031)" in captured["prompt"]
    assert "Do not create or edit files yourself." in captured["prompt"]
    assert result["vision_rollover_due"] is True
    assert result["summary_path"] == "summaries/2028-summary.md"
    assert "2028-yearly-review.md" not in result["report"]
    assert "MEMORY.md" not in result["report"]


def test_audit_cycle_result_deduplicates_recent_followup_tasks(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    processor = CliProcessor(vault_path, todoist_api_key="todoist-token")
    created_batches: list[list[str]] = []

    processor._run_json_phase = lambda prompt, phase_name: {  # type: ignore[method-assign]
        "summary": "Found one problem",
        "issues": [
            {
                "title": "Reflection report is contradictory",
                "severity": "high",
                "evidence": "Carry forward says 1 while report says no signals.",
                "action": "Починить weekly system reflection logging",
                "due": "2026-04-06",
                "project_hint": "Inbox",
            }
        ],
    }

    def fake_create(
        tasks: list[dict[str, Any]],
        *,
        source_context: str = "",
    ) -> list[dict[str, str]]:
        del source_context
        assert not tasks or tasks[0]["due_hint"] == "2026-04-06"
        created_batches.append([task["content"] for task in tasks])
        return [{"id": "1", "content": task["content"]} for task in tasks]

    processor._create_todoist_tasks = fake_create  # type: ignore[method-assign]

    first = processor.audit_cycle_result(
        cycle_name="weekly_system_reflection",
        day=date(2026, 4, 5),
        result={"report": "ok"},
    )
    second = processor.audit_cycle_result(
        cycle_name="weekly_system_reflection",
        day=date(2026, 4, 5),
        result={"report": "ok"},
    )

    assert first["task_candidates"] == ["Починить weekly system reflection logging"]
    assert first["tasks_created"] == [
        {"id": "1", "content": "Починить weekly system reflection logging"}
    ]
    assert second["task_candidates"] == []
    assert second["tasks_created"] == []
    assert created_batches == [["Починить weekly system reflection logging"], []]


def test_audit_cycle_result_does_not_create_task_without_confirmed_due(
    tmp_path: Path,
) -> None:
    processor = CliProcessor(tmp_path / "vault", todoist_api_key="todoist-token")
    created_batches: list[list[dict[str, Any]]] = []
    processor._run_json_phase = lambda prompt, phase_name: {  # type: ignore[method-assign]
        "summary": "Found one problem",
        "issues": [
            {
                "title": "Digest needs verification",
                "severity": "high",
                "evidence": "The digest result is incomplete.",
                "action": "Проверить следующий недельный дайджест",
                "due": None,
                "project_hint": "Inbox",
            }
        ],
    }
    processor._create_todoist_tasks = (  # type: ignore[method-assign]
        lambda tasks, **kwargs: created_batches.append(tasks) or []
    )

    result = processor.audit_cycle_result(
        cycle_name="weekly_digest",
        day=date(2026, 4, 5),
        result={"report": "ok"},
    )

    assert result["issues"]
    assert result["task_candidates"] == []
    assert result["tasks_created"] == []
    assert created_batches == [[]]


def test_clear_session_phase_artifacts_removes_stale_audit_raw_outputs(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    session_dir = vault_path / ".session"
    session_dir.mkdir(parents=True)
    stale_paths = [
        session_dir / "capture-raw-output.txt",
        session_dir / "audit-maintenance.compiled-nightly-raw-output.txt",
        session_dir / "audit-maintenance.compiled-nightly-retry-raw-output.txt",
    ]
    keep_path = session_dir / "audit.json"
    for path in stale_paths:
        path.write_text("stale\n", encoding="utf-8")
    keep_path.write_text("{}\n", encoding="utf-8")
    processor = CliProcessor(vault_path)

    processor._clear_session_phase_artifacts()

    assert all(not path.exists() for path in stale_paths)
    assert keep_path.exists()


def test_a_crashing_audit_never_takes_the_whole_night_down(tmp_path: Path) -> None:
    """``audit_cycle_result`` protects only its own model phase -- Todoist
    project routing runs another CLI afterwards and can raise. The nightly
    cycle calls the audit outside every try/except it has, so that raise used
    to escape ``run_scheduled_cycle`` entirely: the owner got no report for
    daily work that had already succeeded, and none of the maintenance
    workflows ran. The audit is a helper; its failure is recorded, not fatal.
    """
    vault_path = tmp_path / "vault"
    processor = CliProcessor(vault_path)
    processor.process_daily = lambda day, mode=SCHEDULED_MODE: {  # type: ignore[method-assign]
        "report": "📊 **Daily**",
        "processed_entries": 2,
        "mode": mode,
    }

    def crashing_audit(*, cycle_name: str, day: date, result: dict[str, Any]) -> Any:
        del day, result
        raise RuntimeError(
            f"Todoist routing output: no JSON object found ({cycle_name})"
        )

    processor.audit_cycle_result = crashing_audit  # type: ignore[method-assign]
    maintenance_ran: list[str] = []

    def fake_maintenance(name: str) -> dict[str, Any]:
        maintenance_ran.append(name)
        return {"report": "", "processed_entries": 0, "searchable_write": False}

    processor._run_control_plane_maintenance_workflow = fake_maintenance  # type: ignore[method-assign]
    processor._refresh_qmd_index = lambda: None  # type: ignore[method-assign]

    result = processor.run_scheduled_cycle(date(2026, 8, 5))

    assert "📊 **Daily**" in result["report"]
    assert maintenance_ran, "maintenance workflows must still run"
    assert result["audit_task_candidates"] == []


def test_run_scheduled_cycle_triggers_due_periodic_reviews_and_audits(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    processor = CliProcessor(vault_path)
    calls: list[str] = []
    refresh_calls = {"count": 0}

    processor.process_daily = lambda day, mode=SCHEDULED_MODE: {  # type: ignore[method-assign]
        "report": "📊 **Daily**",
        "processed_entries": 2,
        "mode": mode,
    }

    def fake_weekly(day=None, refresh_qmd=False):  # noqa: ANN001, ANN202
        del day, refresh_qmd
        calls.append("weekly_digest")
        return {
            "report": "📅 **Weekly**",
            "processed_entries": 1,
            "summary_path": "summaries/2027-W52-summary.md",
            "searchable_write": True,
        }

    def fake_monthly(day=None, refresh_qmd=False):  # noqa: ANN001, ANN202
        del day, refresh_qmd
        calls.append("monthly")
        return {
            "report": "🗓 **Monthly**",
            "processed_entries": 1,
            "summary_path": "summaries/2027-12-summary.md",
            "searchable_write": True,
        }

    def fake_yearly(day=None, refresh_qmd=False):  # noqa: ANN001, ANN202
        del day, refresh_qmd
        calls.append("yearly")
        return {
            "report": "🧭 **Yearly**",
            "processed_entries": 1,
            "summary_path": "summaries/2027-summary.md",
            "searchable_write": True,
            "vision_rollover_due": False,
        }

    processor.generate_weekly_digest = fake_weekly  # type: ignore[method-assign]
    processor.run_monthly_cycle = fake_monthly  # type: ignore[method-assign]
    processor.run_yearly_cycle = fake_yearly  # type: ignore[method-assign]
    processor.audit_cycle_result = lambda cycle_name, day, result: {  # type: ignore[method-assign]
        "cycle_name": cycle_name,
        "label": cycle_name,
        "summary": "",
        "issues": [],
        "task_candidates": [f"todo:{cycle_name}"] if cycle_name != "daily" else [],
        "tasks_created": [],
    }
    processor._run_compiled_nightly_maintenance = lambda: {  # type: ignore[method-assign]
        "report": "",
        "processed_entries": 0,
        "searchable_write": False,
    }
    processor._run_vault_health_cycle = lambda: {  # type: ignore[method-assign]
        "report": "",
        "processed_entries": 0,
        "searchable_write": False,
    }
    processor._refresh_qmd_index = lambda: refresh_calls.__setitem__(  # type: ignore[method-assign]
        "count",
        refresh_calls["count"] + 1,
    )

    result = processor.run_scheduled_cycle(date(2027, 12, 31))

    assert calls == ["weekly_digest", "monthly", "yearly"]
    assert refresh_calls["count"] == 1
    assert [cycle["name"] for cycle in result["periodic_cycles"]] == [
        "weekly_digest",
        "monthly",
        "yearly",
        "maintenance.compiled-nightly",
        "maintenance.vault-health",
        "maintenance.compiled-fact-check",
        "maintenance.compiled-wiki-care",
        "maintenance.compiled-digest",
    ]
    # daily 2 + weekly/monthly/yearly 1 each; a quiet digest is skipped.
    assert result["periodic_cycles"][-1]["result"]["skipped"] is True
    assert result["processed_entries"] == 5
    assert result["audit_task_candidates"] == [
        "todo:weekly_digest",
        "todo:monthly",
        "todo:yearly",
        "todo:maintenance.compiled-nightly",
        "todo:maintenance.vault-health",
        "todo:maintenance.compiled-fact-check",
        "todo:maintenance.compiled-wiki-care",
        "todo:maintenance.compiled-digest",
    ]
    assert "📊 **Daily**" in result["report"]
    assert "🧭 **Yearly**" in result["report"]


def test_run_scheduled_cycle_rolls_weekly_goals_after_sunday_reflection(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    goals_path = vault_path / "goals"
    goals_path.mkdir(parents=True)
    (vault_path / "MEMORY.md").write_text("memory\n", encoding="utf-8")
    (goals_path / "3-weekly.md").write_text(
        (
            "---\n"
            "type: weekly\n"
            "updated: 2026-05-08\n"
            "last_accessed: 2026-05-08\n"
            "week: 2026-W19\n"
            "---\n\n"
            "# Weekly Focus\n\n"
            "## ONE Big Thing\n\n"
            "> **If I accomplish nothing else, I will:**\n"
            "> Старый фокус недели.\n\n"
            "---\n\n"
            "## End of Week Review\n\n"
            "### Next Week Focus\n\n"
            "> Новый фокус следующей недели.\n\n"
            "---\n\n"
            "## Links\n\n"
            "- Previous: 2026-W18\n\n"
            "---\n\n"
            "*Week Started: 2026-05-04*\n"
        ),
        encoding="utf-8",
    )
    processor = CliProcessor(vault_path)
    refresh_calls = {"count": 0}

    processor.process_daily = lambda day, mode=SCHEDULED_MODE: {  # type: ignore[method-assign]
        "report": "📊 **Daily**",
        "processed_entries": 2,
        "mode": mode,
    }
    processor.generate_weekly_system_reflection = lambda day=None, refresh_qmd=False: {  # type: ignore[method-assign]
        "report": "🛠 **Reflection**",
        "processed_entries": 1,
        "searchable_write": True,
    }
    processor.audit_cycle_result = lambda cycle_name, day, result: {  # type: ignore[method-assign]
        "cycle_name": cycle_name,
        "label": cycle_name,
        "summary": "",
        "issues": [],
        "task_candidates": [],
        "tasks_created": [],
    }
    processor._run_control_plane_maintenance_workflow = lambda name: {  # type: ignore[method-assign]
        "report": "",
        "processed_entries": 0,
        "searchable_write": False,
    }
    processor._refresh_qmd_index = lambda: refresh_calls.__setitem__(  # type: ignore[method-assign]
        "count",
        refresh_calls["count"] + 1,
    )

    result = processor.run_scheduled_cycle(date(2026, 5, 10))

    assert [cycle["name"] for cycle in result["periodic_cycles"]][:2] == [
        "weekly_system_reflection",
        "weekly_goals_rollover",
    ]
    assert result["periodic_cycles"][1]["result"]["to_week"] == "2026-W20"
    assert refresh_calls["count"] == 1
    assert "Переключение недельного фокуса" in result["report"]
    assert "week: 2026-W20" in (goals_path / "3-weekly.md").read_text(
        encoding="utf-8",
    )
    assert processor._weekly_rollover_guard(date(2026, 5, 11)) is None


def test_sunday_rollover_runs_when_system_reflection_fails(tmp_path: Path) -> None:
    vault_path = tmp_path / "vault"
    goals_path = vault_path / "goals"
    goals_path.mkdir(parents=True)
    (vault_path / "MEMORY.md").write_text("memory\n", encoding="utf-8")
    (goals_path / "3-weekly.md").write_text(
        "---\nweek: 2026-W19\n---\n",
        encoding="utf-8",
    )
    processor = CliProcessor(vault_path)

    processor.process_daily = lambda day, mode=SCHEDULED_MODE: {  # type: ignore[method-assign]
        "report": "📊 **Daily**",
        "processed_entries": 1,
        "mode": mode,
    }
    processor.generate_weekly_system_reflection = lambda day=None, refresh_qmd=False: {  # type: ignore[method-assign]
        "error": "LLM unavailable",
        "processed_entries": 0,
    }
    processor.audit_cycle_result = lambda cycle_name, day, result: {  # type: ignore[method-assign]
        "cycle_name": cycle_name,
        "task_candidates": [],
        "tasks_created": [],
    }
    processor._run_control_plane_maintenance_workflow = lambda name: {  # type: ignore[method-assign]
        "report": "",
        "processed_entries": 0,
        "searchable_write": False,
    }
    processor._refresh_qmd_index = lambda: None  # type: ignore[method-assign]

    result = processor.run_scheduled_cycle(date(2026, 5, 10))

    assert [cycle["name"] for cycle in result["periodic_cycles"]][:2] == [
        "weekly_system_reflection",
        "weekly_goals_rollover",
    ]
    assert result["periodic_cycles"][0]["result"]["error"] == "LLM unavailable"
    assert result["periodic_cycles"][1]["result"]["to_week"] == "2026-W20"
    assert "week: 2026-W20" in (goals_path / "3-weekly.md").read_text(
        encoding="utf-8",
    )


def test_scheduled_cycle_catches_up_stale_week_after_missed_sunday(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    goals_path = vault_path / "goals"
    goals_path.mkdir(parents=True)
    (vault_path / "MEMORY.md").write_text("memory\n", encoding="utf-8")
    (goals_path / "3-weekly.md").write_text(
        (
            "---\n"
            "week: 2026-W29\n"
            "---\n\n"
            "- Previous: 2026-W28\n\n"
            "*Week Started: 2026-07-13*\n"
        ),
        encoding="utf-8",
    )
    processor = CliProcessor(vault_path)

    processor.process_daily = lambda day, mode=SCHEDULED_MODE: {  # type: ignore[method-assign]
        "error": "Daily LLM unavailable",
        "processed_entries": 0,
        "mode": mode,
    }
    processor.audit_cycle_result = lambda cycle_name, day, result: {  # type: ignore[method-assign]
        "cycle_name": cycle_name,
        "task_candidates": [],
        "tasks_created": [],
    }
    processor._run_control_plane_maintenance_workflow = lambda name: {  # type: ignore[method-assign]
        "report": "",
        "processed_entries": 0,
        "searchable_write": False,
    }
    processor._refresh_qmd_index = lambda: None  # type: ignore[method-assign]

    result = processor.run_scheduled_cycle(date(2026, 7, 20))

    assert result["periodic_cycles"][0]["name"] == "weekly_goals_rollover"
    assert result["periodic_cycles"][0]["result"]["to_week"] == "2026-W30"
    content = (goals_path / "3-weekly.md").read_text(encoding="utf-8")
    assert "week: 2026-W30" in content
    assert "- Previous: 2026-W29" in content
    assert "*Week Started: 2026-07-20*" in content


def test_sunday_rollover_runs_after_other_due_reviews(tmp_path: Path) -> None:
    vault_path = tmp_path / "vault"
    goals_path = vault_path / "goals"
    goals_path.mkdir(parents=True)
    (vault_path / "MEMORY.md").write_text("memory\n", encoding="utf-8")
    (goals_path / "3-weekly.md").write_text(
        (
            "---\n"
            "week: 2026-W22\n"
            "---\n\n"
            "# Weekly Focus\n\n"
            "## ONE Big Thing\n\n"
            "> **If I accomplish nothing else, I will:**\n"
            "> Старый фокус недели.\n\n"
            "---\n\n"
            "### Next Week Focus\n\n"
            "> Новый фокус следующей недели.\n"
        ),
        encoding="utf-8",
    )
    processor = CliProcessor(vault_path)
    monthly_saw_current_week = {"value": False}

    processor.process_daily = lambda day, mode=SCHEDULED_MODE: {  # type: ignore[method-assign]
        "report": "📊 **Daily**",
        "processed_entries": 1,
        "mode": mode,
    }
    processor.generate_weekly_system_reflection = lambda day=None, refresh_qmd=False: {  # type: ignore[method-assign]
        "report": "🛠 **Reflection**",
        "processed_entries": 1,
        "searchable_write": True,
    }

    def fake_monthly(day=None, refresh_qmd=False):  # noqa: ANN001, ANN202
        del day, refresh_qmd
        monthly_saw_current_week["value"] = "week: 2026-W22" in (
            goals_path / "3-weekly.md"
        ).read_text(encoding="utf-8")
        return {
            "report": "🗓 **Monthly**",
            "processed_entries": 1,
            "searchable_write": True,
        }

    processor.run_monthly_cycle = fake_monthly  # type: ignore[method-assign]
    processor.audit_cycle_result = lambda cycle_name, day, result: {  # type: ignore[method-assign]
        "cycle_name": cycle_name,
        "label": cycle_name,
        "summary": "",
        "issues": [],
        "task_candidates": [],
        "tasks_created": [],
    }
    processor._run_control_plane_maintenance_workflow = lambda name: {  # type: ignore[method-assign]
        "report": "",
        "processed_entries": 0,
        "searchable_write": False,
    }
    processor._refresh_qmd_index = lambda: None  # type: ignore[method-assign]

    result = processor.run_scheduled_cycle(date(2026, 5, 31))

    assert [cycle["name"] for cycle in result["periodic_cycles"]][:3] == [
        "weekly_system_reflection",
        "monthly",
        "weekly_goals_rollover",
    ]
    assert monthly_saw_current_week == {"value": True}
    assert "week: 2026-W23" in (goals_path / "3-weekly.md").read_text(
        encoding="utf-8",
    )


def test_run_scheduled_cycle_runs_compiled_nightly_maintenance(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    processor = CliProcessor(vault_path)
    refresh_calls = {"count": 0}

    processor.process_daily = lambda day, mode=SCHEDULED_MODE: {  # type: ignore[method-assign]
        "report": "📊 **Daily**",
        "processed_entries": 1,
    }
    processor._scheduled_cycle_names_for_day = lambda day: []  # type: ignore[method-assign]
    processor.audit_cycle_result = lambda cycle_name, day, result: {  # type: ignore[method-assign]
        "cycle_name": cycle_name,
        "task_candidates": [],
        "tasks_created": [],
    }
    processor._run_compiled_nightly_maintenance = lambda: {  # type: ignore[method-assign]
        "report": "## 🧩 Compiled Maintenance\n\n- Queue drained: 2",
        "processed_entries": 1,
        "searchable_write": False,
        "lint_issues": [{"path": "compiled/projects/x.md"}],
        "backfilled": ["compiled/projects/x.md"],
    }
    processor._run_vault_health_cycle = lambda: {  # type: ignore[method-assign]
        "report": "## 🩺 Vault Health\n\n- Score: 79.3/100",
        "processed_entries": 0,
        "searchable_write": False,
    }
    processor._refresh_qmd_index = lambda: refresh_calls.__setitem__(  # type: ignore[method-assign]
        "count",
        refresh_calls["count"] + 1,
    )

    result = processor.run_scheduled_cycle(date(2026, 4, 4))

    assert [cycle["name"] for cycle in result["periodic_cycles"]] == [
        "maintenance.compiled-nightly",
        "maintenance.vault-health",
        "maintenance.compiled-fact-check",
        "maintenance.compiled-wiki-care",
        "maintenance.compiled-digest",
    ]
    assert "## 🧩 Compiled Maintenance" in result["report"]
    assert "## 🩺 Vault Health" in result["report"]
    # daily 1 + compiled-nightly 1; other maintenance has no new content.
    assert result["periodic_cycles"][-1]["result"]["skipped"] is True
    assert result["processed_entries"] == 2
    assert refresh_calls["count"] == 1


def test_run_scheduled_cycle_survives_one_maintenance_workflow_raising(
    tmp_path: Path,
) -> None:
    """Задача N дефект 3: an unhandled exception from one maintenance
    workflow (kind=maintenance, trigger=scheduled-post) must not take down
    the rest of that loop -- mirrors the neighboring periodic-cycle loop's
    own try/except (~4535-4559). Before the fix, ``maintenance.vault-health``
    raising here would propagate straight out of ``run_scheduled_cycle`` and
    ``maintenance.compiled-fact-check``/``maintenance.compiled-digest``
    (in particular the digest, whose whole job is to report on what the
    prior steps did) would never run at all."""
    vault_path = tmp_path / "vault"
    processor = CliProcessor(vault_path)

    processor.process_daily = lambda day, mode=SCHEDULED_MODE: {  # type: ignore[method-assign]
        "report": "📊 **Daily**",
        "processed_entries": 1,
    }
    processor._scheduled_cycle_names_for_day = lambda day: []  # type: ignore[method-assign]
    processor.audit_cycle_result = lambda cycle_name, day, result: {  # type: ignore[method-assign]
        "cycle_name": cycle_name,
        "task_candidates": [],
        "tasks_created": [],
    }
    processor._refresh_qmd_index = lambda: None  # type: ignore[method-assign]

    def _fake_workflow(name: str) -> dict[str, Any]:
        if name == "maintenance.vault-health":
            raise RuntimeError("boom")
        return {"report": "", "processed_entries": 0, "searchable_write": False}

    processor._run_control_plane_maintenance_workflow = _fake_workflow  # type: ignore[method-assign]

    result = processor.run_scheduled_cycle(date(2026, 4, 4))

    names = [cycle["name"] for cycle in result["periodic_cycles"]]
    assert names == [
        "maintenance.compiled-nightly",
        "maintenance.vault-health",
        "maintenance.compiled-fact-check",
        "maintenance.compiled-wiki-care",
        "maintenance.compiled-digest",
    ]
    results_by_name = {
        cycle["name"]: cycle["result"] for cycle in result["periodic_cycles"]
    }
    assert results_by_name["maintenance.vault-health"]["error"] == "boom"
    assert "error" not in results_by_name["maintenance.compiled-fact-check"]
    assert "error" not in results_by_name["maintenance.compiled-wiki-care"]
    assert "error" not in results_by_name["maintenance.compiled-digest"]
    # Surviving the crash is only half of it (code review): the combined
    # report is what actually reaches the owner at 21:00, and a workflow
    # that raised has no ``report`` of its own, so it used to contribute an
    # empty string and the night read as a clean run. The traceback lands
    # in the service log, which nobody opens.
    assert "❌ **Здоровье vault**" in result["report"]
    assert "boom" in result["report"]


def test_weekly_goals_rollover_failure_records_health_and_reports_error(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    processor = CliProcessor(vault_path)
    audited: list[str] = []

    processor.process_daily = lambda day, mode=SCHEDULED_MODE: {  # type: ignore[method-assign]
        "report": "📊 **Daily**",
        "processed_entries": 1,
    }
    processor._scheduled_cycle_names_for_day = lambda day: []  # type: ignore[method-assign]

    def _raise(**kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("rollover boom")

    processor.rollover_weekly_goals = _raise  # type: ignore[method-assign]

    def _audit(cycle_name: str, day: date, result: dict[str, Any]) -> dict[str, Any]:
        audited.append(cycle_name)
        return {"cycle_name": cycle_name, "task_candidates": [], "tasks_created": []}

    processor.audit_cycle_result = _audit  # type: ignore[method-assign]
    processor._refresh_qmd_index = lambda: None  # type: ignore[method-assign]
    processor._run_control_plane_maintenance_workflow = lambda name: {  # type: ignore[method-assign]
        "report": "",
        "processed_entries": 0,
    }

    result = processor.run_scheduled_cycle(date(2026, 4, 5))  # Sunday

    assert load_job_health(vault_path)["weekly_goals_rollover"][
        "consecutive_failures"
    ] == 1
    assert "❌" in result["report"]
    assert "rollover boom" in result["report"]
    rollover = [
        c for c in result["periodic_cycles"] if c["name"] == "weekly_goals_rollover"
    ]
    assert len(rollover) == 1
    assert rollover[0]["result"]["error"] == "rollover boom"
    assert "weekly_goals_rollover" in audited


def _stub_cycle_around_failed_daily(processor: CliProcessor) -> None:
    processor.process_daily = lambda day, mode=SCHEDULED_MODE: {  # type: ignore[method-assign]
        "error": "Processing timed out",
        "processed_entries": 0,
    }
    processor._scheduled_cycle_names_for_day = lambda day: []  # type: ignore[method-assign]
    processor.audit_cycle_result = lambda cycle_name, day, result: {  # type: ignore[method-assign]
        "cycle_name": cycle_name,
        "task_candidates": [],
        "tasks_created": [],
    }
    processor._refresh_qmd_index = lambda: None  # type: ignore[method-assign]


def test_scheduled_cycle_keeps_daily_error_out_of_top_level_error(
    tmp_path: Path,
) -> None:
    processor = CliProcessor(tmp_path / "vault")
    _stub_cycle_around_failed_daily(processor)
    processor._run_control_plane_maintenance_workflow = lambda name: {  # type: ignore[method-assign]
        "report": "",
        "processed_entries": 0,
    }

    result = processor.run_scheduled_cycle(date(2026, 4, 4))

    # Top-level "error" means "the cycle did not run"; a failed daily part
    # must not hide the maintenance results next to it.
    assert "error" not in result
    assert result["daily_error"] == "Processing timed out"
    assert result["daily"]["error"] == "Processing timed out"
    assert [cycle["name"] for cycle in result["periodic_cycles"]] == [
        "maintenance.compiled-nightly",
        "maintenance.vault-health",
        "maintenance.compiled-fact-check",
        "maintenance.compiled-wiki-care",
        "maintenance.compiled-digest",
    ]
    assert "Processing timed out" in result["report"]
    assert "VERIFY" in result["report"]
    assert "handoff" in result["report"]


def test_daily_error_does_not_hide_disabled_step_notice(tmp_path: Path) -> None:
    vault_path = tmp_path / "vault"
    processor = CliProcessor(vault_path)
    _stub_cycle_around_failed_daily(processor)
    save_job_health(
        vault_path,
        {
            "maintenance.vault-health": {
                "consecutive_failures": JOB_HEALTH_DISABLE_THRESHOLD - 1,
                "last_error": "boom",
                "last_failure_at": "2026-04-03T21:00:00+00:00",
                "disabled": False,
            }
        },
    )
    processor._run_control_plane_maintenance_workflow = lambda name: (  # type: ignore[method-assign]
        {"error": "x", "processed_entries": 0}
        if name == "maintenance.vault-health"
        else {"report": "", "processed_entries": 0}
    )

    result = processor.run_scheduled_cycle(date(2026, 4, 4))

    assert "error" not in result
    assert "отключён после" in result["report"]
    # The Telegram digest must carry the notice too, not only the report.
    assert result["disabled_steps_notice"].startswith("⛔ Отключены:")
    digest = _build_scheduled_digest(date(2026, 4, 4), result, {})
    assert result["disabled_steps_notice"] in digest


def test_scheduled_cycle_empty_daily_error_is_still_an_error(tmp_path: Path) -> None:
    processor = CliProcessor(tmp_path / "vault")
    _stub_cycle_around_failed_daily(processor)
    processor.process_daily = lambda day, mode=SCHEDULED_MODE: {  # type: ignore[method-assign]
        "error": "",
        "processed_entries": 0,
    }
    processor._run_control_plane_maintenance_workflow = lambda name: {  # type: ignore[method-assign]
        "report": "",
        "processed_entries": 0,
    }

    result = processor.run_scheduled_cycle(date(2026, 4, 4))

    assert result["daily_error"] == "unknown error"
    assert "`unknown error`" in result["report"]


def test_run_scheduled_cycle_uses_control_plane_labels_for_maintenance(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    processor = CliProcessor(vault_path)

    processor.process_daily = lambda day, mode=SCHEDULED_MODE: {  # type: ignore[method-assign]
        "report": "📊 **Daily**",
        "processed_entries": 1,
    }
    processor._scheduled_cycle_names_for_day = lambda day: []  # type: ignore[method-assign]
    processor._refresh_qmd_index = lambda: None  # type: ignore[method-assign]
    processor._run_compiled_nightly_maintenance = lambda: {  # type: ignore[method-assign]
        "report": "",
        "processed_entries": 0,
    }
    processor._run_vault_health_cycle = lambda: {  # type: ignore[method-assign]
        "report": "",
        "processed_entries": 0,
    }

    result = processor.run_scheduled_cycle(date(2026, 4, 4))

    assert [cycle["label"] for cycle in result["periodic_cycles"]] == [
        "Поддержка compiled-слоя",
        "Здоровье vault",
        "Проверка источников compiled",
        "Уход за вики",
        "Дайджест обогащения compiled",
    ]


def test_scheduled_cycle_keeps_only_post_maintenance_vault_health(
    tmp_path: Path,
) -> None:
    processor = CliProcessor(tmp_path / "vault")
    processor.process_daily = lambda day, mode=SCHEDULED_MODE: {  # type: ignore[method-assign]
        "report": (
            "# Итоги дня\n\n"
            "## 📊 Здоровье хранилища\n\n"
            "Оценка: 99/100\n\n"
            "## ⚠️ Наблюдения\n\n"
            "- Нужна проверка"
        ),
        "processed_entries": 1,
    }
    processor._scheduled_cycle_names_for_day = lambda day: []  # type: ignore[method-assign]
    processor.audit_cycle_result = lambda cycle_name, day, result: {  # type: ignore[method-assign]
        "cycle_name": cycle_name,
        "task_candidates": [],
        "tasks_created": [],
    }
    processor._run_compiled_nightly_maintenance = lambda: {  # type: ignore[method-assign]
        "report": "## 🧩 Поддержка compiled-слоя\n\n- Очередь обработана: 0",
        "processed_entries": 0,
    }
    processor._run_vault_health_cycle = lambda: {  # type: ignore[method-assign]
        "report": "## 🩺 Здоровье vault\n\n- Оценка: 100.0/100",
        "processed_entries": 0,
    }
    processor._refresh_qmd_index = lambda: None  # type: ignore[method-assign]

    result = processor.run_scheduled_cycle(date(2026, 7, 22))

    assert "Здоровье хранилища" not in result["report"]
    assert result["report"].count("Здоровье vault") == 1
    assert "## ⚠️ Наблюдения" in result["report"]


def test_compiled_nightly_report_separates_lint_from_freshness_backlog(
    tmp_path: Path,
    monkeypatch,
) -> None:
    vault_path = tmp_path / "vault"
    _write_vault_manifest(vault_path)
    processor = CliProcessor(vault_path)

    def fake_run_nightly(self):  # noqa: ANN001, ANN202
        del self
        return {
            "queued_drained": 0,
            "consolidations": [],
            "backfilled": [],
            "lint_issues": [
                {"path": "compiled/projects/a.md", "issue": "broken-source-link"},
                {"path": "compiled/projects/b.md", "issue": "missing-sources"},
            ],
            "freshness_issues": [
                {
                    "path": f"compiled/projects/{index}.md",
                    "issue": "source-changed",
                }
                for index in range(7)
            ],
            "queue_errors": [],
        }

    monkeypatch.setattr(
        "d_brain.services.processor.CompiledBriefingService.run_nightly_maintenance",
        fake_run_nightly,
    )

    result = processor._run_compiled_nightly_maintenance()

    assert "- Проблемы проверки: 2" in result["report"]
    assert "- Карточки к переоценке: 7" in result["report"]


def test_compiled_nightly_report_surfaces_budget_exhaustion(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Дефект 1 (задача N, ТЗ 5.5 инв 7): the combined nightly report must
    surface a budget-exhausted pass too, not just the dedicated compile
    digest -- ``run_nightly_maintenance``'s own return value has no
    ``budget_exhausted`` key, only the pass journal
    (``.session/compile-enrich.json``) does, and this report must read it
    back rather than staying silent. The technical name must be translated,
    not shown raw."""
    vault_path = tmp_path / "vault"
    _write_vault_manifest(vault_path)
    session_dir = vault_path / ".session"
    session_dir.mkdir(parents=True)
    (session_dir / "compile-enrich.json").write_text(
        '{"status": "ok", "error": "", "budget_exhausted": ["pages-per-pass"]}',
        encoding="utf-8",
    )
    processor = CliProcessor(vault_path)

    def fake_run_nightly(self):  # noqa: ANN001, ANN202
        del self
        return {
            "queued_drained": 0,
            "consolidations": [],
            "backfilled": [],
            "lint_issues": [],
            "freshness_issues": [],
            "queue_errors": [],
        }

    monkeypatch.setattr(
        "d_brain.services.processor.CompiledBriefingService.run_nightly_maintenance",
        fake_run_nightly,
    )

    result = processor._run_compiled_nightly_maintenance()

    assert "Бюджет прохода исчерпан" in result["report"]
    assert "pages-per-pass" not in result["report"]


def test_run_compiled_fact_check_cycle_reports_in_russian_by_default(
    tmp_path: Path,
    monkeypatch,
) -> None:
    vault_path = tmp_path / "vault"
    processor = CliProcessor(vault_path)
    monkeypatch.setattr(
        "d_brain.services.processor.run_monthly_fact_check",
        lambda vault_path, **kwargs: {
            "status": "ok",
            "pages_checked": 3,
            "pages_patched": 2,
            "pages_flagged": 1,
            "claims_checked": 5,
            "claims_failed": 1,
            "claims_unverifiable": 0,
            "errors": [],
        },
    )

    result = processor._run_compiled_fact_check_cycle()

    assert "## 🔎 Проверка источников compiled" in result["report"]
    assert "- Страниц проверено: 3" in result["report"]
    assert "- Метки обновлены: 2" in result["report"]
    assert "- Отправлено на решение владельца: 1" in result["report"]
    expected = (
        "- Записей проверено технически: 5, "
        "проблем с источниками или конфликтами: 1, непроверяемых: 0"
    )
    assert expected in result["report"]


def test_run_compiled_fact_check_cycle_reports_in_english_for_english_setting(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Sibling cycles (compiled nightly maintenance, vault health) branch on
    ``content_language``; this cycle must too instead of always reporting in
    Russian (code-review defect 3)."""
    vault_path = tmp_path / "vault"
    processor = CliProcessor(vault_path, content_language="en")
    monkeypatch.setattr(
        "d_brain.services.processor.run_monthly_fact_check",
        lambda vault_path, **kwargs: {
            "status": "ok",
            "pages_checked": 3,
            "pages_patched": 2,
            "pages_flagged": 1,
            "claims_checked": 5,
            "claims_failed": 1,
            "claims_unverifiable": 0,
            "errors": ["compiled/topics/aurora.md: boom"],
        },
    )

    result = processor._run_compiled_fact_check_cycle()

    assert "## 🔎 Compiled Source Check" in result["report"]
    assert "- Pages checked: 3" in result["report"]
    assert "- Metadata updated: 2" in result["report"]
    assert "- Sent to owner for a decision: 1" in result["report"]
    assert ("- Records checked technically: 5, "
            "source or conflict issues: 1, unverifiable: 0") in result["report"]
    assert "- Write errors: 1" in result["report"]
    assert "Проверка фактов" not in result["report"]


@pytest.mark.parametrize(
    ("language", "expected", "unexpected"),
    [
        ("ru", "- Вытеснено из очереди решений: 2", "очереди решений: 0"),
        ("en", "- Evicted from the decisions queue: 2", "queue: 0"),
    ],
)
def test_run_compiled_fact_check_cycle_reports_queue_evictions(
    tmp_path: Path,
    monkeypatch,
    language: str,
    expected: str,
    unexpected: str,
) -> None:
    """A bulk fact-check run can push the decisions queue past its cap, and
    whatever gets evicted is work the owner asked for and will never see
    again. ``run_monthly_fact_check`` counts it, but this cycle used to drop
    the number on the floor, so the nightly report stayed silent about it."""
    vault_path = tmp_path / "vault"
    processor = CliProcessor(vault_path, content_language=language)
    payload = {
        "status": "ok",
        "pages_checked": 32,
        "pages_patched": 0,
        "pages_flagged": 32,
        "claims_checked": 32,
        "claims_failed": 32,
        "claims_unverifiable": 0,
        "errors": [],
        "queue_evictions": 2,
    }
    monkeypatch.setattr(
        "d_brain.services.processor.run_monthly_fact_check",
        lambda vault_path, **kwargs: dict(payload),
    )

    result = processor._run_compiled_fact_check_cycle()

    assert expected in result["report"]

    payload["queue_evictions"] = 0
    quiet = processor._run_compiled_fact_check_cycle()

    assert unexpected not in quiet["report"]


def _write_digest_journal(vault_path: Path, status: str) -> None:
    journal = vault_path / ".session" / "compile-enrich.json"
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text('{"status": "' + status + '"}', encoding="utf-8")


def _write_digest_topic_page(vault_path: Path, day: date) -> None:
    page_path = vault_path / "compiled" / "topics" / "aurora.md"
    page_path.parent.mkdir(parents=True, exist_ok=True)
    page_path.write_text(
        "---\n"
        "type: compiled-briefing\n"
        "domain: topics\n"
        'description: "Проект Аврора"\n'
        "status: active\n"
        f"created: {day.isoformat()}\n"
        f"updated: {day.isoformat()}\n"
        "freshness_state: fresh\n"
        "confidence: high\n"
        f"last_accessed: {day.isoformat()}\n"
        "relevance: 0.80\n"
        "tier: active\n"
        "---\n\n"
        "# Проект Аврора\n\n"
        "## Sources That Shaped This Page\n\n"
        "| Date | Source | What Added |\n"
        "| --- | --- | --- |\n"
        f"| {day.isoformat()} | [[daily/{day.isoformat()}.md]] | обновление |\n",
        encoding="utf-8",
    )


def test_run_compiled_digest_cycle_skips_without_manifest(tmp_path: Path) -> None:
    """A vault with no project manifest yet (a fresh vault before its first
    compiled-nightly pass, or -- as here -- a vault whose parent directory
    the autouse ``_cycle_manifest`` fixture never wrote a manifest for) must
    be treated exactly like a quiet night: skipped, no exception, and no
    write attempt. Verified by running, per the task's explicit requirement
    for this guarantee, not by reasoning about it."""
    vault_path = tmp_path / "no-manifest" / "vault"
    processor = CliProcessor(vault_path)

    result = processor._run_compiled_digest_cycle()

    assert result == {
        "report": "",
        "processed_entries": 0,
        "skipped": True,
        "searchable_write": False,
    }
    assert not vault_path.exists()


def test_run_compiled_digest_cycle_skips_quiet_day(tmp_path: Path) -> None:
    """With a manifest present (autouse fixture) but a real "no-work"
    journal and nothing else in ``compiled/``, ``build_daily_digest`` itself
    returns ``None`` -- a second, distinct skip path from the no-manifest
    case above, reached only after the manifest check passes."""
    vault_path = tmp_path / "vault"
    (vault_path / "compiled").mkdir(parents=True)
    _write_digest_journal(vault_path, "no-work")
    processor = CliProcessor(vault_path)

    result = processor._run_compiled_digest_cycle()

    assert result == {
        "report": "",
        "processed_entries": 0,
        "skipped": True,
        "searchable_write": False,
    }
    assert not (vault_path / "summaries").exists()


def test_run_compiled_digest_cycle_writes_and_sends_on_changed_day(
    tmp_path: Path, monkeypatch
) -> None:
    """On a day with a real compiled-page change, the cycle writes the
    digest file, returns the text in ``report``, and also sends that text
    directly over Telegram.
    ``write_validated_vault_markdown`` is monkeypatched because the real one
    cannot run in this sandbox (see ``test_compiled_enrich_report.py``'s
    module docstring for the confirmed environment limitation)."""
    vault_path = tmp_path / "vault"
    today = date.today()
    _write_digest_topic_page(vault_path, today)
    processor = CliProcessor(vault_path)

    write_calls: list[Path] = []
    send_calls: list[str] = []
    monkeypatch.setattr(
        "d_brain.services.processor.write_validated_vault_markdown",
        lambda vault_path, path, content, **kwargs: write_calls.append(path),
    )
    monkeypatch.setattr(
        "d_brain.services.processor.send_telegram_text_sync",
        lambda text, **kwargs: send_calls.append(text),
    )

    result = processor._run_compiled_digest_cycle()

    assert result["processed_entries"] == 1
    assert result["searchable_write"] is True
    assert result["report"] == send_calls[0]
    assert result["summary_path"] == f"summaries/compile/{today.isoformat()}.md"
    assert write_calls == [
        vault_path / "summaries" / "compile" / f"{today.isoformat()}.md"
    ]
    assert len(send_calls) == 1
    assert "compiled/topics/aurora.md" in send_calls[0]


def test_run_compiled_digest_cycle_regenerates_queue_document_same_lock(
    tmp_path: Path, monkeypatch
) -> None:
    """Задача N: the nightly safety net regenerates the human-readable
    decisions-queue mirror file even on a day when no response handler ran,
    inside the same lock as the digest write -- not a second, independent
    lock acquisition (``vault_write_lock`` is not reentrant)."""
    vault_path = tmp_path / "vault"
    today = date.today()
    _write_digest_topic_page(vault_path, today)
    processor = CliProcessor(vault_path)

    write_calls: list[tuple[Path, object]] = []
    monkeypatch.setattr(
        "d_brain.services.processor.write_validated_vault_markdown",
        lambda vault_path, path, content, **kwargs: write_calls.append(
            (path, kwargs.get("existing_lock"))
        ),
    )
    monkeypatch.setattr(
        "d_brain.services.processor.send_telegram_text_sync",
        lambda text, **kwargs: None,
    )
    queue_doc_calls: list[tuple[Path, object]] = []
    monkeypatch.setattr(
        "d_brain.services.processor.write_queue_document",
        lambda vault_path, *, manifest, existing_lock: queue_doc_calls.append(
            (vault_path, existing_lock)
        ),
    )

    result = processor._run_compiled_digest_cycle()

    assert result["searchable_write"] is True
    assert len(queue_doc_calls) == 1
    assert queue_doc_calls[0][0] == vault_path
    assert len(write_calls) == 1
    assert queue_doc_calls[0][1] is write_calls[0][1]


def test_run_compiled_digest_cycle_skips_queue_document_regen_on_quiet_day(
    tmp_path: Path, monkeypatch
) -> None:
    """On a quiet day (``build_daily_digest`` returns ``None``), the cycle
    returns before the digest write's lock is even opened -- the nightly
    queue-document regen must not run either, since it only ever happens
    inside that lock."""
    vault_path = tmp_path / "vault"
    (vault_path / "compiled").mkdir(parents=True)
    _write_digest_journal(vault_path, "no-work")
    processor = CliProcessor(vault_path)

    queue_doc_calls: list[tuple] = []
    monkeypatch.setattr(
        "d_brain.services.processor.write_queue_document",
        lambda *a, **k: queue_doc_calls.append((a, k)),
    )

    result = processor._run_compiled_digest_cycle()

    assert result["skipped"] is True
    assert queue_doc_calls == []


def test_run_scheduled_cycle_refreshes_qmd_even_when_no_periodic_write(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    processor = CliProcessor(vault_path)
    refresh_calls = {"count": 0}

    processor.process_daily = lambda day, mode=SCHEDULED_MODE: {  # type: ignore[method-assign]
        "report": "📊 **Daily**",
        "processed_entries": 1,
    }
    processor._scheduled_cycle_names_for_day = lambda day: []  # type: ignore[method-assign]
    processor.audit_cycle_result = lambda cycle_name, day, result: {  # type: ignore[method-assign]
        "cycle_name": cycle_name,
        "task_candidates": [],
        "tasks_created": [],
    }
    processor._run_compiled_nightly_maintenance = lambda: {  # type: ignore[method-assign]
        "report": "",
        "processed_entries": 0,
        "searchable_write": False,
    }
    processor._run_vault_health_cycle = lambda: {  # type: ignore[method-assign]
        "report": "",
        "processed_entries": 0,
        "searchable_write": False,
    }
    processor._refresh_qmd_index = lambda: refresh_calls.__setitem__(  # type: ignore[method-assign]
        "count",
        refresh_calls["count"] + 1,
    )

    processor.run_scheduled_cycle(date(2026, 4, 4))

    assert refresh_calls["count"] == 1


def test_run_vault_health_cycle_repairs_low_health_with_broken_links(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    processor = CliProcessor(vault_path)
    calls: list[tuple[str, ...]] = []
    stats_queue = [
        {
            "health_score": 72.4,
            "broken_link_count": 3,
            "orphan_count": 4,
            "weakly_connected_count": 40,
        },
        {
            "health_score": 86.1,
            "broken_link_count": 0,
            "orphan_count": 4,
            "weakly_connected_count": 32,
        },
    ]

    processor._rebuild_graph = lambda: calls.append(("analyze",)) or True  # type: ignore[method-assign]
    processor._load_graph_stats = lambda: stats_queue.pop(0)  # type: ignore[method-assign]
    processor._run_uv_script = lambda *args: calls.append(args)  # type: ignore[method-assign]

    result = processor._run_vault_health_cycle()

    assert result["repair_applied"] is True
    assert result["health_score"] == 86.1
    assert result["broken_link_count"] == 0
    assert result["orphan_count"] == 4
    assert result["weakly_connected_count"] == 32
    assert calls == [
        ("analyze",),
        ("skills/vault-health/scripts/fix_links.py", "--apply"),
        ("analyze",),
    ]


def test_run_vault_health_cycle_returns_error_when_analyze_fails(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    processor = CliProcessor(vault_path)
    reads: list[int] = []
    processor._run_uv_script = lambda *args: False  # type: ignore[method-assign]
    # The previous graph must not be read after a failed rebuild.
    processor._load_graph_stats = lambda: reads.append(1) or {}  # type: ignore[method-assign]

    result = processor._run_vault_health_cycle()

    assert "error" in result
    assert "report" not in result
    assert reads == []
    assert not (vault_path / "attachments" / "vault-map.html").exists()


def test_run_vault_health_cycle_returns_error_when_rebuild_after_repair_fails(
    tmp_path: Path,
) -> None:
    processor = CliProcessor(tmp_path / "vault")
    rebuilds = iter([True, False])
    reads: list[int] = []

    def load_stats() -> dict[str, Any]:
        reads.append(1)
        return {"health_score": 50.0, "broken_link_count": 3}

    processor._rebuild_graph = lambda: next(rebuilds)  # type: ignore[method-assign]
    processor._load_graph_stats = load_stats  # type: ignore[method-assign]
    processor._run_uv_script = lambda *args: True  # type: ignore[method-assign]

    result = processor._run_vault_health_cycle()

    assert "error" in result
    assert "report" not in result
    assert len(reads) == 1  # only the pre-repair read; no stale final read


def test_failed_graph_rebuild_counts_towards_vault_health_self_disable(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    processor = CliProcessor(vault_path)
    processor.process_daily = lambda day, mode=SCHEDULED_MODE: {  # type: ignore[method-assign]
        "report": "📊 **Daily**",
        "processed_entries": 0,
    }
    processor._scheduled_cycle_names_for_day = lambda day: []  # type: ignore[method-assign]
    processor.audit_cycle_result = lambda cycle_name, day, result: {  # type: ignore[method-assign]
        "cycle_name": cycle_name,
        "task_candidates": [],
        "tasks_created": [],
    }
    processor._refresh_qmd_index = lambda: None  # type: ignore[method-assign]
    processor._run_uv_script = lambda *args: False  # type: ignore[method-assign]

    def workflow(name: str) -> dict[str, Any]:
        if name == "maintenance.vault-health":
            return processor._run_vault_health_cycle()
        return {"report": "", "processed_entries": 0}

    processor._run_control_plane_maintenance_workflow = workflow  # type: ignore[method-assign]

    first = processor.run_scheduled_cycle(date(2026, 4, 4))
    assert load_job_health(vault_path)["maintenance.vault-health"][
        "consecutive_failures"
    ] == 1
    assert "❌ **Здоровье vault**" in first["report"]
    assert "Vault graph rebuild failed" in first["report"]

    for _ in range(2):
        processor.run_scheduled_cycle(date(2026, 4, 4))
    assert load_job_health(vault_path)["maintenance.vault-health"]["disabled"] is True


def test_run_scheduled_cycle_skips_maintenance_when_lock_is_busy(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    processor = CliProcessor(vault_path)
    lock_dir = vault_path / ".locks"
    lock_dir.mkdir(parents=True)
    lock_file = (lock_dir / "full-process.lock").open("a+", encoding="utf-8")
    try:
        import fcntl

        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        processor._run_compiled_nightly_maintenance = (  # type: ignore[method-assign]
            lambda: {"processed_entries": 1}
        )

        result = processor.run_scheduled_cycle(date(2026, 4, 4))
    finally:
        lock_file.close()

    assert result == {
        "error": "Full processing is already running",
        "processed_entries": 0,
    }


def test_run_vault_health_cycle_reports_daily_structure_issues_in_russian(
    tmp_path: Path,
) -> None:
    vault_path = tmp_path / "vault"
    processor = CliProcessor(vault_path)
    processor._rebuild_graph = lambda: True  # type: ignore[method-assign]
    processor._load_graph_stats = lambda: {  # type: ignore[method-assign]
        "health_score": 91.0,
        "broken_link_count": 1,
        "orphan_count": 2,
        "weakly_connected_count": 3,
        "malformed_daily_count": 1,
    }

    result = processor._run_vault_health_cycle()

    assert result["malformed_daily_count"] == 1
    assert "## 🩺 Здоровье vault" in result["report"]
    assert "- Нарушения структуры daily: 1" in result["report"]


def test_compiled_wiki_care_cycle_reports_changes_as_vault_links(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    processor = CliProcessor(tmp_path / "vault")
    monkeypatch.setattr(
        "d_brain.services.processor.run_weekly_wiki_care",
        lambda *args, **kwargs: {
            "status": "ok",
            "links_added": 2,
            "pages_created": 1,
            "questions_answered": 0,
            "articles_imported": 1,
            "changed_paths": ["compiled/topics/aurora.md"],
            "errors": [],
        },
    )

    result = processor._run_compiled_wiki_care_cycle()

    assert "Связей добавлено: 2" in result["report"]
    assert "- [[compiled/topics/aurora]]" in result["report"]
    assert result["processed_entries"] == 4


@pytest.mark.parametrize("status", ["skipped-interval", "no-work"])
def test_compiled_wiki_care_cycle_quiet_run_has_empty_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
) -> None:
    processor = CliProcessor(tmp_path / "vault")
    monkeypatch.setattr(
        "d_brain.services.processor.run_weekly_wiki_care",
        lambda *args, **kwargs: {"status": status, "errors": []},
    )

    result = processor._run_compiled_wiki_care_cycle()

    assert result["report"] == ""
    assert result["processed_entries"] == 0


def test_compiled_wiki_care_cycle_survives_an_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    processor = CliProcessor(tmp_path / "vault")

    def _boom(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("wiki care exploded")

    monkeypatch.setattr("d_brain.services.processor.run_weekly_wiki_care", _boom)

    result = processor._run_compiled_wiki_care_cycle()

    assert result == {"error": "wiki care exploded", "processed_entries": 0}


def test_audit_result_includes_unconfirmed(tmp_path: Path) -> None:
    processor = CliProcessor(tmp_path / "vault", todoist_api_key="token")
    processor._run_json_phase = lambda prompt, phase_name: {  # type: ignore[method-assign]
        "summary": "One problem",
        "issues": [
            {
                "title": "Broken",
                "severity": "high",
                "evidence": "e",
                "action": "Починить",
                "due": "2026-04-06",
                "project_hint": "Inbox",
            }
        ],
    }

    def fake_create(tasks: list[dict[str, Any]], **kwargs: Any) -> list[Any]:
        processor._todoist_unconfirmed = list(tasks)
        return []

    processor._create_todoist_tasks = fake_create  # type: ignore[method-assign]

    result = processor.audit_cycle_result(
        cycle_name="weekly_system_reflection",
        day=date(2026, 4, 5),
        result={"report": "ok"},
    )

    assert [t["content"] for t in result["tasks_unconfirmed"]] == ["Починить"]


def test_audit_relative_due_is_fixed_before_retry(tmp_path: Path, monkeypatch) -> None:
    import json
    import subprocess

    processor = CliProcessor(tmp_path / "vault", todoist_api_key="token")
    monkeypatch.setattr(processor, "_run_json_phase", lambda *a, **k: {
        "issues": [{"title": "Сбой", "severity": "high", "action": "Исправить",
                    "due": "завтра в 18:30", "project_hint": "Inbox"}],
    })
    monkeypatch.setattr(processor._project_catalog, "get_catalog", lambda **kw: {
        "available": False, "catalog": None,
    })
    monkeypatch.setattr(processor._project_router, "route_task", lambda *a, **kw: {})
    monkeypatch.setattr("d_brain.services.todoist_tasks.time.sleep", lambda _: None)
    calls = []

    def run(command, **kwargs):
        calls.append(json.loads(command[-1])["tasks"][0])
        if len(calls) <= 3:
            return subprocess.CompletedProcess(command, 1, "", "offline")
        return subprocess.CompletedProcess(command, 0, '{"tasks":[{"id":"1"}]}', "")

    monkeypatch.setattr("d_brain.services.todoist_tasks.run_in_process_group", run)
    processor.audit_cycle_result(cycle_name="daily", day=date(2027, 12, 31), result={})
    assert processor._load_pending_todoist_tasks()[0]["due_hint"] == "2028-01-01 18:30"
    processor._retry_pending_todoist_tasks()
    assert calls[-1]["dueString"] == "2028-01-01 18:30"
