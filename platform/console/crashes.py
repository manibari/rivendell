"""Read recent Jetsam and kernel panic reports for the console health page."""
from __future__ import annotations

from contextlib import redirect_stderr
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from typing import Any, Sequence

from .sources import OK, make_err, parse_iso_timestamp

_MONITORING_DIR = str(Path(__file__).resolve().parents[1] / "monitoring")
if _MONITORING_DIR not in sys.path:
    sys.path.insert(0, _MONITORING_DIR)
from system import jetsam  # noqa: E402

ERROR_WINDOW_SEC = 7 * 86400
SENSORS_HREF = "/ops/health/sensors"
PANIC_PATTERNS = ("*.panic", "Kernel-*.ips", "panic-full-*.ips")
PANIC_BUG_TYPES = frozenset({"210", "110"})
PANIC_HEAD_BYTES = 64 * 1024
OTHER_PROGRAM = "其他程式"
SYSTEM_PROGRAM = "系統程式"

_EXACT_PROGRAMS: dict[str, str] = {
    "node": "Node.js",
    "claude": "Claude Code",
    "codex": "Codex",
    "google chrome": "Google Chrome",
    "safari": "Safari",
    "electron": "編輯器",
    "ffmpeg": "ffmpeg",
    "whisper-cli": "whisper-cli",
    "ollama": "ollama",
    "postgres": "postgres",
    "windowserver": "WindowServer",
    "kernel_task": "kernel_task",
    "mds_stores": "mds_stores",
    "terminal": "Terminal",
    "iterm2": "iTerm2",
}
_PYTHON_PROGRAM_RE = re.compile(r"^python(?:3(?:\.\d+)*)?$")
_CHROME_HELPER_RE = re.compile(r"^google chrome helper(?: \([a-z0-9 ]+\))?$")
_CODE_HELPER_RE = re.compile(r"^code helper(?: \([a-z0-9 ]+\))?$")
_NEXT_SERVER_RE = re.compile(r"^next-server(?: \(v\d+(?:\.\d+)*\))?$")
_JETSAM_CACHE: dict[tuple[str, int], dict[str, Any]] = {}
_JETSAM_CACHE_LIMIT = 512


def sanitize_process_name(raw_name: Any) -> str:
    if not isinstance(raw_name, str):
        return ""
    cleaned = raw_name.strip()
    if not cleaned:
        return ""
    if "/" in cleaned or "\\" in cleaned:
        parts = [part.strip() for part in re.split(r"[\\/]+", cleaned) if part.strip()]
        if not parts:
            return OTHER_PROGRAM
        cleaned = parts[-1]
    lowered = cleaned.lower()
    if lowered in _EXACT_PROGRAMS:
        return _EXACT_PROGRAMS[lowered]
    if _PYTHON_PROGRAM_RE.fullmatch(lowered):
        return "Python"
    if lowered == "com.apple.virtualization" or lowered.startswith("com.apple.virtualization."):
        return "虛擬機（Docker）"
    if lowered.startswith("com.docker.") and len(lowered) > len("com.docker."):
        return "Docker"
    if _CHROME_HELPER_RE.fullmatch(lowered):
        return "Google Chrome"
    if lowered.startswith("com.apple.webkit.") and len(lowered) > len("com.apple.webkit."):
        return "Safari"
    if _CODE_HELPER_RE.fullmatch(lowered):
        return "編輯器"
    if _NEXT_SERVER_RE.fullmatch(lowered):
        return "Next.js"
    if lowered.startswith("com.apple.") and len(lowered) > len("com.apple."):
        return SYSTEM_PROGRAM
    return OTHER_PROGRAM


def _jetsam_row(detail: dict[str, Any]) -> tuple[float, dict[str, Any]] | None:
    at = detail.get("time")
    parsed_ts = parse_iso_timestamp(at)
    if parsed_ts is None:
        return None
    killed_by_reason = detail.get("killed_by_reason")
    killed = (
        sum(int(count or 0) for count in killed_by_reason.values())
        if isinstance(killed_by_reason, dict)
        else 0
    )
    reason = f"記憶體不足，系統關掉了 {killed} 個程式" if killed > 0 else "記憶體不足的警告"
    largest_label = sanitize_process_name(detail.get("largest_process"))
    detail_line = f"當時最佔記憶體的是 {largest_label}" if largest_label else ""
    return parsed_ts, {"kind": "jetsam", "name": detail_line, "at": str(at), "reason": reason, "href": SENSORS_HREF}


def _scan_crash_dirs(crash_dirs: Sequence[Path | str]) -> tuple[list[Path], bool]:
    readable_dirs, folder_failed = [], False
    for raw_dir in crash_dirs:
        folder = Path(raw_dir)
        try:
            with os.scandir(folder) as scan:
                next(scan, None)
        except FileNotFoundError:
            continue
        except OSError:
            folder_failed = True
            continue
        readable_dirs.append(folder)
    return readable_dirs, folder_failed


