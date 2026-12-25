"""Build a read-only org view for one project from local records and GitHub issues."""
from __future__ import annotations

from datetime import datetime, timezone
from collections import Counter
from pathlib import Path
import time
from typing import Any

from .github import load_issues, load_latest_release
from .sources import (
    DEFAULT_LABELS,
    load_code_runs,
    load_court,
    load_runner,
    minutes_since,
)

STATIONS = ("draft", "gate", "assign", "dev", "qa", "merge", "censor", "release")
STATUS_ORDER = ("release", "review", "merge", "returned", "qa", "in_progress", "queued")
STOCK_PAGE_SIZE = 50


def _find_team_by_dev(teams: list[dict[str, Any]], executor: str) -> dict[str, Any] | None:
    for team in teams:
        if team["dev"]["executor"] == executor:
            return team
    return None


def _find_team_by_labels(teams: list[dict[str, Any]], labels: list[str]) -> dict[str, Any] | None:
    for label in labels:
        if not label.startswith("team:"):
            continue
        raw = label[5:].strip()
        if not raw:
            continue
        raw_lower = raw.lower()
        for team in teams:
            if team["id"].lower() == raw_lower:
                return team
        if raw.isdigit():
            prefixed = f"team-{raw}"
            for team in teams:
                if team["id"].lower() == prefixed:
                    return team
            index = int(raw)
            if 1 <= index <= len(teams):
                return teams[index - 1]
    return None


def _classify_runs(
    ticket_runs: list[dict[str, Any]], teams: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]], bool]:
    team: dict[str, Any] | None = None
    writer_runs: list[dict[str, Any]] = []
    qa_runs: list[dict[str, Any]] = []
    last_writer_finished = False
    for run in ticket_runs:
        if team is not None and last_writer_finished and run["executor"] == team["qa"]["executor"]:
            qa_runs.append(run)
            continue
        writer_runs.append(run)
        qa_runs = []
        team = _find_team_by_dev(teams, run["executor"])
        last_writer_finished = bool(run["finished"])
    return team, writer_runs, qa_runs, last_writer_finished


def _pick_censor(censors: list[dict[str, str]], last_writer_executor: str | None) -> dict[str, str] | None:
    for censor in censors:
        if censor["executor"] != last_writer_executor:
            return censor
    return None


