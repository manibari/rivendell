"""Read system health for the development console without recomputing metrics."""
from __future__ import annotations

from contextlib import redirect_stderr
from datetime import datetime, timezone
import io
import os
from pathlib import Path
import stat
import sys
import time
from typing import Any, Callable, Sequence

from .sources import OK, make_err, mask, parse_iso_timestamp

_MONITORING_DIR = str(Path(__file__).resolve().parents[1] / "monitoring")
if _MONITORING_DIR not in sys.path:
    sys.path.insert(0, _MONITORING_DIR)
from system import jetsam  # noqa: E402
from system.sensors import TEMP_CRIT_C, TEMP_WARN_C  # noqa: E402

HISTORY_WINDOW_SEC, HISTORY_MAX_POINTS, ERROR_WINDOW_SEC = 86400, 120, 7 * 86400
DISK_HREF, SENSORS_HREF, ERRORS_HREF = "/ops/health/disk", "/ops/health/sensors", "/ops/health/errors"
PANIC_PATTERNS = ("*.panic", "Kernel-*.ips", "panic-full-*.ips")
_VALID_LEVELS = ("normal", "warn", "critical")
_TIE_ORDER = {"disk": 3, "memory": 2, "temperature": 1}
_JETSAM_CACHE: dict[tuple[str, int], dict[str, Any] | None] = {}
_JETSAM_CACHE_LIMIT = 512


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _gib(bytes_value: Any) -> float | None:
    numeric = _number(bytes_value)
    return None if numeric is None else round(numeric / 1024**3, 1)


def _cap_points(timestamps: list[Any], values: list[Any], max_points: int = HISTORY_MAX_POINTS, reducer: str = "max") -> list[dict[str, Any]]:
    total = min(len(timestamps), len(values))
    if total == 0:
        return []
    if total <= max_points:
        return [
            {"ts": int(ts_val), "value": round(raw_val, 1) if raw_val is not None else None}
            for idx in range(total)
            if (ts_val := _number(timestamps[idx])) is not None
            for raw_val in (_number(values[idx]),)
        ]
    points, pick = [], (min if reducer == "min" else max)
    for bucket in range(max_points):
        start_idx, end_idx = bucket * total // max_points, (bucket + 1) * total // max_points
        ts_val = _number(timestamps[start_idx])
        if ts_val is not None:
            nums = [num for idx in range(start_idx, end_idx) if (num := _number(values[idx])) is not None]
            points.append({"ts": int(ts_val), "value": round(pick(nums), 1) if nums else None})
    return points


def _extract_series(history_payload: dict[str, Any] | None, candidates: list[tuple[str, str]], reducer: str = "max") -> list[dict[str, Any]] | None:
    if history_payload is None:
        return None
    if history_payload.get("status") != "ok":
        return []
    timestamps = history_payload.get("ts")
    if not isinstance(timestamps, list) or not timestamps:
        return []
    for bucket, key in candidates:
        series_map = history_payload.get(bucket)
        values = series_map.get(key) if isinstance(series_map, dict) else None
        if isinstance(values, list) and any(_number(item) is not None for item in values):
            return _cap_points(timestamps, values, reducer=reducer)
    return []


def _base_metric(label: str, unit: str, detail: str, href: str, **extra: Any) -> dict[str, Any]:
    return {
        "label": label, "status": "unavailable", "value": None, "unit": unit, "detail": detail,
        "limit": None, "critical_limit": None, "limit_label": None, "href": href, "series": None, **extra,
    }