def _trim_cache(active_keys: set[tuple[str, int]]) -> None:
    if len(_JETSAM_CACHE) <= _JETSAM_CACHE_LIMIT:
        return
    for key in list(_JETSAM_CACHE.keys()):
        if len(_JETSAM_CACHE) <= _JETSAM_CACHE_LIMIT:
            return
        if key not in active_keys:
            _JETSAM_CACHE.pop(key, None)
    if len(_JETSAM_CACHE) > _JETSAM_CACHE_LIMIT:
        overflow = len(_JETSAM_CACHE) - _JETSAM_CACHE_LIMIT
        for key in sorted(_JETSAM_CACHE.keys(), key=lambda item: item[1])[:overflow]:
            _JETSAM_CACHE.pop(key, None)


def _parse_bug_type(raw_bug_type: Any) -> str | None:
    if raw_bug_type is None or isinstance(raw_bug_type, bool) or not isinstance(raw_bug_type, (str, int)):
        return None
    bug_type = str(raw_bug_type).strip()
    return bug_type or None


def _panic_row(path: Path) -> tuple[float, dict[str, Any]] | None:
    with path.open("rb") as stream:
        line = stream.readline(PANIC_HEAD_BYTES)
        if len(line) == PANIC_HEAD_BYTES and not line.endswith(b"\n"):
            if os.fstat(stream.fileno()).st_size > PANIC_HEAD_BYTES:
                raise ValueError
    header = json.loads(line.decode("utf-8"))
    if not isinstance(header, dict):
        raise ValueError
    bug_type = _parse_bug_type(header.get("bug_type"))
    stamp = datetime.strptime(header["timestamp"], "%Y-%m-%d %H:%M:%S.%f %z")
    if bug_type not in PANIC_BUG_TYPES:
        if bug_type and path.name.startswith("Kernel-") and path.suffix == ".ips":
            return None
        raise ValueError
    at = stamp.astimezone(timezone.utc).isoformat()
    return stamp.timestamp(), {"kind": "panic", "name": "", "at": at, "reason": "電腦當機重開", "href": SENSORS_HREF}


def _jetsam_details(keys: dict[Path, tuple[str, int]]) -> dict[str, dict[str, Any]]:
    details = {}
    missing = []
    for path, key in keys.items():
        detail = _JETSAM_CACHE.get(key)
        if detail is None:
            missing.append(path)
        else:
            details[str(path)] = detail
    if missing:
        with redirect_stderr(io.StringIO()):
            reports = jetsam.load_reports(missing)
        for report in reports:
            try:
                detail = jetsam.detail(report, None, jetsam.FALLBACK_TIMEBASE)
            except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
                continue
            if isinstance(detail, dict):
                name = report["path"]
                details[name] = detail
                _JETSAM_CACHE[keys[Path(name)]] = detail
        _trim_cache(set(keys.values()))
    return details


def read_crashes(
    crash_dirs: Sequence[Path | str] | None,
    now_ts: float | None = None,
) -> tuple[list[tuple[float, dict[str, Any]]], dict[str, Any]]:
    if crash_dirs is None:
        return [], dict(OK)
    readable_dirs, folder_failed = _scan_crash_dirs(crash_dirs)
    if not readable_dirs:
        return [], make_err("讀不到當機紀錄")

    unreadable = 0
    candidates = []
    keys = {}
    for path in jetsam.report_paths(readable_dirs):
        try:
            info = path.stat()
        except OSError:
            unreadable += 1
            continue
        if stat.S_ISREG(info.st_mode):
            keys[path] = (str(path), info.st_mtime_ns)

    details = _jetsam_details(keys)
    for name, mtime_ns in keys.values():
        candidates.append((mtime_ns / 1e9, _jetsam_row(details.get(name, {}))))

    panic_paths = {item for folder in readable_dirs for pat in PANIC_PATTERNS for item in folder.glob(pat)}
    for path in sorted(panic_paths):
        try:
            info = path.stat()
        except OSError:
            unreadable += 1
            continue
        if not stat.S_ISREG(info.st_mode):
            continue
        try:
            row = _panic_row(path)
            if row is None:
                continue
        except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
            row = None
        candidates.append((info.st_mtime, row))

    effective_now = time.time() if now_ts is None else float(now_ts)
    cutoff = effective_now - ERROR_WINDOW_SEC
    entries = []
    for mtime, row in candidates:
        if row is None or row[0] > effective_now:
            if mtime >= cutoff:
                unreadable += 1
        elif row[0] >= cutoff:
            entries.append(row)

    if folder_failed:
        return entries, make_err("讀不到當機紀錄")
    return entries, make_err(f"{unreadable} 份當機報告讀不到") if unreadable else dict(OK)
