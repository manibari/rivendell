"""Incrementally ingest complete JSONL records in a separate process."""

from __future__ import annotations

from contextlib import closing

import fcntl
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from lib import tokens as usage
from .token_usage_codex import (_TOOL_CALL_TYPES, _provenance_model,
                                _usage_delta, UNKNOWN_CODEX_MODEL)
from .usage_store import connect, db_path, utc_now, write_status


def _row(source: str, key: str, path: Path, ts: str, session: str,
         cwd: str, project_dir: str, model: str, input_t: int = 0,
         output: int = 0, cache_read: int = 0, cache_create: int = 0,
         tool_calls: int = 0, messages: int = 0) -> tuple:
    return (source, key, str(path), ts, ts[:10], session, cwd, project_dir,
            model, input_t, output, cache_read, cache_create, tool_calls, messages)


def _parse_line(source: str, path: Path, entry: dict, line_no: int,
                state: dict, fallback: str) -> list[tuple]:
    rows: list[tuple] = []
    if source == "gateway":
        try:
            stamp = float(entry["ts"])
            model = entry["model"]
            input_t, output = int(entry["input_tokens"]), int(entry["output_tokens"])
            if not isinstance(model, str) or not usage.is_gemini_model(model) or min(input_t, output) < 0:
                return rows
            ts = datetime.fromtimestamp(stamp, timezone.utc).isoformat()
        except (ValueError, TypeError, KeyError, OverflowError):
            return rows
        day = ts[:10]
        rows.append(_row(source, f"gemini:gateway:{line_no}", path, ts,
                         f"gemini-gateway:{day}", "", "token-waste-watch",
                         model, input_t, output, messages=1))
        return rows

    ts = entry.get("timestamp") or ""
    if source == "claude":
        state["cwd"] = entry.get("cwd") or state.get("cwd", "")
        if not ts:
            return rows
        msg = entry.get("message") or {}
        session = entry.get("sessionId") or str(path)
        cwd = state["cwd"]
        model = msg.get("model") or "unknown"
        if msg.get("role") == "assistant" and isinstance(msg.get("content"), list):
            for i, content in enumerate(msg["content"]):
                if not isinstance(content, dict) or content.get("type") != "tool_use":
                    continue
                tool_id = content.get("id") or f"{entry.get('requestId') or entry.get('uuid') or line_no}:{i}"
                rows.append(_row(source, f"tool:claude:{path}:{ts[:10]}:{cwd}:{tool_id}",
                                 path, ts, session, cwd, fallback, model, tool_calls=1))
        item = msg.get("usage")
        if item:
            key = entry.get("requestId") or msg.get("id") or f"{path}:{line_no}:{entry.get('uuid', '')}"
            rows.append(_row(source, key, path, ts, session, cwd, fallback, model,
                             item.get("input_tokens", 0), item.get("output_tokens", 0),
                             item.get("cache_read_input_tokens", 0),
                             item.get("cache_creation_input_tokens", 0), messages=1))
        return rows

    payload = entry.get("payload") or {}
    kind = entry.get("type")
    state.setdefault("session_id", path.stem)
    state.setdefault("model", UNKNOWN_CODEX_MODEL)
    if kind == "session_meta":
        state["session_id"] = payload.get("id") or payload.get("session_id") or state["session_id"]
        state["cwd"] = payload.get("cwd") or state.get("cwd", "")
        state["model"] = payload.get("model") or _provenance_model(payload) or state["model"]
        return rows
    if kind == "turn_context":
        state["cwd"] = payload.get("cwd") or state.get("cwd", "")
        state["model"] = payload.get("model") or state["model"]
        return rows
    if not ts:
        return rows
    session, cwd, model = state["session_id"], state.get("cwd", ""), state["model"]
    if kind == "response_item" and payload.get("type") in _TOOL_CALL_TYPES:
        rows.append(_row(source, f"tool:{source}:{path}:{line_no}", path, ts,
                         session, cwd, fallback, model, tool_calls=1))
    if kind != "event_msg" or payload.get("type") != "token_count":
        return rows
    total = (payload.get("info") or {}).get("total_token_usage")
    if not total:
        return rows
    delta = _usage_delta(state.get("prev_total", {}), total)
    state["prev_total"] = total
    input_new = max(0, delta["input_tokens"] - delta["cached_input_tokens"]
                    - delta["cache_write_input_tokens"])
    output = delta["output_tokens"]
    if input_new == 0 and output == 0 and delta["cached_input_tokens"] == 0:
        input_new = delta["total_tokens"]
    if input_new + output + delta["cached_input_tokens"] + delta["cache_write_input_tokens"]:
        key = f"{source}:{session}:{entry.get('ordinal', line_no)}"
        rows.append(_row(source, key, path, ts, session, cwd, fallback, model,
                         input_new, output, delta["cached_input_tokens"],
                         delta["cache_write_input_tokens"], messages=1))
    return rows