def _build_disk(sensors_payload: dict[str, Any] | None) -> dict[str, Any]:
    base = _base_metric("磁碟", "%", "讀不到磁碟容量", DISK_HREF)
    disk = sensors_payload.get("disk") if isinstance(sensors_payload, dict) else None
    if not isinstance(disk, dict) or disk.get("status") != "ok":
        return base
    used_percent, level = _number(disk.get("used_percent")), disk.get("level")
    if used_percent is None or level not in _VALID_LEVELS:
        return base
    warn, crit = _number(disk.get("warn_percent")), _number(disk.get("critical_percent"))
    avail_gib, total_gib = _gib(disk.get("available_bytes")), _gib(disk.get("total_bytes"))
    detail = f"剩 {avail_gib:.1f} GiB，共 {total_gib:.1f} GiB" if avail_gib is not None and total_gib is not None else (f"剩 {avail_gib:.1f} GiB 可用" if avail_gib is not None else "")
    warn_int = int(warn) if warn is not None else None
    return {
        **base, "status": level, "value": int(used_percent) if used_percent.is_integer() else round(used_percent, 1),
        "detail": detail, "limit": warn_int, "critical_limit": int(crit) if crit is not None else None,
        "limit_label": f"警戒 {warn_int}%" if warn_int is not None else None, "_available_gib": avail_gib,
    }


def _build_memory(sensors_payload: dict[str, Any] | None) -> dict[str, Any]:
    base = _base_metric("記憶體", "%", "讀不到記憶體狀態", SENSORS_HREF)
    memory = sensors_payload.get("memory") if isinstance(sensors_payload, dict) else None
    if not isinstance(memory, dict) or memory.get("status") != "ok":
        return base
    available_pct = _number(memory.get("available_percent"))
    if available_pct is None:
        return base
    pressure = memory.get("pressure_level")
    status = pressure if pressure in _VALID_LEVELS else "unavailable"
    avail_gib, total_gib = _gib(memory.get("available_bytes")), _gib(memory.get("total_bytes"))
    detail = f"可用 {avail_gib:.1f} / {total_gib:.1f} GiB" if avail_gib is not None and total_gib is not None else (f"可用 {avail_gib:.1f} GiB" if avail_gib is not None else "")
    if status == "unavailable":
        detail = f"{detail}（壓力未判讀）".strip()
    return {**base, "status": status, "value": round(available_pct, 1), "detail": detail, "_available_gib": avail_gib}


def _build_temperature(sensors_payload: dict[str, Any] | None) -> tuple[dict[str, Any], str]:
    base = _base_metric("溫度", "°C", "讀不到溫度感測器", SENSORS_HREF, avg=None, max=None, group_label=None, limit=TEMP_WARN_C, critical_limit=TEMP_CRIT_C, limit_label=f"警戒 {TEMP_WARN_C}°C")
    temps = sensors_payload.get("temperatures") if isinstance(sensors_payload, dict) else None
    if not isinstance(temps, dict):
        return base, "cpu"
    warn_c, crit_c = _number(temps.get("warn_c")), _number(temps.get("critical_c"))
    warn_limit, crit_limit = int(warn_c) if warn_c is not None else TEMP_WARN_C, int(crit_c) if crit_c is not None else TEMP_CRIT_C
    raw_groups = temps.get("groups")
    groups = [grp for grp in (raw_groups if isinstance(raw_groups, list) else []) if isinstance(grp, dict) and _number(grp.get("max")) is not None]
    if not groups:
        return {**base, "limit": warn_limit, "critical_limit": crit_limit, "limit_label": f"警戒 {warn_limit}°C"}, "cpu"

    hottest = max(groups, key=lambda grp: float(grp["max"]))
    cpu_group = next((grp for grp in groups if grp.get("id") == "cpu"), None)
    peak = float(hottest["max"])
    status = "critical" if peak >= crit_limit else "warn" if peak >= warn_limit else "normal"
    primary = hottest if status != "normal" else (cpu_group or hottest)
    primary_id, primary_label = str(primary.get("id") or "cpu"), str(primary.get("label") or "CPU 核心")
    primary_avg, primary_max = _number(primary.get("avg")), float(primary["max"])
    detail = f"{primary_label}平均 {primary_avg:.1f}°C，最高 {primary_max:.1f}°C" if primary_avg is not None else f"{primary_label}最高 {primary_max:.1f}°C"
    return {
        **base, "status": status, "value": round(primary_max, 1), "avg": round(primary_avg, 1) if primary_avg is not None else None,
        "max": round(primary_max, 1), "group_label": primary_label, "detail": detail,
        "limit": warn_limit, "critical_limit": crit_limit, "limit_label": f"警戒 {warn_limit}°C",
    }, primary_id


