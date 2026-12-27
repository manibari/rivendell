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
PANIC_HEAD_BYTES = 4096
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
_PANIC_WORD_RE = re.compile(rb"\bpanic\b", re.IGNORECASE)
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


def _classify_panic_file(path: Path) -> str:
    try:
        with path.open("rb") as stream:
            head = stream.read(PANIC_HEAD_BYTES)
    except OSError:
        return "unreadable"
    if not head.strip():
        return "unreadable"
    suffix = path.suffix.lower()
    if suffix == ".ips":
        first_line = head.splitlines()[0]
        try:
            header = json.loads(first_line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return "unreadable"
        if not isinstance(header, dict):
            return "unreadable"
        raw_bug_type = header.get("bug_type")
        if raw_bug_type is None or isinstance(raw_bug_type, bool) or not isinstance(raw_bug_type, (str, int)):
            return "unreadable"
        bug_type = str(raw_bug_type).strip()
        if not bug_type:
            return "unreadable"
        if bug_type in PANIC_BUG_TYPES:
            return "panic"
        return "skip" if path.name.startswith("Kernel-") else "unreadable"
    if suffix == ".panic":
        return "panic" if _PANIC_WORD_RE.search(head) else "unreadable"
    return "unreadable"


def read_crashes(
    crash_dirs: Sequence[Path | str] | None,
    now_ts: float | None = None,
) -> tuple[list[tuple[float, dict[str, Any]]], dict[str, Any]]:
    if crash_dirs is None:
        return [], dict(OK)
    readable_dirs, folder_failed = _scan_crash_dirs(crash_dirs)
    if not readable_dirs:
        return [], make_err("讀不到當機紀錄")

    pre_cutoff = (time.time() if now_ts is None else float(now_ts)) - ERROR_WINDOW_SEC
    entries: list[tuple[float, dict[str, Any]]] = []
    unreadable = 0

    recent_keys: list[tuple[str, int]] = []
    call_details: dict[tuple[str, int], dict[str, Any]] = {}
    uncached_paths: list[Path] = []
    uncached_keys: dict[str, tuple[str, int]] = {}
    for path in jetsam.report_paths(readable_dirs):
        try:
            file_stat = path.stat()
        except OSError:
            unreadable += 1
            continue
        if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_mtime < pre_cutoff:
            continue
        cache_key = (str(path), file_stat.st_mtime_ns)
        recent_keys.append(cache_key)
        if cache_key in _JETSAM_CACHE:
            detail = _JETSAM_CACHE.pop(cache_key)
            _JETSAM_CACHE[cache_key] = detail
            call_details[cache_key] = detail
        else:
            uncached_paths.append(path)
            uncached_keys[str(path)] = cache_key

    if uncached_paths:
        with redirect_stderr(io.StringIO()):
            loaded_by_path = {report["path"]: report for report in jetsam.load_reports(uncached_paths)}
        for path in uncached_paths:
            report = loaded_by_path.get(str(path))
            if not report:
                continue
            try:
                detail = jetsam.detail(report, None, jetsam.FALLBACK_TIMEBASE)
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if isinstance(detail, dict):
                cache_key = uncached_keys[str(path)]
                call_details[cache_key] = detail
                _JETSAM_CACHE[cache_key] = detail
        _trim_cache(set(call_details.keys()))

    panic_candidates: list[tuple[float, str]] = []
    panic_paths = {item for folder in readable_dirs for pat in PANIC_PATTERNS for item in folder.glob(pat)}
    for path in sorted(panic_paths):
        try:
            file_stat = path.stat()
        except OSError:
            unreadable += 1
            continue
        if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_mtime < pre_cutoff:
            continue
        panic_candidates.append((file_stat.st_mtime, _classify_panic_file(path)))

    effective_now = time.time() if now_ts is None else float(now_ts)
    cutoff = effective_now - ERROR_WINDOW_SEC

    for cache_key in recent_keys:
        detail = call_details.get(cache_key)
        if detail is None:
            unreadable += 1
            continue
        row = _jetsam_row(detail)
        if row is None or row[0] > effective_now:
            unreadable += 1
            continue
        if row[0] >= cutoff:
            entries.append(row)

    for mtime, verdict in panic_candidates:
        if verdict == "skip":
            continue
        if verdict == "unreadable" or mtime > effective_now:
            unreadable += 1
            continue
        if mtime >= cutoff:
            at = datetime.fromtimestamp(mtime, timezone.utc).isoformat()
            entries.append((mtime, {"kind": "panic", "name": "", "at": at, "reason": "電腦當機重開", "href": SENSORS_HREF}))

    if folder_failed:
        return entries, make_err("讀不到當機紀錄")
    return entries, make_err(f"{unreadable} 份當機報告讀不到") if unreadable else dict(OK)