def _pick_live_qa_run(
    live_qa_runs: list[dict[str, Any]],
    ticket_runs: list[dict[str, Any]],
    team: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if live_qa_runs:
        return live_qa_runs[-1]
    if team is None:
        return None
    qa_executor = team["qa"]["executor"]
    matched = [run for run in ticket_runs if run["live"] and run["executor"] == qa_executor]
    return matched[-1] if matched else None


def _attach_session(
    person: dict[str, Any] | None,
    run: dict[str, Any],
    issue_id: str,
    now_ts: float,
    session_ts: dict[str, float],
) -> tuple[int | None, str | None, str | None]:
    minutes = minutes_since(run["started_at"], now_ts)
    session_id = run["session_id"]
    model = run["model"]
    if person is not None:
        run_ts = run["started_ts"] if run["started_ts"] is not None else -1.0
        if person["session"] is None or run_ts >= session_ts.get(person["id"], -2.0):
            session_ts[person["id"]] = run_ts
            person["session"] = {
                "ticket": issue_id,
                "session_id": session_id,
                "model": model,
                "started_at": run["started_at"],
                "minutes": minutes,
                "state": "working",
            }
    return minutes, session_id, model


def _build_stock(
    stock_cards: list[dict[str, Any]],
    module_counts: Counter[str],
    no_session: int,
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
) -> dict[str, Any]:
    project_path = Path(project_dir).expanduser().resolve()
    home_path = Path(home).expanduser().resolve() if home is not None else Path.home().resolve()
    home_str = str(home_path)
    now_ts = time.time() if now is None else (now.timestamp() if isinstance(now, datetime) else float(now))
    read_at = datetime.fromtimestamp(now_ts, timezone.utc).isoformat()

    court, court_status = load_court(project_path)
    project_name = court["project"] if court else project_path.name
    repo = court["repo"] if court else ""
    label_map = court["labels"] if court else dict(DEFAULT_LABELS)
    passed_label = court["passed_label"] if court else "gate:passed"
    returned_label = court["returned_label"] if court else "gate:returned"
    censors = court["censors"] if court else []

    issues, issues_status = load_issues(repo)
    version, release_status = load_latest_release(repo)
    runs_by_ticket, runs_status = load_code_runs(project_path, home_path, home_str)
    runner_current, runner_status = load_runner(repo, home_path, home_str)

    teams = [
        {
            "id": entry["id"],
            "name": entry["name"],
            "dev": {**entry["dev"], "cards": [], "session": None},
            "qa": {**entry["qa"], "cards": [], "session": None},
        }
        for entry in (court["teams"] if court else [])
    ]
    person_session_ts: dict[str, float] = {}
    cards: list[dict[str, Any]] = []
    stock_cards: list[dict[str, Any]] = []
    stock_modules: Counter[str] = Counter()
    stock_no_session = 0
    needs_owner: list[str] = []
    conflicts: list[str] = []

    for issue in issues:
        label_set = set(issue["labels"])
        matched_statuses = [key for key in STATUS_ORDER if label_map[key] in label_set]
        has_status_label = bool(matched_statuses)
        if len(matched_statuses) >= 2:
            conflicts.append(issue["id"])

        label_team = _find_team_by_labels(teams, issue["labels"])
        ticket_runs = runs_by_ticket.get(issue["id"], [])
        run_team, writer_runs, qa_runs, last_writer_finished = _classify_runs(ticket_runs, teams)
        last_writer = writer_runs[-1] if writer_runs else None
        live_writer_runs = [run for run in writer_runs if run["live"]]
        live_qa_runs = [run for run in qa_runs if run["live"]]
        finished_writer_count = sum(1 for run in writer_runs if run["finished"])

        station = "stock"
        state = "open"
        card_team: str | None = None
        card_person: str | None = None
        minutes: int | None = None
        session_id: str | None = None
        model: str | None = None

        def _bind_dev_live(active_run: dict[str, Any]) -> None:
            nonlocal card_team, card_person, minutes, session_id, model
            active_team = label_team or _find_team_by_dev(teams, active_run["executor"])
            target_dev = active_team["dev"] if active_team is not None else None
            minutes, session_id, model = _attach_session(
                target_dev, active_run, issue["id"], now_ts, person_session_ts,
            )
            if active_team is not None:
                card_team = active_team["id"]
                card_person = active_team["dev"]["id"]
                active_team["dev"]["cards"].append(issue["id"])

        def _bind_qa(resolved_team: dict[str, Any] | None) -> None:
            nonlocal card_team, card_person, minutes, session_id, model
            if resolved_team is None:
                return
            card_team = resolved_team["id"]
            card_person = resolved_team["qa"]["id"]
            resolved_team["qa"]["cards"].append(issue["id"])
            live_qa = _pick_live_qa_run(live_qa_runs, ticket_runs, resolved_team)
            if live_qa is not None:
                minutes, session_id, model = _attach_session(
                    resolved_team["qa"], live_qa, issue["id"], now_ts, person_session_ts,
                )

        if not has_status_label and ("owner:decide" in label_set or returned_label in label_set):
            station = "draft"
            state = "waiting-owner" if "owner:decide" in label_set else "returned"
            card_team = label_team["id"] if label_team is not None else None
        elif label_map["release"] in label_set:
            station = "release"
            state = "waiting-live"
            card_team = label_team["id"] if label_team is not None else None
        elif label_map["review"] in label_set:
            station = "censor"
            card_team = label_team["id"] if label_team is not None else None
            last_executor = (
                last_writer["executor"]
                if last_writer is not None
                else (label_team["dev"]["executor"] if label_team is not None else None)
            )
            censor = _pick_censor(censors, last_executor)
            if censor is not None:
                state = "waiting-acceptance"
                card_person = censor["id"]
            else:
                state = "no-censor"
        elif label_map["merge"] in label_set:
            station = "merge"
            state = "merging"
            card_team = label_team["id"] if label_team is not None else None
        elif label_map["returned"] in label_set:
            station = "qa"
            state = "returned"
            _bind_qa(label_team or run_team)
        elif label_map["qa"] in label_set:
            station = "qa"
            state = "in-review"
            _bind_qa(label_team or run_team)
        elif label_map["in_progress"] in label_set:
            if live_writer_runs:
                station = "dev"
                state = "working"
                _bind_dev_live(live_writer_runs[-1])
            elif runner_current and runner_current["ticket"] == issue["id"]:
                station = "dev"
                state = "working"
                minutes = minutes_since(runner_current["started_at"], now_ts)
                session_id = runner_current["session_id"]
                if label_team is not None:
                    card_team = label_team["id"]
                    card_person = label_team["dev"]["id"]
                    label_team["dev"]["cards"].append(issue["id"])
            elif last_writer is not None and not last_writer["finished"] and not last_writer["live"]:
                station = "dev"
                state = "stalled"
                minutes = minutes_since(last_writer["started_at"], now_ts)
                session_id = last_writer["session_id"]
                model = last_writer["model"]
                resolved_team = label_team or run_team
                if resolved_team is not None:
                    card_team = resolved_team["id"]
                    card_person = resolved_team["dev"]["id"]
                    resolved_team["dev"]["cards"].append(issue["id"])
            elif last_writer_finished:
                station = "qa"
                state = "in-review"
                _bind_qa(label_team or run_team)
            else:
                station = "stock"
                state = "no-session"
                card_team = label_team["id"] if label_team is not None else None
        elif label_map["queued"] in label_set:
            station = "dev"
            state = "queued"
            resolved_team = label_team or run_team
            if resolved_team is not None:
                card_team = resolved_team["id"]
                card_person = resolved_team["dev"]["id"]
                resolved_team["dev"]["cards"].append(issue["id"])
        elif live_writer_runs:
            station = "dev"
            state = "working"
            _bind_dev_live(live_writer_runs[-1])
        elif passed_label in label_set:
            station = "assign"
            state = "waiting-team"
            card_team = label_team["id"] if label_team is not None else None
        else:
            station = "stock"
            state = "open"
            card_team = label_team["id"] if label_team is not None else None

        round_number = (
            finished_writer_count + 1
            if (station == "dev" and state == "working")
            else max(1, finished_writer_count)
        )
        waits_for_owner = ("owner:decide" in label_set) or (state in ("stalled", "no-censor"))
        if waits_for_owner:
            needs_owner.append(issue["id"])

        card = {
            "id": issue["id"],
            "number": issue["number"],
            "title": issue["title"],
            "zh": issue["zh"],
            "url": issue["url"],
            "station": station,
            "team": card_team,
            "person": card_person,
            "state": state,
            "minutes": minutes,
            "session_id": session_id,
            "model": model,
            "round": round_number,
            "waits_for_owner": waits_for_owner,
        }
        if station == "stock":
            stock_cards.append(card)
            stock_modules[issue["module"]] += 1
            if state == "no-session":
                stock_no_session += 1
        else:
            cards.append(card)

    return {
        "project": project_name,
        "repo": repo,
        "read_at": read_at,
        "version": version,
        "sources": {
            "court": court_status,
            "issues": issues_status,
            "release": release_status,
            "code_runs": runs_status,
            "runner": runner_status,
        },
        "needs_owner": needs_owner,
        "conflicts": conflicts,
        "teams": teams,
        "cards": cards,
        "stock": _build_stock(stock_cards, stock_modules, stock_no_session, stock_limit),
    }
