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
OWNER_DECISION_RE = re.compile(r"^(?:老闆決定|Owner decision)[：:]\s*\S", re.IGNORECASE)
OWNER_DECISION_HINT = "請回覆新留言，首行以「老闆決定：」或「Owner decision:」開頭並寫下決定內容。"
OWNER_DECISION_REQUIRED_MSG = (
    "需要老闆決定留言（首行以「老闆決定：」或「Owner decision:」開頭並附內容），不重審 / "
    "Owner decision comment required (first line starting with '老闆決定：' or 'Owner decision:' with text); "
    "not reviewed again"
)


def first_line(text: str | None) -> str:
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


def is_owner_decision_comment(comment: dict) -> bool:
    return bool(OWNER_DECISION_RE.match(first_line(comment.get("body"))))


def has_owner_decision(
    comments: list[dict],
    is_trusted_fn: Callable[[dict], bool],
    is_gate_comment_fn: Callable[[dict], bool],
) -> bool:
    gate_entries = [(idx, item) for idx, item in enumerate(comments) if is_gate_comment_fn(item)]
    if not gate_entries:
        return any(is_trusted_fn(comment) and is_owner_decision_comment(comment) for comment in comments)
    last_idx, last_gate = gate_entries[-1]
    last_gate_time = parse_iso(last_gate.get("created_at"))
    for idx, comment in enumerate(comments):
        if idx > last_idx and is_trusted_fn(comment) and is_owner_decision_comment(comment):
            comment_time = parse_iso(comment.get("created_at"))
            if last_gate_time is None or comment_time is None or comment_time >= last_gate_time:
                return True
    return False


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
