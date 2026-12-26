"""Station label mapping and GitHub-truth card placement rules."""
from __future__ import annotations

import hashlib
from typing import Any

STATIONS = ("draft", "gate", "assign", "dev", "qa", "merge", "censor", "release")

DEFAULT_STATIONS: dict[str, str] = {
    "gate": "gate:waiting",
    "returned-to-drafter": "gate:returned",
    "assign": "gate:passed",
    "queued": "status:queued",
    "work": "status:in-progress",
    "check": "status:qa",
    "returned": "status:returned",
    "passed": "status:passed",
    "merge": "status:merge",
    "censor": "status:review",
    "release": "status:release",
}

# Later stations come first so conflict resolution picks the later station.
STATION_KEY_ORDER = (
    "release",
    "censor",
    "merge",
    "passed",
    "returned",
    "check",
    "work",
    "queued",
    "assign",
    "returned-to-drafter",
    "gate",
)


def label_key(label: str) -> str:
    """Return a key that is different for each label and does not show it. Two masked labels can have the same text."""
    return hashlib.sha256(label.encode("utf-8", "surrogatepass")).hexdigest()


def parse_stations_map(
    raw_court: dict[str, Any],
    mask_fn: Any = lambda text: text,
) -> tuple[dict[str, str] | None, str]:
    if "labels" in raw_court:
        return None, "court.json 不支援舊版 labels，請改用 stations"
    merged = dict(DEFAULT_STATIONS)
    raw_stations = raw_court.get("stations")
    if raw_stations is not None:
        if not isinstance(raw_stations, dict):
            return None, "court.json 的 stations 格式錯誤"
        for key, value in raw_stations.items():
            if key not in DEFAULT_STATIONS:
                return None, f"court.json 的 stations 包含未知的鍵：{mask_fn(str(key))}"
            if not isinstance(value, str) or not value.strip():
                return None, f"court.json 的 stations.{key} 必須是非空文字"
            merged[key] = value.strip()

    seen_labels: dict[str, str] = {}
    for key, label in merged.items():
        if label in seen_labels:
            return None, f"court.json 的 stations.{key} 與 stations.{seen_labels[label]} 重複使用標籤：{mask_fn(label)}"
        seen_labels[label] = key

    gate_cfg = raw_court.get("gate")
    if gate_cfg is not None and not isinstance(gate_cfg, dict):
        return None, "court.json 的 gate 格式錯誤"
    if isinstance(gate_cfg, dict):
        for gate_key, station_key in (("passed_label", "assign"), ("returned_label", "returned-to-drafter")):
            if gate_key in gate_cfg and gate_cfg[gate_key] is not None:
                gate_value = gate_cfg[gate_key]
                if not isinstance(gate_value, str) or not gate_value.strip():
                    return None, f"court.json 的 gate.{gate_key} 必須是非空文字"
                if gate_value.strip() != merged[station_key]:
                    return None, f"court.json 的 gate.{gate_key} 與 stations.{station_key} 不一致"
    return merged, ""  # original names, only for label_key; no route returns them


def find_team_by_dev(teams: list[dict[str, Any]], executor: str) -> dict[str, Any] | None:
    for team in teams:
        if team["dev"]["executor"] == executor:
            return team
    return None


def find_team_by_labels(teams: list[dict[str, Any]], labels: list[str]) -> dict[str, Any] | None:
    for label in labels:
        if not label.startswith("team:") or "***" in label:  # a masked name does not say which team
            continue
        raw = label[5:].strip()
        if not raw:
            continue
        raw_lower = raw.lower()
        for team in teams:
            if team["id"].lower() == raw_lower:
                return team
        if raw.isdecimal():
            prefixed = f"team-{raw}"
            for team in teams:
                if team["id"].lower() == prefixed:
                    return team
            index = int(raw)
            if 1 <= index <= len(teams):
                return teams[index - 1]
    return None


def classify_runs(
    ticket_runs: list[dict[str, Any]], teams: list[dict[str, Any]], label_team: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]], bool]:
    """Split the runs into writer runs and QA runs. The team of the label decides; without it, the last writer does."""
    team: dict[str, Any] | None = None
    writer_runs: list[dict[str, Any]] = []
    qa_runs: list[dict[str, Any]] = []
    last_writer_finished = False
    for run in ticket_runs:
        checker = label_team or team
        if checker is not None and last_writer_finished and run["executor"] == checker["qa"]["executor"]:
            qa_runs.append(run)
            continue
        writer_runs.append(run)
        qa_runs = []
        team = find_team_by_dev(teams, run["executor"])
        last_writer_finished = bool(run["finished"])
    return team, writer_runs, qa_runs, last_writer_finished