def aggregate_file(path: Path, source: str, fallback: str,
                   cwd_to_project) -> dict:
    """Build the legacy aggregate using the same stateful line parser as ingest."""
    state: dict = {}
    records: dict[str, tuple] = {}
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line_no, line in enumerate(stream):
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(entry, dict):
                    continue
                try:
                    parsed = _parse_line(source, path, entry, line_no, state, fallback)
                except (AttributeError, TypeError, ValueError, KeyError):
                    continue
                for row in parsed:
                    records[row[1]] = row
    except OSError:
        return {}
    result: dict = {}
    for row in records.values():
        (_, key, _, _, day, session, cwd, project_dir, model,
         input_t, output, cache_read, cache_create, tool_calls, messages) = row
        project = cwd_to_project(cwd) if cwd else ""
        if not project:
            project = project_dir
        slot = result.setdefault(day, {}).setdefault(project, {
            "sessions": set(), "messages": 0, "tool_calls": 0,
            "models": {}, "requests": [],
        })
        slot["tool_calls"] += tool_calls
        if not messages:
            continue
        slot["sessions"].add(session)
        slot["messages"] += messages
        slot["requests"].append({"key": key, "session_id": session, "model": model,
                                  "input": input_t, "output": output,
                                  "cache_read": cache_read, "cache_create": cache_create})
        totals = slot["models"].setdefault(model, [0, 0, 0, 0])
        for i, value in enumerate((input_t, output, cache_read, cache_create)):
            totals[i] += value
    for day in result.values():
        for project in day.values():
            project["sessions"] = sorted(project["sessions"])
    return result


def ingest_file(path: Path, source: str, fallback: str = "",
                conn=None, saved=None) -> int:
    """Return bytes read. Commit rows and cursor atomically for one file."""
    try:
        stat = path.stat()
    except OSError:
        return 0
    if conn is None:
        with closing(connect()) as own:
            return ingest_file(path, source, fallback, own)
    if saved is None:
        saved = conn.execute("SELECT inode, size, offset, mtime, parser_state "
                             "FROM ingest_files WHERE path=?", (str(path),)).fetchone()
    if saved and (saved[0], saved[1], saved[3]) == (stat.st_ino, stat.st_size, stat.st_mtime):
        return 0
    with conn:
        reset = bool(saved and (saved[0] != stat.st_ino or stat.st_size < saved[2]
                                or (stat.st_size == saved[1] and stat.st_mtime != saved[3])))
        if saved and not reset and stat.st_size == saved[2] and stat.st_mtime == saved[3]:
            return 0
        offset = saved[2] if saved and not reset else 0
        state = json.loads(saved[4]) if saved and not reset else {}
        # Existing keys from a replaced file must be removed before replay.
        if reset:
            conn.execute("DELETE FROM usage_rows WHERE file_path=?", (str(path),))
        read = 0
        with path.open("rb") as stream:
            stream.seek(offset)
            while True:
                begin = stream.tell()
                raw = stream.readline()
                if not raw or not raw.endswith(b"\n"):
                    break
                read += len(raw)
                try:
                    entry = json.loads(raw)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if not isinstance(entry, dict):
                    continue
                try:
                    parsed = _parse_line(source, path, entry,
                                         state.setdefault("line_no", 0), state, fallback)
                except (AttributeError, TypeError, ValueError, KeyError):
                    state["line_no"] += 1
                    continue
                for row in parsed:
                    # A losing duplicate cannot return when the winning file is
                    # replayed from zero until the losing file is read again.
                    existing = conn.execute("SELECT file_path FROM usage_rows WHERE record_key=?", (row[1],)).fetchone()
                    if existing and existing[0] != str(path):
                        if row[14]:
                            # The old merge counts this session before discarding
                            # a request whose key was first seen in another file.
                            marker = (row[0], f"session:{source}:{path}:{row[1]}",
                                      *row[2:9], 0, 0, 0, 0, 0, 0)
                            conn.execute("""INSERT INTO usage_rows VALUES
                                (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                                ON CONFLICT(record_key) DO UPDATE SET
                                ts=excluded.ts, day=excluded.day,
                                session_id=excluded.session_id, cwd=excluded.cwd,
                                project_dir=excluded.project_dir, model=excluded.model""", marker)
                        continue
                    conn.execute("""INSERT INTO usage_rows VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(record_key) DO UPDATE SET
                        source=excluded.source, file_path=excluded.file_path,
                        ts=excluded.ts, day=excluded.day, session_id=excluded.session_id,
                        cwd=excluded.cwd, project_dir=excluded.project_dir,
                        model=excluded.model, input=excluded.input, output=excluded.output,
                        cache_read=excluded.cache_read, cache_create=excluded.cache_create,
                        tool_calls=excluded.tool_calls, messages=excluded.messages""", row)
                state["line_no"] += 1
            offset = stream.tell() if not raw else begin
        conn.execute("""INSERT INTO ingest_files VALUES (?,?,?,?,?,?)
            ON CONFLICT(path) DO UPDATE SET inode=excluded.inode, size=excluded.size,
            offset=excluded.offset, mtime=excluded.mtime,
            parser_state=excluded.parser_state""",
            (str(path), stat.st_ino, stat.st_size, offset, stat.st_mtime, json.dumps(state)))
    return read