def _error_reason(item: dict[str, Any]) -> str:
    tail = item.get("tail")
    if isinstance(tail, str):
        lines = [line.strip() for line in tail.splitlines() if line.strip()]
        if lines:
            return str(mask(lines[-1]))[:160]
    name = item.get("name")
    return str(mask(name if isinstance(name, str) and name.strip() else "未記錄原因"))[:160]


def _parse_errors(raw_errors: Any, now_ts: float) -> list[tuple[float, dict[str, Any]]] | None:
    if not isinstance(raw_errors, dict) or not isinstance(raw_errors.get("errors"), list):
        return None
    cutoff, recent = now_ts - ERROR_WINDOW_SEC, []
    for item in raw_errors["errors"]:
        if isinstance(item, dict) and (parsed_ts := parse_iso_timestamp(item.get("mtime"))) is not None and parsed_ts >= cutoff:
            recent.append((parsed_ts, {
                "kind": "error", "name": str(mask(str(item.get("name") or ""))),
                "at": item.get("mtime"), "reason": _error_reason(item), "href": ERRORS_HREF,
            }))
    return recent


def _jetsam_largest_label(largest: Any) -> str:
    if not isinstance(largest, str):
        return ""
    cleaned = largest.strip()
    if not cleaned:
        return ""
    if cleaned.startswith("com.apple.Virtualization"):
        return "虛擬機（Docker）"
    return str(mask(cleaned))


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
    largest_label = _jetsam_largest_label(detail.get("largest_process"))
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


def _read_crashes(crash_dirs: Sequence[Path | str] | None, now_ts: float) -> tuple[list[tuple[float, dict[str, Any]]], dict[str, Any]]:
    if crash_dirs is None:
        return [], dict(OK)
    readable_dirs, folder_failed = _scan_crash_dirs(crash_dirs)
    if not readable_dirs:
        return [], make_err("讀不到當機紀錄")

    cutoff, entries, unreadable = now_ts - ERROR_WINDOW_SEC, [], 0
    recent_keys: list[tuple[str, int]] = []
    uncached_paths: list[Path] = []
    uncached_keys: dict[str, tuple[str, int]] = {}
    for path in jetsam.report_paths(readable_dirs):
        try:
            file_stat = path.stat()
        except OSError:
            unreadable += 1
            continue
        if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_mtime < cutoff:
            continue
        cache_key = (str(path), file_stat.st_mtime_ns)
        recent_keys.append(cache_key)
        if cache_key not in _JETSAM_CACHE:
            uncached_paths.append(path)
            uncached_keys[str(path)] = cache_key

    if uncached_paths:
        if len(_JETSAM_CACHE) + len(uncached_paths) > _JETSAM_CACHE_LIMIT:
            _JETSAM_CACHE.clear()
        with redirect_stderr(io.StringIO()):
            loaded_by_path = {report["path"]: report for report in jetsam.load_reports(uncached_paths)}
        for path in uncached_paths:
            report = loaded_by_path.get(str(path))
            try:
                _JETSAM_CACHE[uncached_keys[str(path)]] = (
                    jetsam.detail(report, None, jetsam.FALLBACK_TIMEBASE) if report else None
                )
            except (ValueError, KeyError, TypeError, AttributeError):
                _JETSAM_CACHE[uncached_keys[str(path)]] = None

    for cache_key in recent_keys:
        detail = _JETSAM_CACHE.get(cache_key)
        if detail is None:
            unreadable += 1
        elif (row := _jetsam_row(detail)) is not None and row[0] >= cutoff:
            entries.append(row)

    panic_paths = {item for folder in readable_dirs for pat in PANIC_PATTERNS for item in folder.glob(pat)}
    for path in sorted(panic_paths):
        try:
            file_stat = path.stat()
        except OSError:
            unreadable += 1
            continue
        if stat.S_ISREG(file_stat.st_mode) and file_stat.st_mtime >= cutoff:
            at = datetime.fromtimestamp(file_stat.st_mtime, timezone.utc).isoformat()
            entries.append((file_stat.st_mtime, {"kind": "panic", "name": "", "at": at, "reason": "電腦當機重開", "href": SENSORS_HREF}))

    if folder_failed:
        return entries, make_err("讀不到當機紀錄")
    return entries, make_err(f"{unreadable} 份當機報告讀不到") if unreadable else dict(OK)


