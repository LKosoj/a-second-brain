"""Runtime-owned status markers for daily entries."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass

ENTRY_STATUS_ALREADY_PROCESSED = "already_processed"
# Anchored to one single line, like every other reader of the runtime's own
# markup: format_entry_status_comments always writes one comment per line,
# while a forged one arrives inside someone else's forwarded text, where
# storage.append_to_daily has indented it by a space
# (escape_embedded_runtime_markup). Without the anchor that one space would
# not defuse anything, since this pattern is used with findall. The inner
# gaps are "[ \t]", not "\s": "\s" spans newlines, so a marker split across
# two lines ("<!--\nd-brain:entry-status: ... -->") still matched here while
# neither of its lines matched the line-by-line escaping. The trailing
# "\r?" keeps CRLF daily files readable, since MULTILINE "$" stops before
# the "\n" but not before the "\r".
ENTRY_STATUS_RE = re.compile(
    r"^<!--[ \t]*d-brain:entry-status:[ \t]*([a-z][a-z0-9_-]*)[ \t]*-->[ \t]*\r?$",
    re.MULTILINE,
)
DAILY_ENTRY_RE = re.compile(
    r"^##\s+(?P<time>\d{2}:\d{2})\s+(?P<type>\[[^\]]+\])\s*$",
    re.MULTILINE,
)
ENTRY_STATUS_VALUE_RE = re.compile(r"^[a-z][a-z0-9_-]*$")


@dataclass(frozen=True, slots=True)
class DailyEntryStatus:
    """Runtime metadata extracted from one raw daily entry block."""

    time: str
    entry_type: str
    statuses: tuple[str, ...]


def is_service_entry(entry_type: str, body: str) -> bool:
    """Recognize runtime entries, including reports stored as text in old diaries."""
    if entry_type in {"d-brain", "scheduled", "execute", "system"}:
        return True
    return entry_type == "text" and body.lstrip().startswith((
        "Session summary:",
        "<!-- d-brain:reflect:start -->",
        "Недельный дайджест: [[summaries/",
        "Weekly Digest: [[summaries/",
        "Месячный обзор: [[summaries/",
        "Monthly Review: [[summaries/",
        "Годовой обзор: [[summaries/",
        "Yearly Review: [[summaries/",
        "Weekly Goals Rollover: [[goals/",
        "Переключение недельного фокуса: [[goals/",
        "Weekly system reflection: [[thoughts/reflections/",
        "Системная рефлексия: [[thoughts/reflections/",
        "Weekly system reflection: no new system signals.",
        "Weekly system reflection: unresolved observations were kept",
        "Системная рефлексия: новых системных сигналов нет.",
        "Системная рефлексия: нерешённые наблюдения оставлены на следующий проход.",
    ))


def normalize_entry_type(value: str) -> str:
    """Normalize one entry type marker for matching."""

    stripped = value.strip()
    if stripped.startswith("[") and stripped.endswith("]"):
        return stripped[1:-1].strip()
    return stripped


def normalize_entry_statuses(statuses: Iterable[str]) -> list[str]:
    """Normalize, validate, and deduplicate entry statuses while preserving order."""

    normalized: list[str] = []
    seen: set[str] = set()
    for raw_status in statuses:
        status = str(raw_status or "").strip().lower()
        if not status or not ENTRY_STATUS_VALUE_RE.fullmatch(status):
            continue
        if status in seen:
            continue
        normalized.append(status)
        seen.add(status)
    return normalized


def format_entry_status_comments(statuses: Iterable[str]) -> str:
    """Render entry statuses as runtime-owned HTML comments."""

    normalized = normalize_entry_statuses(statuses)
    return "\n".join(
        f"<!-- d-brain:entry-status: {status} -->" for status in normalized
    )


def _normalize_newlines(text: str) -> str:
    """Make every line ending a "\\n", the only one MULTILINE "^" reacts to.

    Both patterns here are anchored, and Python anchors them on "\\n" alone --
    a daily file written with bare "\\r" line endings (frontmatter._detect_newline
    keeps that variant alive) would otherwise read as one single line, hiding
    every entry and every status in it. Callers normally arrive via
    Path.read_text, which already does this; doing it here too means the
    anchors do not silently depend on how the caller opened the file.
    """

    return text.replace("\r\n", "\n").replace("\r", "\n")


def extract_entry_statuses(text: str) -> list[str]:
    """Extract all entry statuses from one markdown block."""

    return normalize_entry_statuses(ENTRY_STATUS_RE.findall(_normalize_newlines(text)))


def entry_spans(content: str) -> list[tuple[re.Match[str], int]]:
    """Entry headings of ``content`` with the end offset of each entry.

    An entry runs from its heading to the next heading (or the end of the
    text). Offsets index ``content`` as given, no newline normalization.
    """

    matches = list(DAILY_ENTRY_RE.finditer(content))
    ends = [m.start() for m in matches[1:]] + [len(content)]
    return list(zip(matches, ends[: len(matches)], strict=True))


def parse_daily_entry_statuses(
    content: str, *, exclude_service: bool = False
) -> list[DailyEntryStatus]:
    """Parse raw daily markdown and return statuses for each entry in order."""

    content = _normalize_newlines(content)
    parsed: list[DailyEntryStatus] = []
    for match, block_end in entry_spans(content):
        entry_type = normalize_entry_type(match.group("type"))
        block = content[match.end() : block_end]
        if exclude_service and is_service_entry(entry_type, block):
            continue
        parsed.append(
            DailyEntryStatus(
                time=match.group("time"),
                entry_type=entry_type,
                statuses=tuple(extract_entry_statuses(block)),
            )
        )
    return parsed


def entry_block_digest(block: str) -> str:
    """Fingerprint one entry's body, ignoring runtime status markers.

    The heading is not part of the block passed in, and marker lines are
    dropped, so adding ``already_processed`` never changes the digest and
    marking stays idempotent. Whitespace is collapsed so line endings and
    indentation do not matter.
    """

    text = ENTRY_STATUS_RE.sub("", _normalize_newlines(block))
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()[:16]


def daily_entry_digests(content: str) -> list[str]:
    """Return one body digest per entry, in ``parse_daily_entry_statuses`` order."""

    content = _normalize_newlines(content)
    return [
        entry_block_digest(content[match.end() : block_end])
        for match, block_end in entry_spans(content)
    ]
