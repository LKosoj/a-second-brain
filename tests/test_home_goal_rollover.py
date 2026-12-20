from pathlib import Path

import pytest

from d_brain.bot import dashboard
from d_brain.services.processor_periodic import promote_next_week_focus


@pytest.mark.parametrize(
    ("heading", "label"),
    [
        ("Главное", "Если я выполню только одно, то:"),
        ("ONE Big Thing", "If I accomplish nothing else, I will:"),
    ],
)
@pytest.mark.parametrize("gap", ["\n\n", "\n\n\n", "\n  \n"])
@pytest.mark.parametrize("separator", ["\n---\n", "\n"])
def test_rollover_preserves_everything_after_quote(
    heading: str, label: str, gap: str, separator: str
) -> None:
    source = (
        f"## {heading}{gap}> **{label}**\n> старая\n> вторая строка\n"
        f"{separator}## Дальше\n- задача\n<!-- важно -->\n"
        "## Фокус следующей недели\n\n> путь \\1 и $цель\n"
    )
    result = promote_next_week_focus(source)
    assert (
        f"> **{label}**\n> путь \\1 и $цель\n"
        f"{separator}## Дальше\n- задача\n<!-- важно -->"
        in result
    )
    assert promote_next_week_focus(
        source.replace("> путь \\1 и $цель", "нет цели")
    ) == source.replace("> путь \\1 и $цель", "нет цели")


def test_edit_russian_goal_then_rollover(tmp_path: Path) -> None:
    path = tmp_path / "goals" / "3-weekly.md"
    path.parent.mkdir()
    path.write_text(
        "## Главное\n\n> **If I accomplish nothing else, I will:**\n"
        "> старая\n\n## Фокус следующей недели\n\n> новая\n",
        encoding="utf-8",
    )
    dashboard.update_weekly_one_big_thing(tmp_path, "из меню")
    edited = path.read_text(encoding="utf-8")
    assert "> **Если я выполню только одно, то:**\n> из меню" in edited
    result = promote_next_week_focus(edited)
    assert "> **Если я выполню только одно, то:**\n> новая" in result
    assert result.count("> новая") == 2


def test_home_counts_daily_entries_and_previous_pending(tmp_path: Path) -> None:
    today = dashboard.owner_today()
    daily = tmp_path / "daily"
    daily.mkdir()
    (daily / f"{today.isoformat()}.md").write_text(
        "## 10:00 [text]\nодна\n<!-- d-brain:entry-status: already_processed -->\n"
        "\n## 10:01 [voice]\nдве\n",
        encoding="utf-8",
    )
    (daily / f"{(today - dashboard.timedelta(days=1)).isoformat()}.md").write_text(
        "## 09:00 [text]\nстарая\n", encoding="utf-8"
    )
    text = dashboard.build_home_text(tmp_path, 1)
    assert "Сегодня записей: **2**, обработано: **1**" in text
    assert "Не обработано за прошлые дни: **1**" in text


def test_home_distinguishes_unreadable_goal_from_missing(tmp_path: Path) -> None:
    assert "не задана" in dashboard.build_home_text(tmp_path, 1)
    (tmp_path / "goals" / "3-weekly.md").mkdir(parents=True)
    text = dashboard.build_home_text(tmp_path, 1)
    assert "сведения недоступны" in text
    assert "не задана" not in text


def test_dashboard_ignores_only_service_entries(tmp_path: Path) -> None:
    daily = tmp_path / "daily"
    daily.mkdir()
    (daily / "2026-04-04.md").write_text(
        "## 08:00 [text]\nSession summary: проверка проекта\n"
        "## 08:01 [text]\n<!-- d-brain:reflect:start -->\nотчёт\n"
        "## 08:02 [text]\nНедельный дайджест: [[summaries/2026-W14-summary.md]]\n"
        "## 08:03 [system]\nотчёт\n"
        "## 08:04 [d-brain]\nобзор\n"
        "## 08:05 [text]\nНедельный дайджест: обсудить итоги\n"
        "## 08:06 [forward from: Alex]\nSession summary: проект\n"
        "## 08:07 [plaud]\nзапись встречи\n",
        encoding="utf-8",
    )
    assert dashboard._daily_counts(tmp_path, "2026-04-04") == (3, 0)
    assert dashboard.attention_dates(tmp_path, "2026-04-05")["daily"] == [
        ("2026-04-04", 3)
    ]