def _over_limit_entry(key: str, metric: dict[str, Any]) -> dict[str, Any] | None:
    status = metric["status"]
    if status not in ("warn", "critical"):
        return None
    severity = 2 if status == "critical" else 1
    if key == "disk":
        warn, crit, avail_gib = float(metric["limit"] or 90), float(metric["critical_limit"] or 95), metric.get("_available_gib")
        title = f"磁碟 {metric['value']}%，空間危急" if status == "critical" else f"磁碟 {metric['value']}%，快滿了"
        summary = f"已超過 {int(warn)}% 警戒值，目前只剩 {avail_gib:.1f} GiB 可用。" if avail_gib is not None else f"已超過 {int(warn)}% 警戒值，請查看哪些資料夾佔用最多空間。"
        return {
            "score": (severity, (float(metric["value"]) - warn) / max(crit - warn, 1.0), _TIE_ORDER[key]),
            "first": {"status": status, "over_limit": True, "metric": key, "title": title, "summary": summary, "href": DISK_HREF, "action_label": "看磁碟明細"},
        }
    if key == "memory":
        available_pct, avail_gib = float(metric["value"]), metric.get("_available_gib")
        gib_note = f"（{avail_gib:.1f} GiB）" if avail_gib is not None else ""
        return {
            "score": (severity, 1.0 - available_pct / 100.0, _TIE_ORDER[key]),
            "first": {
                "status": status, "over_limit": True, "metric": key,
                "title": "記憶體壓力危急" if status == "critical" else "記憶體壓力偏高",
                "summary": f"目前可用記憶體剩 {round(available_pct)}%{gib_note}，系統可能變慢或強制關閉程式。",
                "href": SENSORS_HREF, "action_label": "看系統監控",
            },
        }
    peak, warn, crit = float(metric["max"]), float(metric["limit"]), float(metric["critical_limit"])
    group_label, limit_hit = metric.get("group_label") or "CPU 核心", int(crit if status == "critical" else warn)
    return {
        "score": (severity, (peak - warn) / max(crit - warn, 1.0), _TIE_ORDER[key]),
        "first": {
            "status": status, "over_limit": True, "metric": key,
            "title": f"溫度 {peak:.0f}°C，過熱" if status == "critical" else f"溫度 {peak:.0f}°C，偏高",
            "summary": f"{group_label}最高溫已達 {peak:.1f}°C，超過 {limit_hit}°C 警戒值，請檢查高負載程式或散熱。",
            "href": SENSORS_HREF, "action_label": "看系統監控",
        },
    }


def _choose_first(metrics: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], int]:
    flagged = [entry for key in ("disk", "memory", "temperature") if (entry := _over_limit_entry(key, metrics[key])) is not None]
    if flagged:
        return max(flagged, key=lambda entry: entry["score"])["first"], len(flagged)
    unreadable = [metrics[key]["label"] for key in ("disk", "memory", "temperature") if metrics[key]["status"] == "unavailable"]
    if len(unreadable) == 3:
        return {"status": "unavailable", "over_limit": False, "metric": None, "title": "讀不到感測器", "summary": "目前無法讀取磁碟、記憶體與溫度，請到管理中心確認系統監控。", "href": SENSORS_HREF, "action_label": "看系統監控"}, 0
    if unreadable:
        href = DISK_HREF if unreadable == ["磁碟"] else SENSORS_HREF
        return {"status": "unavailable", "over_limit": False, "metric": None, "title": "部分項目讀不到", "summary": f"目前讀不到{'、'.join(unreadable)}，其餘項目都在警戒值以內。", "href": href, "action_label": "看磁碟明細" if href == DISK_HREF else "看系統監控"}, 0
    return {"status": "normal", "over_limit": False, "metric": None, "title": "都正常", "summary": "磁碟、記憶體與溫度都在警戒值以內。", "href": SENSORS_HREF, "action_label": "看系統監控"}, 0