def source_files() -> list[tuple[Path, str, str]]:
    files: list[tuple[Path, str, str]] = []
    if usage.PROJECTS_DIR.is_dir():
        for project in usage.PROJECTS_DIR.iterdir():
            if project.is_dir():
                files.extend((path, "claude", project.name) for path in project.rglob("*.jsonl"))
    files.extend((path, "codex", "codex") for path in usage.iter_codex_sessions())
    files.extend((path, "qwen", "qwen") for path in usage.iter_qwen_sessions())
    files.extend((path, "gemini", "gemini") for path in usage.iter_gemini_sessions())
    gateway = usage.gateway_log_path()
    if gateway.is_file():
        files.append((gateway, "gateway", "token-waste-watch"))
    return files


def ingest_once(files: list[tuple[Path, str, str]] | None = None) -> int:
    lock_path = Path(str(db_path()) + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        paths = files if files is not None else source_files()
        with closing(connect()) as conn, conn:
            write_status(conn, state="catching_up", files_done=0, files_total=len(paths))
        read = 0
        with closing(connect()) as conn:
            saved_files = {row[0]: row[1:] for row in conn.execute(
                "SELECT path, inode, size, offset, mtime, parser_state FROM ingest_files")}
            for count, (path, source, fallback) in enumerate(paths, 1):
                saved = saved_files.get(str(path))
                try:
                    stat = path.stat()
                except OSError:
                    continue
                if saved and (saved[0], saved[1], saved[3]) == (stat.st_ino, stat.st_size, stat.st_mtime):
                    continue
                read += ingest_file(path, source, fallback, conn, saved)
            with conn:
                write_status(conn, files_done=len(paths), state="ok", last_run_at=utc_now())
        return read


def _loop() -> None:
    child: subprocess.Popen | None = None
    while True:
        if child is None or child.poll() is not None:
            code = ("import os; os.nice(10); "
                    "from monitoring.usage.usage_ingest import ingest_once; ingest_once()")
            python_path = os.pathsep.join([str(Path(__file__).resolve().parents[2]), *sys.path])
            child = subprocess.Popen([sys.executable, "-c", code],
                                     env={**os.environ, "PYTHONPATH": python_path},
                                     start_new_session=True)
        time.sleep(60)


def start_ingest_loop() -> None:
    threading.Thread(target=_loop, daemon=True, name="usage-ingest-launcher").start()


if __name__ == "__main__":
    os.nice(10)
    ingest_once()
