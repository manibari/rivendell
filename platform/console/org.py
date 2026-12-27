"""Build a read-only org view for one project from local records and GitHub issues."""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import time
from typing import Any

from .card_facts import build_facts, load_court
from .cards_source import read_cards
from .closed import read_closed, join_history
from .git_facts import read_git, read_main_version
from .github import load_issues, load_latest_release
from .sources import (
    clean_court_text,
    load_code_runs,
    make_err,
    load_runner,
    optional_stat,
    minutes_since,
)
from .weekly import weekly
from .stations import DEFAULT_STATIONS, place_card

STOCK_PAGE_SIZE = 50


def _build_stock(
    stock_cards: list[dict[str, Any]],
    module_counts: Counter[str],
    no_session: int,
    live_no_label: int,
    stock_limit: int | None,
) -> dict[str, Any]:
    by_module = [
        {"module": mod, "count": count}
        for mod, count in sorted(module_counts.items(), key=lambda item: (-item[1], item[0]))
    ]
    items = list(stock_cards) if stock_limit is None else stock_cards[:stock_limit]
    next_offset = len(items) if (stock_limit is not None and len(stock_cards) > len(items)) else None
    return {
        "total": len(stock_cards),
        "no_session": no_session,
        "live_no_label": live_no_label,
        "by_module": by_module,
        "items": items,
        "next": next_offset,
    }