def read_health(
    *, read_sensors: Callable[[], dict[str, Any]], read_history: Callable[[int, int, list[str], int], dict[str, Any]],
    read_errors: Callable[[], dict[str, Any]], crash_dirs: Sequence[Path | str] | None = None, now: float | None = None,
) -> dict[str, Any]:
    now_ts = time.time() if now is None else float(now)
    sources = {
        "sensors": make_err("讀不到系統感測器"), "history": make_err("讀不到過去 24 小時紀錄"),
        "errors": make_err("讀不到最近 7 天的錯誤紀錄"), "crashes": make_err("讀不到當機紀錄"),
    }
    sensors_payload: dict[str, Any] | None = None
    try:
        raw_sensors = read_sensors()
        if isinstance(raw_sensors, dict) and raw_sensors.get("status") == "ok":
            sensors_payload, sources["sensors"] = raw_sensors, dict(OK)
    except Exception:
        sensors_payload = None

    disk_metric, memory_metric = _build_disk(sensors_payload), _build_memory(sensors_payload)
    temp_metric, temp_group_id = _build_temperature(sensors_payload)
    wanted_keys = ["disk.used_pct", "mem.available_pct", "temp.cpu", "temp.cpu.max"]
    if temp_group_id != "cpu":
        wanted_keys.extend([f"temp.{temp_group_id}", f"temp.{temp_group_id}.max"])

    history_payload, history_meta = None, None
    try:
        until = int(now_ts)
        raw_history = read_history(until - HISTORY_WINDOW_SEC, until, wanted_keys, HISTORY_MAX_POINTS)
        if isinstance(raw_history, dict) and raw_history.get("status") in ("ok", "empty"):
            history_payload = raw_history
            collector = raw_history.get("collector")
            history_meta = {"hours": 24, "status": raw_history["status"], "collector_running": bool(collector.get("running")) if isinstance(collector, dict) else False}
            sources["history"] = dict(OK)
    except Exception:
        history_payload, history_meta = None, None

    disk_metric["series"] = _extract_series(history_payload, [("max", "disk.used_pct"), ("avg", "disk.used_pct")], "max")
    memory_metric["series"] = _extract_series(history_payload, [("min", "mem.available_pct"), ("avg", "mem.available_pct")], "min")
    temp_metric["series"] = _extract_series(history_payload, [
        ("max", f"temp.{temp_group_id}.max"), ("max", f"temp.{temp_group_id}"),
        ("avg", f"temp.{temp_group_id}.max"), ("avg", f"temp.{temp_group_id}"),
        ("max", "temp.cpu.max"), ("max", "temp.cpu"), ("avg", "temp.cpu.max"), ("avg", "temp.cpu"),
    ], "max")

    parsed_errors: list[tuple[float, dict[str, Any]]] | None = None
    try:
        parsed_errors = _parse_errors(read_errors(), now_ts)
        if parsed_errors is not None:
            sources["errors"] = dict(OK)
    except Exception:
        parsed_errors = None

    try:
        crash_entries, sources["crashes"] = _read_crashes(crash_dirs, now_ts)
    except Exception:
        crash_entries, sources["crashes"] = [], make_err("讀不到當機紀錄")

    if parsed_errors is None and not crash_entries:
        errors_list: list[dict[str, Any]] | None = None
    else:
        combined = sorted([*(parsed_errors or []), *crash_entries], key=lambda pair: pair[0], reverse=True)
        errors_list = [entry for _, entry in combined]

    metrics_internal = {"disk": disk_metric, "memory": memory_metric, "temperature": temp_metric}
    first, over_limit_count = _choose_first(metrics_internal)
    return {
        "read_at": datetime.fromtimestamp(now_ts, timezone.utc).isoformat(), "over_limit_count": over_limit_count, "first": first,
        "metrics": {key: {field: item for field, item in val.items() if not field.startswith("_")} for key, val in metrics_internal.items()},
        "history": history_meta, "errors": errors_list, "sources": sources,
    }
