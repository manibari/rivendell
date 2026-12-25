"""Title relevance and open-ticket selection helpers for the Gate."""

from __future__ import annotations

from datetime import datetime
from datetime import timezone
import re
from typing import Callable

MAX_OTHER_TICKETS = 60
TICKET_PREFIX_RE = re.compile(r"^[A-Z][A-Z0-9]*-\d+(?=$|[^A-Za-z0-9-])")
ASCII_WORD_RE = re.compile(r"[a-z0-9]+")
CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")


def parse_iso(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def title_tokens(title: str | None) -> set[str]:
    cleaned = TICKET_PREFIX_RE.sub("", title or "")
    tokens = set(ASCII_WORD_RE.findall(cleaned.lower()))
    for run in CJK_RUN_RE.findall(cleaned):
        for idx in range(len(run) - 1):
            tokens.add(run[idx : idx + 2])
    return tokens


def newest_sort_key(issue: dict) -> tuple[float, int]:
    created = parse_iso(issue.get("created_at"))
    timestamp = created.timestamp() if created is not None else 0.0
    try:
        number = int(issue.get("number") or 0)
    except (TypeError, ValueError):
        number = 0
    return (timestamp, number)


def _other_candidates(issue: dict, open_issues: list[dict]) -> list[dict]:
    target_number = issue.get("number")
    return [
        other
        for other in open_issues
        if other is not issue and (target_number is None or other.get("number") != target_number)
    ]


def select_other_tickets(
    issue: dict, open_issues: list[dict], limit: int = MAX_OTHER_TICKETS
) -> list[dict]:
    candidates = _other_candidates(issue, open_issues)
    if limit <= 0 or not candidates:
        return []
    target_tokens = title_tokens(issue.get("title"))

    def rank_key(other: dict) -> tuple[int, float, int]:
        overlap = len(target_tokens & title_tokens(other.get("title"))) if target_tokens else 0
        timestamp, number = newest_sort_key(other)
        return (overlap, timestamp, number)

    return sorted(candidates, key=rank_key, reverse=True)[:limit]


def format_other_tickets_section(
    issue: dict,
    open_issues: list[dict],
    ticket_id_fn: Callable[[dict], str],
    limit: int = MAX_OTHER_TICKETS,
) -> tuple[str | None, str]:
    candidates = _other_candidates(issue, open_issues)
    selected = select_other_tickets(issue, candidates, limit=limit)
    note = (
        f"Showing {len(selected)} of {len(candidates)} other open tickets:"
        if len(selected) < len(candidates)
        else None
    )
    lines = [f"- {ticket_id_fn(other)}: {other.get('title') or ''}" for other in selected]
    return note, ("\n".join(lines) if lines else "(none)")
