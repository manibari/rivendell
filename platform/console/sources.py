"""Read local records for the development console org model."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

_MONITORING_DIR = str(Path(__file__).resolve().parents[1] / "monitoring")
if _MONITORING_DIR not in sys.path:
    sys.path.insert(0, _MONITORING_DIR)
from live.board import mask  # noqa: E402

OK = {"ok": True, "reason": ""}
DEFAULT_LABELS: dict[str, str] = {
    "queued": "status:queued",
    "in_progress": "status:in-progress",
    "qa": "status:qa",
    "returned": "status:returned",
    "merge": "status:merge",
    "review": "status:review",
    "release": "status:release",
}
UNCLASSIFIED_MODULE = "未分類"


def make_err(reason: str) -> dict[str, Any]:
    return {"ok": False, "reason": reason}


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


def pid_alive(pid: Any) -> bool:
    try:
        numeric = int(pid)
        if numeric <= 0:
            return False
        os.kill(numeric, 0)
        return True
    except PermissionError:
        return True
    except (ValueError, TypeError, ProcessLookupError, OSError):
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


def parse_labels_map(raw_labels: Any) -> tuple[dict[str, str] | None, str]:
    merged = dict(DEFAULT_LABELS)
    if raw_labels is None:
        return merged, ""
    if not isinstance(raw_labels, dict):
        return None, "court.json 的 labels 格式錯誤"
    for key, value in raw_labels.items():
        if key not in DEFAULT_LABELS:
            return None, f"court.json 的 labels 包含未知的鍵：{key}"
        if not isinstance(value, str) or not value.strip():
            return None, f"court.json 的 labels.{key} 必須是非空文字"
        merged[key] = value.strip()
    return merged, ""


def parse_person(entry: Any) -> dict[str, str] | None:
    if not isinstance(entry, dict):
        return None
    fields = tuple(entry.get(key) for key in ("id", "name", "executor"))
    if not all(isinstance(field, str) and field.strip() for field in fields):
        return None
    person_id, name, executor = fields
    return {"id": person_id.strip(), "name": name.strip(), "executor": executor.strip().lower()}


def load_court(project_path: Path) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    court_path = project_path / ".sk" / "court.json"
    if not court_path.exists():
        return None, make_err("找不到 .sk/court.json")
    try:
        raw = json.loads(court_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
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
        dev = parse_person(entry.get("dev"))
        qa = parse_person(entry.get("qa"))
        if dev is None or qa is None:
            return None, make_err("court.json 的 teams 缺少有效的 dev 或 qa 設定")
        valid_teams.append({"id": team_id.strip(), "name": team_name.strip(), "dev": dev, "qa": qa})

    raw_censors = raw.get("censors")
    valid_censors: list[dict[str, str]] = []
    if raw_censors is not None:
        if not isinstance(raw_censors, list):
            return None, make_err("court.json 的 censors 格式錯誤")
        for entry in raw_censors:
            person = parse_person(entry)
            if person is None:
                return None, make_err("court.json 的 censors 格式錯誤")
            valid_censors.append(person)

    labels_map, labels_err = parse_labels_map(raw.get("labels"))
    if labels_map is None:
        return None, make_err(labels_err)

    gate_cfg = raw.get("gate") if isinstance(raw.get("gate"), dict) else {}
    project_name = raw.get("project") if isinstance(raw.get("project"), str) and raw.get("project").strip() else project_path.name
    return {
        "project": project_name.strip(),
        "repo": repo.strip(),
        "teams": valid_teams,
        "censors": valid_censors,
        "labels": labels_map,
        "passed_label": str(gate_cfg.get("passed_label") or "gate:passed").strip(),
        "returned_label": str(gate_cfg.get("returned_label") or "gate:returned").strip(),
    }, dict(OK)


def load_code_runs(project_path: Path, home_path: Path, home_str: str) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    runs_dir = home_path / ".local" / "state" / "sk" / "code-runs"
    if not runs_dir.exists():
        return {}, dict(OK)
    if not runs_dir.is_dir():
        return {}, make_err("code-runs 路徑不是目錄")
    try:
        folders = sorted(runs_dir.iterdir(), key=lambda path: path.name)
    except OSError:
        return {}, make_err("無法讀取 code-runs 目錄")

    runs_by_ticket: dict[str, list[dict[str, Any]]] = {}
    worktree_cache: dict[str, bool] = {}
    unreadable = 0
    for folder in folders:
        run_path = folder / "run.json"
        if not folder.is_dir() or not run_path.exists():
            continue
        try:
            run_data = json.loads(run_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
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
        has_summary = summary_path.exists()
        summary_data: dict[str, Any] | None = None
        if has_summary:
            try:
                loaded_summary = json.loads(summary_path.read_text(encoding="utf-8"))
                if isinstance(loaded_summary, dict):
                    summary_data = loaded_summary
                else:
                    unreadable += 1
            except (OSError, json.JSONDecodeError):
                unreadable += 1

        ticket_raw = run_data.get("ticket") or (summary_data.get("ticket") if summary_data else "")
        if not isinstance(ticket_raw, str) or not ticket_raw.strip():
            continue
        executor_raw = (summary_data.get("executor") if summary_data else None) or run_data.get("executor") or ""
        model = clean_run_text((summary_data.get("model") if summary_data else None) or run_data.get("model"), home_str)
        runs_by_ticket.setdefault(ticket_raw.strip().upper(), []).append({
            "folder": folder.name,
            "executor": str(executor_raw).strip().lower(),
            "live": (not has_summary) and pid_alive(run_data.get("pid")),
            "finished": has_summary,
            "started_at": clean_run_text(run_data.get("started_at"), home_str),
            "started_ts": parse_iso_timestamp(run_data.get("started_at")),
            "session_id": clean_run_text(run_data.get("session_id"), home_str),
            "model": model,
        })

    for records in runs_by_ticket.values():
        records.sort(key=lambda rec: (rec["started_ts"] if rec["started_ts"] is not None else -1.0, rec["folder"]))
    return runs_by_ticket, make_err("部分 code-run 紀錄無法讀取") if unreadable else dict(OK)


def load_runner(repo: str, home_path: Path, home_str: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    state_path = home_path / ".local" / "state" / "sk" / "runner" / "state.json"
    if not state_path.exists():
        return None, dict(OK)
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, make_err("無法讀取 runner state.json")
    if not isinstance(raw, dict):
        return None, make_err("runner state.json 格式錯誤")
    current = raw.get("current")
    if not isinstance(current, dict):
        return None, dict(OK)
    current_repo = str(current.get("repo") or "").strip().lower()
    if not repo or current_repo != repo.strip().lower():
        return None, dict(OK)
    return {
        "repo": current_repo,
        "ticket": str(current.get("ticket") or "").strip().upper(),
        "session_id": clean_run_text(current.get("session_id"), home_str),
        "session_state": clean_run_text(current.get("session_state"), home_str),
        "started_at": clean_run_text(current.get("started_at"), home_str),
    }, dict(OK)