def build_org(
    project_dir: Path | str,
    *,
    home: Path | str | None = None,
    now: float | datetime | None = None,
    stock_limit: int | None = STOCK_PAGE_SIZE,
    include_gates: bool | None = None,
) -> dict[str, Any]:
    project_path = Path(project_dir).expanduser().resolve()
    home_path = Path(home).expanduser().resolve() if home is not None else Path.home().resolve()
    home_str = str(home_path)
    now_ts = time.time() if now is None else (now.timestamp() if isinstance(now, datetime) else float(now))
    read_at = datetime.fromtimestamp(now_ts, timezone.utc).isoformat()

    court, court_status = load_court(project_path, home_str)
    project_name = court["project"] if court else clean_court_text(project_path.name, home_str)
    repo = court["repo"] if court else ""
    station_map = court["stations"] if court else dict(DEFAULT_STATIONS)
    censors = court["censors"] if court else []

    # Keep the legacy station view for callers with no local checkout.
    if include_gates is None:
        try:
            checkout = optional_stat(project_path / ".git") is not None
        except OSError:
            # Let read_git report the source error.
            checkout = True
        include_gates = checkout or bool(court and (
            court["record_forms"] or court["hold_label"] or court["records"] != [15, 18]))
    extra_sources = {}
    stats = {}
    closed = None
    with ThreadPoolExecutor(4) as pool:
        if include_gates and court:
            finished = pool.submit(read_closed, repo, now_ts, court["record_forms"])
            summary = pool.submit(weekly, repo, now_ts)
            graph = pool.submit(read_cards, repo, court["record_forms"])
            git = pool.submit(read_git, project_path, now_ts)
        issues, issues_status = load_issues(repo)
        version, release_status = load_latest_release(repo)
        runs_by_ticket, runs_status = load_code_runs(project_path, home_path, home_str)
        runner_current, runner_status = load_runner(repo, home_path, home_str)

        if include_gates and court:
            stats, summary_sources = summary.result()
            extra_sources.update(summary_sources)
            snapshot, extra_sources["cards"] = graph.result()
            local, git_sources = git.result()
            closed, extra_sources["closed"] = finished.result()
            stats["main_version"] = read_main_version(project_path, git_sources)
            extra_sources.update(git_sources)
            if snapshot and set(snapshot[0]) != {i["number"] for i in issues}:
                snapshot = None
                extra_sources["cards"] = make_err("讀取期間票的清單有變動")
        elif include_gates:
            extra_sources = dict.fromkeys(("closed", "cards", "git", "worktrees"), court_status)

    teams = [
        {
            "id": entry["id"],
            "name": entry["name"],
            "dev": {**entry["dev"], "cards": [], "session": None},
            "qa": {**entry["qa"], "cards": [], "session": None},
        }
        for entry in (court["teams"] if court else [])
    ]

    focus_issues: list[dict[str, Any]] = []
    non_focus_issues: list[dict[str, Any]] = []
    for issue in issues:
        if issue.get("is_daily_focus"):
            focus_issues.append(issue)
            continue
        non_focus_issues.append(issue)

    sorted_focus = sorted(
        focus_issues,
        key=lambda item: int(item.get("number") or 0),
        reverse=True,
    )
    daily_focus = (
        {"number": sorted_focus[0]["number"], "url": sorted_focus[0]["url"]}
        if sorted_focus
        else None
    )
    daily_focus_extra = [
        {"number": item["number"], "url": item["url"]}
        for item in sorted_focus[1:]
    ]

    id_counts = Counter(issue["id"] for issue in non_focus_issues)
    duplicate_ids = {ticket_id for ticket_id, count in id_counts.items() if count >= 2}
    duplicates = [
        {"id": issue["id"], "number": issue["number"]}
        for issue in non_focus_issues
        if issue["id"] in duplicate_ids
    ]

    plans: list[dict[str, Any]] = []
    card_issues: list[dict[str, Any]] = []
    for issue in non_focus_issues:
        if int(issue.get("sub_issues_total") or 0) > 0:
            plans.append({
                "id": issue["id"],
                "number": issue["number"],
                "title": issue["title"],
                "zh": issue["zh"],
                "url": issue["url"],
                "done": int(issue.get("sub_issues_done") or 0),
                "total": int(issue.get("sub_issues_total") or 0),
            })
            continue
        card_issues.append(issue)

    if closed:
        join_history(closed, local[0], id_counts)

    details = {}
    if include_gates and court:
        try:
            details = build_facts(card_issues, snapshot, local, court, runs_by_ticket,
                                  runner_current, home_path, duplicate_ids, now_ts)
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            extra_sources["activity"] = make_err("無法完整讀取工作階段")
            details = build_facts(card_issues, snapshot, local, court, {}, None,
                                  home_path, duplicate_ids, now_ts)

    person_session_ts: dict[str, float] = {}
    cards: list[dict[str, Any]] = []
    stock_cards: list[dict[str, Any]] = []
    stock_modules: Counter[str] = Counter()
    stock_no_session = 0
    stock_live_no_label = 0
    needs_owner: list[str] = []
    conflicts: list[str] = []

    for issue in card_issues:
        is_duplicate = issue["id"] in duplicate_ids
        ticket_runs = [] if is_duplicate else runs_by_ticket.get(issue["id"], [])
        active_runner = None if is_duplicate else runner_current
        card, is_conflict = place_card(
            issue,
            station_map,
            teams,
            censors,
            ticket_runs,
            active_runner,
            now_ts,
            person_session_ts,
            minutes_since,
        )
        if issue["number"] in details:
            fields = details[issue["number"]]
            card.update(fields, round=card["round"], round19=fields["round"])
        if is_conflict:
            conflicts.append(issue["id"])
        if card["waits_for_owner"]:
            needs_owner.append(issue["id"])

        if card["station"] == "stock":
            stock_cards.append(card)
            stock_modules[issue["module"]] += 1
            if card["state"] == "no-session":
                stock_no_session += 1
            elif card["state"] == "working-no-label":
                stock_live_no_label += 1
        else:
            cards.append(card)

    return {
        "project": project_name,
        "repo": clean_court_text(repo, home_str),
        "read_at": read_at,
        "version": version,
        **stats,
        **({"closed": closed} if include_gates else {}),
        "sources": {
            "court": court_status,
            "issues": issues_status,
            "release": release_status,
            "code_runs": runs_status,
            "runner": runner_status,
            **extra_sources,
        },
        "needs_owner": needs_owner,
        "conflicts": conflicts,
        "duplicates": duplicates,
        "plans": plans,
        "daily_focus": daily_focus,
        "daily_focus_extra": daily_focus_extra,
        "teams": teams,
        "cards": cards,
        "stock": _build_stock(
            stock_cards, stock_modules, stock_no_session, stock_live_no_label, stock_limit,
        ),
    }
