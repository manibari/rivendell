"""Build a live development board from local files without model calls."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TAIL_BYTES = 512 * 1024
DEPLOY_LOGS = {"ChimesERP": "Library/Logs/chimeserp/nightly-deploy.log"}
# The name of a secret, then all that belongs to its value. The name can have a prefix (GITHUB_TOKEN) or quotes (JSON).
# Between the name and the value there can be more names, auth schemes and keys ("secret API_KEY: Bearer value"): they are
# hidden together with the value. An object or a list is hidden to its closing bracket, a value in quotes to its closing
# quote; with no closing mark, to the end. A plain value is one word: with more words it has no end mark.
# Known gaps (RIV-082): a list whose quoted value ends with an escaped backslash before the quote, and a plain value after
# a label in brackets (password=[label]value). The part after the bracket stays visible.
_NAMES = r"(?:password|token|secret|api[_-]?key|authorization|bearer)"
_START = r"(?i)(?<![a-z0-9])(" + _NAMES + r"""\b(?:\\*["']?\s*[:=]\s*|\s+))"""
_LINKS = (r"""(?=((?:(?:\\*["'][\w.-]+\\*["']|[^\s,;:="'{\[]+)\s*[:=]+\s*"""  # keys, each with its : or =
          r"""|(?:[\w-]*""" + _NAMES + r"""|basic)\b\s+)*))\2""")              # more names, schemes; never given back
SECRET = re.compile(_START + _LINKS)
VALUE = re.compile(r"""(\\*["'])(?:.*?(?<!\\)\1[^\s,;}\]]*|.*)|[^\s,;]+""")
BRACKET = re.compile(r"""(\\*["'])(?:.*?(?<!\\)\1)|(["'])|[{}\[\]]""")
PREFIXED_VALUE = re.compile(r"(?<![A-Za-z0-9_])(?:sk-|ghp_|gho_|github_pat_|xoxb-|xoxp-|AKIA|eyJ)[A-Za-z0-9_.-]{16,}")
LONG_VALUE = re.compile(r"[A-Za-z0-9_]{32,}")
RUN_NAME = re.compile(r"^\d{8}-\d{6}-(qwen|codex|gemini)-(.+)$")
WORKTREE = re.compile(r"^(.*?)/(?:\.worktrees|\.claude/worktrees)/[^/]+(?:/.*)?$")


def _hide_block(text: str, start: int) -> int:
    """Return the end of the object or list that opens at start; the end of the text when it does not close."""
    depth = 0
    for found in BRACKET.finditer(text, start):
        if found.group(2):  # a quote with no closing quote
            break
        if found.group() in ("{", "["):
            depth += 1
        elif found.group() in ("}", "]"):
            depth -= 1
            if not depth:
                return found.end()
    return len(text)


def mask(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    parts, at = [], 0  # one pass from left to right, so a long text stays fast
    while found := SECRET.search(value, at):
        end = found.end()
        if value[end:end + 1] in ("{", "["):
            end = _hide_block(value, end)
        elif plain := VALUE.match(value, end):
            end = plain.end()
        parts += [value[at:found.end(1)], "***" if end > found.end(1) else ""]
        at = end
    value = "".join(parts) + value[at:]
    return LONG_VALUE.sub("***", PREFIXED_VALUE.sub("***", value))


def stamp(seconds: float) -> str:
    return datetime.fromtimestamp(seconds).astimezone().isoformat()


def alive(pid: Any) -> bool:
    try:
        pid = int(pid)
        if pid <= 0:
            return False
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (ValueError, TypeError, ProcessLookupError, OSError):
        return False


def source(path: Path, errors: list[dict], action):
    try:
        return action()
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        errors.append({"path": str(path), "reason": str(exc)})
        return None


def read_json(path: Path, errors: list[dict]):
    return source(path, errors, lambda: json.loads(path.read_text(encoding="utf-8")))


def tail(path: Path, limit: int = TAIL_BYTES) -> bytes:
    with open(path, "rb") as handle:
        size = handle.seek(0, os.SEEK_END)
        handle.seek(max(0, size - limit))
        data = handle.read(limit)
    if size > limit:
        data = data.partition(b"\n")[2]
    return data


def last_line(path: Path, errors: list[dict]) -> str | None:
    def read_last() -> bytes:
        limit = 8192
        while True:
            data = tail(path, limit)
            if data or limit >= 1024 * 1024 or path.stat().st_size <= limit:
                return data
            limit = min(limit * 2, 1024 * 1024)

    data = source(path, errors, read_last)
    if data is None:
        return None
    lines = data.splitlines()
    return lines[-1].decode("utf-8", "replace") if lines else ""


def main_repo(cwd: str) -> str:
    path = str(Path(cwd).expanduser().resolve())
    match = WORKTREE.match(path)
    if match:
        return match.group(1)
    try:
        proc = subprocess.run(["git", "-C", path, "rev-parse", "--show-toplevel"],
                              capture_output=True, text=True, timeout=0.5, check=False)
        return proc.stdout.strip() if proc.returncode == 0 else path
    except (OSError, subprocess.TimeoutExpired):
        return path


def transcript(path: Path, errors: list[dict]) -> dict:
    data = source(path, errors, lambda: tail(path))
    if data is None:
        return {}
    pending: dict[str, dict] = {}
    latest_text = None
    last_action_at = None
    context = None
    rows = []
    for raw in data.splitlines():
        try:
            row = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(row, dict):
            continue
        rows.append(row)
    next_at = None
    for row in reversed(rows):
        next_at = row.get("timestamp") or next_at
        row["_next_timestamp"] = next_at
    previous_at = None
    for row in rows:
        at = row.get("timestamp") or row["_next_timestamp"] or previous_at
        previous_at = row.get("timestamp") or previous_at
        message = row.get("message") or {}
        if not isinstance(message, dict):
            continue
        usage = message.get("usage")
        if isinstance(usage, dict):
            context = sum(safe_int(usage.get(key)) for key in
                          ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        content = message.get("content") or []
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "tool_result":
                last_action_at = at
                pending.pop(str(block.get("tool_use_id")), None)
            elif kind == "tool_use":
                last_action_at = at
                detail = block.get("input") or {}
                if not isinstance(detail, dict):
                    detail = {}
                command = detail.get("command") or detail.get("file_path") or detail.get("path") or ""
                pending[str(block.get("id"))] = {"name": block.get("name"),
                                                   "detail": mask(str(command)[:160]),
                                                   "started_at": block.get("timestamp") or at}
            elif kind == "text" and message.get("role") == "assistant":
                last_action_at = at
                latest_text = {"text": mask(str(block.get("text") or "")[:200]), "at": at}
    return {"running_tool": next(reversed(pending.values())) if pending else None,
            "last_assistant": latest_text, "last_action_at": last_action_at, "context_tokens": context}


def safe_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (ValueError, TypeError, OverflowError):
        return 0


def session_transcript(projects_dir: Path, cwd: str, session_id: str, errors: list[dict]) -> dict:
    try:
        uuid.UUID(session_id)
        if str(uuid.UUID(session_id)) != session_id.lower():
            raise ValueError("invalid UUID")
    except (ValueError, AttributeError):
        errors.append({"path": str(projects_dir), "reason": "無效的工作階段 ID"})
        return {}
    folder = cwd.replace("/", "-").replace(".", "-")
    path = projects_dir / folder / f"{session_id}.jsonl"
    if not path.exists():
        matches = source(projects_dir, errors,
                         lambda: list(projects_dir.glob(f"*/{session_id}.jsonl")))
        if matches is None:
            return {}
        if not matches:
            errors.append({"path": str(path), "reason": "找不到逐字稿"})
            return {}
        path = matches[0]
    if path.is_symlink():
        errors.append({"path": str(path), "reason": "逐字稿是符號連結"})
        return {}
    return transcript(path, errors)


def git(repo: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True,
                          text=True, timeout=0.7, check=False)


def repo_details(repo: str, now: float, errors: list[dict]) -> tuple[list[dict], dict]:
    try:
        ref = git(repo, "rev-parse", "--verify", "origin/main")
        if "not a git repository" in ref.stderr:
            # An active folder that is not a repo (for example ~/Code/Personal) has no merges.
            return [], {"count": 0}
        fallback = ref.returncode != 0
        branch = "HEAD" if fallback else "origin/main"
        log = git(repo, "log", branch, "-10", f"--since={stamp(now - 86400)}",
                  "--format=%h%x1f%s%x1f%cI")
        trees = git(repo, "worktree", "list", "--porcelain")
        if log.returncode or trees.returncode:
            raise ValueError((log.stderr if log.returncode else trees.stderr).strip())
        merges = []
        for line in log.stdout.splitlines():
            parts = line.split("\x1f", 2)
            if len(parts) == 3:
                merges.append({"sha": parts[0], "subject": parts[1],
                               "at": parts[2], "source": branch})
        paths = [line[9:] for line in trees.stdout.splitlines() if line.startswith("worktree ")]
        count = sum("/.worktrees/" in p or "/.claude/worktrees/" in p for p in paths)
        return merges, {"count": count}
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        errors.append({"path": repo, "reason": str(exc)})
        return [], {"count": None}


def build_board() -> dict:
    now = time.time()
    home = Path(os.environ.get("LIVE_HOME", str(Path.home())))
    claude = Path(os.environ.get("LIVE_CLAUDE_DIR", str(home / ".claude")))
    sessions_dir = Path(os.environ.get("LIVE_SESSIONS_DIR", str(claude / "sessions")))
    projects_dir = Path(os.environ.get("LIVE_TRANSCRIPTS_DIR", str(claude / "projects")))
    registry_path = Path(os.environ.get("LIVE_PROJECTS_JSON", str(claude / "projects.json")))
    runs_dir = Path(os.environ.get("LIVE_RUNS_DIR", str(home / ".local/state/sk/code-runs")))
    errors: list[dict] = []
    registry = read_json(registry_path, errors)
    if not isinstance(registry, dict):
        registry = {}
    names = {str(Path(item["repo"]).expanduser().resolve()): name
             for name, item in registry.items() if isinstance(item, dict) and item.get("repo")}
    projects: dict[str, dict] = {}
    known_repos = set(names)

    def project(repo: str) -> dict:
        if repo not in projects:
            name = "未知" if not repo else names.get(repo, Path(repo).name)
            projects[repo] = {"name": name, "repo": repo, "sessions": [], "runs": [],
                              "merges": [], "worktrees": {"count": None}, "scheduled_deploy": None}
        return projects[repo]

    files = source(sessions_dir, errors, lambda: list(sessions_dir.iterdir()))
    for path in files or []:
        if path.suffix != ".json" or not path.is_file() or path.is_symlink():
            continue
        row = read_json(path, errors)
        if not isinstance(row, dict) or not alive(row.get("pid")) or not row.get("cwd"):
            continue
        repo = main_repo(str(row["cwd"]))
        known_repos.add(repo)
        try:
            status_since = stamp(float(row.get("statusUpdatedAt") or row.get("updatedAt") or 0) / 1000)
            updated_at = stamp(float(row.get("updatedAt") or 0) / 1000)
        except (ValueError, TypeError, OverflowError, OSError) as exc:
            errors.append({"path": str(path), "reason": f"時間欄位無效：{exc}"})
            continue
        item = {"name": row.get("name"), "session_id": str(row.get("sessionId") or "")[:8],
                "kind": row.get("kind"), "status": row.get("status"), "pid": row.get("pid"),
                "status_since": status_since, "updated_at": updated_at}
        if row.get("sessionId"):
            item.update(session_transcript(projects_dir, str(row["cwd"]),
                                           str(row["sessionId"]), errors))
        if item["status"] not in ("busy", "shell", "waiting"):
            item["running_tool"] = None
        project(repo)["sessions"].append(item)

    folders = source(runs_dir, errors, lambda: list(runs_dir.iterdir()))
    for folder in folders or []:
        if not folder.is_dir() or folder.is_symlink():
            continue
        match = RUN_NAME.match(folder.name)
        if not match:
            continue
        try:
            started_time = datetime.strptime(folder.name[:15], "%Y%m%d-%H%M%S").timestamp()
        except ValueError:
            errors.append({"path": str(folder), "reason": "執行資料夾時間無效"})
            continue
        if not 0 <= now - started_time <= 43200:
            continue
        run_path = folder / "run.json"
        run = read_json(run_path, errors) if run_path.exists() else None
        cwd = run.get("worktree") if isinstance(run, dict) else None
        if not cwd:
            candidates = [repo for repo in known_repos
                          if (Path(repo) / ".worktrees" / match.group(2)).is_dir()
                          or (Path(repo) / ".claude/worktrees" / match.group(2)).is_dir()]
            run = {"pid": None, "started_at": stamp(started_time)}
            if len(candidates) == 1:
                cwd = candidates[0]
            else:
                cwd = ""
        summary_path = folder / "summary.json"
        summary = read_json(summary_path, errors) if summary_path.exists() else None
        events = folder / "events.jsonl"
        event_line = last_line(events, errors) if events.exists() else None
        event_type = None
        if event_line:
            try:
                event_type = json.loads(event_line).get("type")
            except (ValueError, AttributeError):
                errors.append({"path": str(events), "reason": "最後一筆事件不是 JSON 物件"})
        try:
            event_mtime = events.stat().st_mtime
        except FileNotFoundError:
            event_mtime = None
        except OSError as exc:
            errors.append({"path": str(events), "reason": str(exc)})
            event_mtime = None
        event_at = stamp(event_mtime) if event_mtime is not None else None
        if isinstance(summary, dict):
            state = "done" if summary.get("exit") == 0 and not summary.get("error") else "failed"
        else:
            recent = event_mtime is not None and now - event_mtime < 300
            state = "running" if alive(run.get("pid")) or recent else "no_result"
        session_id = run.get("session_id") if isinstance(run, dict) else None
        item = {"ticket": match.group(2), "executor": match.group(1), "state": state,
                "session_id": str(session_id)[:8] if session_id else None,
                "started_at": run.get("started_at"), "last_event_at": event_at,
                "last_event_type": event_type, "seconds": summary.get("seconds") if isinstance(summary, dict) else None,
                "changed_files": len(summary.get("changed") or []) if isinstance(summary, dict) else None,
                "error": mask(str(summary.get("error")))[:200] if isinstance(summary, dict) and summary.get("error") else None}
        project(main_repo(str(cwd)) if cwd else "")["runs"].append(item)

    for repo, item in list(projects.items()):
        for session in item["sessions"]:
            matched = [run for run in item["runs"] if run["session_id"] and run["session_id"] == session["session_id"]]
            counts = {state: sum(run["state"] == state for run in matched)
                      for state in ("running", "done", "failed", "no_result")}
            session["agents"] = {**counts, "total": len(matched)}
        if repo:
            item["merges"], item["worktrees"] = repo_details(repo, now, errors)
        if not (item["sessions"] or item["runs"] or item["merges"]):
            del projects[repo]
            continue
        log_rel = DEPLOY_LOGS.get(item["name"])
        if log_rel:
            log = Path(os.environ.get("LIVE_CHIMESERP_DEPLOY_LOG", str(home / log_rel)))
            line = last_line(log, errors)
            item["scheduled_deploy"] = {"last_line": mask(line) if line is not None else None}
    needs = []
    for item in projects.values():
        for session in item["sessions"]:
            reasons = []
            if session["status"] == "waiting":
                reasons.append("waiting")
            tool = session.get("running_tool")
            if tool and tool.get("started_at"):
                try:
                    started = datetime.fromisoformat(tool["started_at"].replace("Z", "+00:00")).timestamp()
                    if now - started > 600:
                        reasons.append("long_tool")
                except ValueError:
                    pass
            if reasons:
                needs.append({"project": item["name"], "reasons": reasons,
                              "session_id": session["session_id"],
                              "since": session.get("status_since") if "waiting" in reasons
                              else tool.get("started_at")})
        for run in item["runs"]:
            if run["state"] in ("failed", "no_result"):
                needs.append({"project": item["name"], "reason": run["state"],
                              "ticket": run["ticket"],
                              "since": run.get("last_event_at") or run.get("started_at")})
    return {"generated_at": stamp(now), "projects": sorted(projects.values(), key=lambda x: x["name"]),
            "needs_owner": needs, "errors": errors}



from .format import format_board  # noqa: E402
