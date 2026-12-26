"""Read local records for the development console org model."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import sys
from typing import Any

from .stations import parse_stations_map

_MONITORING_DIR = str(Path(__file__).resolve().parents[1] / "monitoring")
if _MONITORING_DIR not in sys.path:
    sys.path.insert(0, _MONITORING_DIR)
from live.board import mask  # noqa: E402

OK = {"ok": True, "reason": ""}
UNCLASSIFIED_MODULE = "未分類"
EVENTS_MAX_LINES = 20
RETRY_EVENTS_RE = re.compile(r"^events\.retry(\d+)\.jsonl$")


def optional_stat(path: Path) -> os.stat_result | None:
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return None
    return path.stat() if stat.S_ISLNK(entry.st_mode) else entry


def make_err(reason: str) -> dict[str, Any]:
    return {"ok": False, "reason": str(mask(reason))}


def parse_iso_timestamp(value: Any) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).timestamp()


def minutes_since(started_at: Any, now_ts: float) -> int | None:
    started_ts = parse_iso_timestamp(started_at)
    return None if started_ts is None else max(0, int((now_ts - started_ts) // 60))


def clean_run_text(value: Any, home_str: str) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    cleaned = str(mask(value.strip()))
    return cleaned.replace(home_str, "~") if home_str and home_str in cleaned else cleaned


def clean_court_text(value: str, home_str: str = "") -> str:
    text = value.strip()
    if home_str and home_str in text:
        text = text.replace(home_str, "~")
    return str(mask(text))


def pid_alive(pid: Any) -> bool:
    try:
        numeric = int(pid)
        if numeric <= 0:
            return False
        os.kill(numeric, 0)
        return True
    except PermissionError:
        return True
    except (ValueError, TypeError, OverflowError, OSError):
        return False


def is_inside(worktree_raw: Any, project_path: Path) -> bool:
    if not isinstance(worktree_raw, str) or not worktree_raw.strip():
        return False
    try:
        return Path(worktree_raw).expanduser().resolve().is_relative_to(project_path)
    except (OSError, ValueError):
        return False


def extract_zh(body: Any) -> str:
    if not isinstance(body, str) or not body:
        return ""
    first_line = body.replace("\r\n", "\n").replace("\r", "\n").split("\n", 1)[0].strip()
    return first_line[3:].strip() if first_line.startswith("zh:") else ""


def extract_module(labels: list[str], body: Any) -> str:
    for label in labels:
        if label.startswith(("module:", "模組：")):
            value = re.split("[:：]", label, maxsplit=1)[1].strip()
            if value:
                return value
    if isinstance(body, str) and body:
        for raw_line in body.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            line = raw_line.strip()
            if not line:
                break
            if line.startswith("module:"):
                value = line[7:].strip()
                if value and value != "-":
                    return value
    return UNCLASSIFIED_MODULE


def parse_person(entry: Any, home_str: str = "") -> dict[str, str] | None:
    if not isinstance(entry, dict):
        return None
    fields = tuple(entry.get(key) for key in ("id", "name", "executor"))
    if not all(isinstance(field, str) and field.strip() for field in fields):
        return None
    person_id, name, executor = fields
    return {
        "id": clean_court_text(person_id, home_str),
        "name": clean_court_text(name, home_str),
        "executor": clean_court_text(executor, home_str).lower(),
    }


def load_court(project_path: Path, home_str: str = "") -> tuple[dict[str, Any] | None, dict[str, Any]]:
    court_path = project_path / ".sk" / "court.json"
    try:
        raw = json.loads(court_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, NotADirectoryError):
        return None, make_err("找不到 .sk/court.json")
    except ValueError:  # Bad JSON or bytes that are not UTF-8.
        return None, make_err("court.json 格式錯誤")
    except OSError:
        return None, make_err("無法讀取 .sk/court.json")
    if not isinstance(raw, dict):
        return None, make_err("court.json 格式錯誤")
    if "seats" in raw:
        return None, make_err("court.json 不支援舊版 seats，請改用 teams")
    repo = raw.get("repo")
    teams = raw.get("teams")
    if not isinstance(repo, str) or not repo.strip() or not isinstance(teams, list) or not teams:
        return None, make_err("court.json 缺少 repo 或有效的 teams 設定")

    valid_teams: list[dict[str, Any]] = []
    for entry in teams:
        if not isinstance(entry, dict):
            return None, make_err("court.json 的 teams 格式錯誤")
        team_id, team_name = entry.get("id"), entry.get("name")
        if not isinstance(team_id, str) or not team_id.strip() or not isinstance(team_name, str) or not team_name.strip():
            return None, make_err("court.json 的 teams 缺少必要欄位")
        dev = parse_person(entry.get("dev"), home_str)
        qa = parse_person(entry.get("qa"), home_str)
        if dev is None or qa is None:
            return None, make_err("court.json 的 teams 缺少有效的 dev 或 qa 設定")
        valid_teams.append({
            "id": clean_court_text(team_id, home_str),
            "name": clean_court_text(team_name, home_str),
            "dev": dev,
            "qa": qa,
        })

    raw_censors = raw.get("censors")
    valid_censors: list[dict[str, str]] = []
    if raw_censors is not None:
        if not isinstance(raw_censors, list):
            return None, make_err("court.json 的 censors 格式錯誤")
        for entry in raw_censors:
            person = parse_person(entry, home_str)
            if person is None:
                return None, make_err("court.json 的 censors 格式錯誤")
            valid_censors.append(person)

    stations_map, stations_err = parse_stations_map(
        raw,
        mask_fn=lambda text: clean_court_text(text, home_str),
    )
    if stations_map is None:
        return None, make_err(clean_court_text(stations_err, home_str))

    project_name = raw.get("project") if isinstance(raw.get("project"), str) and raw.get("project").strip() else project_path.name
    return {
        "project": clean_court_text(project_name, home_str),
        "repo": repo.strip(),
        "teams": valid_teams,
        "censors": valid_censors,
        "stations": stations_map,
    }, dict(OK)


def _events_sort_key(path: Path) -> tuple[int, int, str]:
    mtime_ns = path.stat().st_mtime_ns
    matched = RETRY_EVENTS_RE.fullmatch(path.name)
    retry_num = int(matched.group(1)) if matched else (0 if path.name == "events.jsonl" else -1)
    return (mtime_ns, retry_num, path.name)


def read_executor_session(folder: Path, home_str: str) -> tuple[str | None, bool]:
    try:
        candidates = [path for path in folder.iterdir()
                      if path.match("events*.jsonl") and stat.S_ISREG(path.stat().st_mode)]
        newest = max(candidates, key=_events_sort_key, default=None)
    except OSError:
        return None, True
    if newest is None:
        return None, False
    try:
        with newest.open("r", encoding="utf-8", errors="replace") as handle:
            for line_index, raw_line in enumerate(handle):
                if line_index >= EVENTS_MAX_LINES:
                    break
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict) and event.get("type") == "thread.started":
                    return clean_run_text(event.get("thread_id"), home_str), False
    except OSError:
        return None, True
    return None, False


def load_code_runs(project_path: Path, home_path: Path, home_str: str) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    runs_dir = home_path / ".local" / "state" / "sk" / "code-runs"
    try:
        entry = optional_stat(runs_dir)
        if entry is None:
            return {}, dict(OK)
        if not stat.S_ISDIR(entry.st_mode):
            return {}, make_err("code-runs 路徑不是目錄")
        folders = sorted(runs_dir.iterdir(), key=lambda path: path.name)
    except OSError:
        return {}, make_err("無法讀取 code-runs 目錄")

    runs_by_ticket: dict[str, list[dict[str, Any]]] = {}
    worktree_cache: dict[str, bool] = {}
    unreadable = 0
    for folder in folders:
        run_path = folder / "run.json"
        try:
            if not stat.S_ISDIR(folder.stat().st_mode) or optional_stat(run_path) is None:
                continue
            run_data = json.loads(run_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            unreadable += 1
            continue
        if not isinstance(run_data, dict):
            unreadable += 1
            continue
        worktree_raw = run_data.get("worktree")
        if not isinstance(worktree_raw, str) or not worktree_raw.strip():
            continue
        inside = worktree_cache.get(worktree_raw)
        if inside is None:
            inside = is_inside(worktree_raw, project_path)
            worktree_cache[worktree_raw] = inside
        if not inside:
            continue

        summary_path = folder / "summary.json"
        summary_data: dict[str, Any] | None = None
        try:
            has_summary = optional_stat(summary_path) is not None
            if has_summary:
                loaded_summary = json.loads(summary_path.read_text(encoding="utf-8"))
                if isinstance(loaded_summary, dict):
                    summary_data = loaded_summary
                else:
                    unreadable += 1
        except (OSError, ValueError):
            unreadable += 1
            has_summary = True

        ticket_raw = run_data.get("ticket") or (summary_data.get("ticket") if summary_data else "")
        if not isinstance(ticket_raw, str) or not ticket_raw.strip():
            continue
        executor_raw = (summary_data.get("executor") if summary_data else None) or run_data.get("executor") or ""
        model = clean_run_text((summary_data.get("model") if summary_data else None) or run_data.get("model"), home_str)
        session_id, events_unreadable = read_executor_session(folder, home_str)
        if events_unreadable:
            unreadable += 1
        runs_by_ticket.setdefault(ticket_raw.strip().upper(), []).append({
            "folder": folder.name,
            "executor": str(executor_raw).strip().lower(),
            "live": (not has_summary) and pid_alive(run_data.get("pid")),
            "finished": has_summary,
            "started_at": clean_run_text(run_data.get("started_at"), home_str),
            "started_ts": parse_iso_timestamp(run_data.get("started_at")),
            "session_id": session_id,
            "started_by": clean_run_text(run_data.get("session_id"), home_str),
            "model": model,
        })

    for records in runs_by_ticket.values():
        records.sort(key=lambda rec: (rec["started_ts"] if rec["started_ts"] is not None else -1.0, rec["folder"]))
    return runs_by_ticket, make_err("部分 code-run 紀錄無法讀取") if unreadable else dict(OK)


def load_runner(repo: str, home_path: Path, home_str: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    state_path = home_path / ".local" / "state" / "sk" / "runner" / "state.json"
    try:
        if optional_stat(state_path) is None:
            return None, dict(OK)
        raw = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, make_err("無法讀取 runner state.json")
    if not isinstance(raw, dict):
        return None, make_err("runner state.json 格式錯誤")
    current = raw.get("current")
    if not isinstance(current, dict):
        return None, dict(OK)
    current_repo = str(current.get("repo") or "").strip().lower()
    if not repo or current_repo != repo.strip().lower():
        return None, dict(OK)
    # The runner's own PID says nothing about the session: it stays alive after the session is gone.
    return {
        "repo": current_repo,
        "ticket": str(current.get("ticket") or "").strip().upper(),
        "session_id": clean_run_text(current.get("session_id"), home_str),
        "session_state": clean_run_text(current.get("session_state"), home_str),
        "started_at": clean_run_text(current.get("started_at"), home_str),
        "live": pid_alive(current.get("session_pid")),
    }, dict(OK)
