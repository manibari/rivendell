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
_REPORT_TIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S.%f %z",
    "%Y-%m-%d %H:%M:%S %z",
    "%Y-%m-%dT%H:%M:%S.%f%z",
    "%Y-%m-%dT%H:%M:%S%z",
)
_PANIC_STRING_KEY_RE = re.compile(r'(?:^|[{,])[ \t]*"panicString"[ \t]*:[ \t]*"(?!")', re.MULTILINE)
_JSON_TIMESTAMP_KEY_RE = re.compile(r'(?:^|[{,])[ \t]*"timestamp"[ \t]*:', re.MULTILINE)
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


def _parse_report_timestamp(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    for fmt in _REPORT_TIME_FORMATS:
        try:
            return datetime.strptime(text, fmt).timestamp()
        except ValueError:
            continue
    return None


def _parse_bug_type(raw_bug_type: Any) -> str | None:
    if raw_bug_type is None or isinstance(raw_bug_type, bool) or not isinstance(raw_bug_type, (str, int)):
        return None
    bug_type = str(raw_bug_type).strip()
    return bug_type or None


def _decode_head(head: bytes) -> str | None:
    try:
        return head.decode("utf-8")
    except UnicodeDecodeError as exc:
        if (
            len(head) == PANIC_HEAD_BYTES
            and exc.reason == "unexpected end of data"
            and exc.end == len(head)
            and exc.start >= len(head) - 3
        ):
            try:
                return head[:exc.start].decode("utf-8")
            except UnicodeDecodeError:
                return None
        return None


def _extract_json_timestamp(text: str) -> tuple[bool, float | None]:
    match = _JSON_TIMESTAMP_KEY_RE.search(text)
    if match is None:
        return False, None
    pos = match.end()
    while pos < len(text) and text[pos] in " \t\r\n":
        pos += 1
    try:
        raw_val, _ = json.JSONDecoder().raw_decode(text, pos)
    except ValueError:
        return True, None
    return True, _parse_report_timestamp(raw_val)


def _classify_dot_panic(head: bytes) -> tuple[str, float | None]:
    text = _decode_head(head)
    if text is None:
        return "unreadable", None
    at_head_limit = len(head) == PANIC_HEAD_BYTES
    last_line_cut = at_head_limit and not head.endswith((b"\n", b"\r"))
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    first_line = lines[0]
    first_line_complete = len(lines) > 1 or not at_head_limit

    header: dict[str, Any] | None = None
    report_ts: float | None = None
    has_signature = False
    full_json = False

    if first_line.lstrip().startswith("{"):
        parsed_header: Any = None
        if first_line_complete:
            try:
                parsed_header = json.loads(first_line)
            except ValueError:
                parsed_header = None
        if isinstance(parsed_header, dict):
            header = parsed_header
        elif parsed_header is not None:
            return "unreadable", None
        elif not at_head_limit:
            try:
                parsed_full = json.loads(text)
            except ValueError:
                return "unreadable", None
            if not isinstance(parsed_full, dict):
                return "unreadable", None
            header = parsed_full
            full_json = True
        else:
            if len(lines) > 1 and not first_line.rstrip().endswith(("{", ",", "[")):
                return "unreadable", None
            found_ts, extracted_ts = _extract_json_timestamp(text)
            if found_ts:
                if extracted_ts is None:
                    return "unreadable", None
                report_ts = extracted_ts
            return ("panic", report_ts) if _PANIC_STRING_KEY_RE.search(text) else ("unreadable", None)

    if header is not None:
        if "timestamp" in header:
            report_ts = _parse_report_timestamp(header.get("timestamp"))
            if report_ts is None:
                return "unreadable", None
        bug_type = _parse_bug_type(header.get("bug_type"))
        if bug_type in PANIC_BUG_TYPES:
            has_signature = True
        raw_panic_string = header.get("panicString")
        if isinstance(raw_panic_string, str) and raw_panic_string.strip():
            has_signature = True
        if full_json:
            return ("panic", report_ts) if has_signature else ("unreadable", None)

    body_start = 1 if header is not None and first_line_complete and len(lines) > 1 else 0
    if report_ts is None:
        for idx in range(body_start, len(lines)):
            line = lines[idx]
            if line.startswith("Date/Time:"):
                if last_line_cut and idx == len(lines) - 1:
                    return "unreadable", None
                parsed_ts = _parse_report_timestamp(line[len("Date/Time:"):])
                if parsed_ts is None:
                    return "unreadable", None
                report_ts = parsed_ts
                break

    if not has_signature:
        scan_lines = lines[body_start:]
        if any(line.startswith("panic(cpu ") for line in scan_lines):
            has_signature = True
        elif _PANIC_STRING_KEY_RE.search("\n".join(scan_lines)):
            has_signature = True

    return ("panic", report_ts) if has_signature else ("unreadable", None)


def _classify_panic_file(path: Path) -> tuple[str, float | None]:
    try:
        with path.open("rb") as stream:
            head = stream.read(PANIC_HEAD_BYTES)
    except OSError:
        return "unreadable", None
    if not head.strip():
        return "unreadable", None
    suffix = path.suffix.lower()
    if suffix == ".ips":
        if len(head) == PANIC_HEAD_BYTES and b"\n" not in head and b"\r" not in head:
            return "unreadable", None
        first_line = head.splitlines()[0]
        try:
            header = json.loads(first_line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return "unreadable", None
        if not isinstance(header, dict):
            return "unreadable", None
        bug_type = _parse_bug_type(header.get("bug_type"))
        if bug_type is None:
            return "unreadable", None
        if bug_type in PANIC_BUG_TYPES:
            report_ts = _parse_report_timestamp(header.get("timestamp"))
            if report_ts is None:
                return "unreadable", None
            return "panic", report_ts
        return ("skip", None) if path.name.startswith("Kernel-") else ("unreadable", None)
    if suffix == ".panic":
        return _classify_dot_panic(head)
    return "unreadable", None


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

    panic_candidates: list[tuple[float, tuple[str, float | None]]] = []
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

    for mtime, (verdict, report_ts) in panic_candidates:
        if verdict == "skip":
            continue
        event_ts = mtime if report_ts is None else report_ts
        if verdict == "unreadable" or event_ts > effective_now:
            unreadable += 1
            continue
        if event_ts >= cutoff:
            at = datetime.fromtimestamp(event_ts, timezone.utc).isoformat()
            entries.append((event_ts, {"kind": "panic", "name": "", "at": at, "reason": "電腦當機重開", "href": SENSORS_HREF}))

    if folder_failed:
        return entries, make_err("讀不到當機紀錄")
    return entries, make_err(f"{unreadable} 份當機報告讀不到") if unreadable else dict(OK)