def pick_censor(censors: list[dict[str, str]], last_writer_executor: str | None) -> dict[str, str] | None:
    for censor in censors:
        if censor["executor"] != last_writer_executor:
            return censor
    return None


def pick_live_qa_run(
    live_qa_runs: list[dict[str, Any]],
    ticket_runs: list[dict[str, Any]],
    team: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if team is None:
        return None
    # The label can name another team than the last writer. A run of another executor is not the work of this QA.
    qa_executor = team["qa"]["executor"]
    matched = [run for run in live_qa_runs or ticket_runs if run["live"] and run["executor"] == qa_executor]
    return matched[-1] if matched else None


def attach_session(
    person: dict[str, Any] | None,
    run: dict[str, Any],
    issue_id: str,
    now_ts: float,
    session_ts: dict[str, float],
    minutes_fn: Any,
) -> tuple[int | None, str | None, str | None, str | None]:
    minutes = minutes_fn(run["started_at"], now_ts)
    session_id = run["session_id"]
    started_by = run["started_by"]
    model = run["model"]
    if person is not None:
        run_ts = run["started_ts"] if run["started_ts"] is not None else -1.0
        if person["session"] is None or run_ts >= session_ts.get(person["id"], -2.0):
            session_ts[person["id"]] = run_ts
            person["session"] = {
                "ticket": issue_id,
                "session_id": session_id,
                "started_by": started_by,
                "model": model,
                "started_at": run["started_at"],
                "minutes": minutes,
                "state": "working",
            }
    return minutes, session_id, started_by, model


def place_card(
    issue: dict[str, Any],
    station_map: dict[str, str],
    teams: list[dict[str, Any]],
    censors: list[dict[str, str]],
    ticket_runs: list[dict[str, Any]],
    runner_current: dict[str, Any] | None,
    now_ts: float,
    person_session_ts: dict[str, float],
    minutes_fn: Any,
) -> tuple[dict[str, Any], bool]:
    label_set = set(issue["label_keys"])
    matched_keys = [key for key in STATION_KEY_ORDER if label_key(station_map[key]) in label_set]
    is_conflict = len(matched_keys) >= 2
    winning_key = matched_keys[0] if matched_keys else None
    has_owner_flag = label_key("owner:decide") in label_set

    label_team = find_team_by_labels(teams, issue["labels"])
    run_team, writer_runs, qa_runs, last_writer_finished = classify_runs(ticket_runs, teams, label_team)
    last_writer = writer_runs[-1] if writer_runs else None
    live_writer_runs = [run for run in writer_runs if run["live"]]
    live_qa_runs = [run for run in qa_runs if run["live"]]
    any_live_runs = [run for run in ticket_runs if run["live"]]
    finished_writer_count = sum(1 for run in writer_runs if run["finished"])
    runner_matches = bool(
        runner_current
        and runner_current.get("ticket") == issue["id"]
        and runner_current.get("session_id")
        and runner_current.get("live")
    )

    station = "stock"
    state = "open"
    card_team: str | None = label_team["id"] if label_team is not None else None
    card_person: str | None = None
    minutes: int | None = None
    session_id: str | None = None
    started_by: str | None = None
    model: str | None = None

    def _bind_dev_live(active_run: dict[str, Any]) -> None:
        nonlocal card_team, card_person, minutes, session_id, started_by, model
        active_team = label_team or find_team_by_dev(teams, active_run["executor"])
        # The card shows the run that works. The person gets it only when the run has the executor of that person.
        same = active_team is not None and active_team["dev"]["executor"] == active_run["executor"]
        target_dev = active_team["dev"] if same else None
        minutes, session_id, started_by, model = attach_session(
            target_dev, active_run, issue["id"], now_ts, person_session_ts, minutes_fn,
        )
        if active_team is not None:
            card_team = active_team["id"]
            card_person = active_team["dev"]["id"]
            active_team["dev"]["cards"].append(issue["id"])

    def _bind_dev_static(resolved_team: dict[str, Any] | None) -> None:
        nonlocal card_team, card_person
        if resolved_team is None:
            return
        card_team = resolved_team["id"]
        card_person = resolved_team["dev"]["id"]
        resolved_team["dev"]["cards"].append(issue["id"])

    def _bind_qa(resolved_team: dict[str, Any] | None) -> None:
        nonlocal card_team, card_person, minutes, session_id, started_by, model
        if resolved_team is None:
            return
        card_team = resolved_team["id"]
        card_person = resolved_team["qa"]["id"]
        resolved_team["qa"]["cards"].append(issue["id"])
        live_qa = pick_live_qa_run(live_qa_runs, ticket_runs, resolved_team)
        if live_qa is not None:
            minutes, session_id, started_by, model = attach_session(
                resolved_team["qa"], live_qa, issue["id"], now_ts, person_session_ts, minutes_fn,
            )

    if winning_key == "release":
        station, state = "release", "waiting-live"
    elif winning_key == "censor":
        station = "censor"
        last_executor = (
            last_writer["executor"]
            if last_writer is not None
            else (label_team["dev"]["executor"] if label_team is not None else None)
        )
        censor = pick_censor(censors, last_executor)
        if censor is not None:
            state, card_person = "waiting-acceptance", censor["id"]
        else:
            state = "no-censor"
    elif winning_key == "merge":
        station, state = "merge", "merging"
    elif winning_key == "passed":
        station, state = "qa", "passed"
        _bind_qa(label_team or run_team)
    elif winning_key == "returned":
        station, state = "qa", "returned"
        _bind_qa(label_team or run_team)
    elif winning_key == "check":
        station, state = "qa", "in-review"
        _bind_qa(label_team or run_team)
    elif winning_key == "work":
        if live_writer_runs:
            station, state = "dev", "working"
            # With more than one live writer, the developer of the label comes first.
            own = [run for run in live_writer_runs if label_team and run["executor"] == label_team["dev"]["executor"]]
            _bind_dev_live((own or live_writer_runs)[-1])
        elif runner_matches and runner_current is not None:
            station, state = "dev", "working"
            minutes = minutes_fn(runner_current["started_at"], now_ts)
            session_id = runner_current["session_id"]
            _bind_dev_static(label_team)
        elif last_writer is not None and not last_writer["finished"] and not last_writer["live"]:
            station, state = "dev", "stalled"
            minutes = minutes_fn(last_writer["started_at"], now_ts)
            session_id = last_writer["session_id"]
            started_by = last_writer["started_by"]
            model = last_writer["model"]
            _bind_dev_static(label_team or run_team)
        elif last_writer_finished and last_writer is not None:
            station, state = "dev", "finished"
            session_id = last_writer["session_id"]
            started_by = last_writer["started_by"]
            model = last_writer["model"]
            _bind_dev_static(label_team or run_team)
        elif has_owner_flag:
            station, state = "dev", "waiting-owner"
            _bind_dev_static(label_team or run_team)
        else:
            station, state = "stock", "no-session"
    elif winning_key == "queued":
        station, state = "dev", "queued"
        _bind_dev_static(label_team or run_team)
    elif winning_key == "assign":
        station, state = "assign", "waiting-team"
    elif winning_key == "returned-to-drafter":
        station, state = "draft", "returned"
    elif winning_key == "gate":
        station, state = "gate", "waiting-gate"
    elif has_owner_flag:
        station, state = "draft", "waiting-owner"
    elif any_live_runs:
        station, state = "stock", "working-no-label"
        active = any_live_runs[-1]
        minutes = minutes_fn(active["started_at"], now_ts)
        session_id = active["session_id"]
        started_by = active["started_by"]
        model = active["model"]
    elif runner_matches and runner_current is not None:
        station, state = "stock", "working-no-label"
        minutes = minutes_fn(runner_current["started_at"], now_ts)
        session_id = runner_current["session_id"]

    round_number = (
        finished_writer_count + 1
        if (station == "dev" and state == "working")
        else max(1, finished_writer_count)
    )
    waits_for_owner = has_owner_flag or (state in ("stalled", "no-censor"))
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
        "started_by": started_by,
        "model": model,
        "round": round_number,
        "waits_for_owner": waits_for_owner,
    }
    return card, is_conflict
