"""Read system health for the development console without recomputing metrics."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
import sys
import time
from typing import Any, Callable, Collection, Sequence

from .crashes import ERROR_WINDOW_SEC, SENSORS_HREF, read_crashes
from .sources import OK, make_err, parse_iso_timestamp

_PLATFORM_DIR = str(Path(__file__).resolve().parents[1])
_MONITORING_DIR = str(Path(__file__).resolve().parents[1] / "monitoring")
for _extra_dir in (_PLATFORM_DIR, _MONITORING_DIR):
    if _extra_dir not in sys.path:
        sys.path.insert(0, _extra_dir)
from agent_fleet import agent_registry  # noqa: E402
from system.sensors import TEMP_CRIT_C, TEMP_WARN_C  # noqa: E402

HISTORY_WINDOW_SEC, HISTORY_MAX_POINTS = 86400, 120
DISK_HREF, ERRORS_HREF = "/ops/health/disk", "/ops/health/errors"
_VALID_LEVELS = ("normal", "warn", "critical")
_TIE_ORDER = {"disk": 3, "memory": 2, "temperature": 1}
_OTHER_SCHEDULE, _ERROR_REASON = "其他排程", "排程執行時有錯誤訊息"
_LOG_DATE_SPLIT_RE = re.compile(r"-\d{4}-(?:\d{2}-\d{2}|W\d{2})(?:-|$)")
_AGENT_LABEL_RE = re.compile(r"^com\.sk\.agent\.[^.]+\.(.+)$")
_AGENTS_CACHE: tuple[str, int, frozenset[str]] | None = None


def _repo_project_name() -> str:
    repo_root = Path(__file__).resolve().parents[2]
    marker = repo_root / ".git"
    if marker.is_file():
        try:
            line = marker.read_text(encoding="utf-8").strip()
        except OSError:
            line = ""
        if line.startswith("gitdir: "):
            gitdir = Path(line[8:])
            parts = (gitdir if gitdir.is_absolute() else repo_root / gitdir).resolve().parts
            for idx in range(len(parts) - 2):
                if parts[idx:idx + 2] == (".git", "worktrees"):
                    return Path(*parts[:idx]).name
    return repo_root.name


def load_own_agents() -> frozenset[str]:
    global _AGENTS_CACHE
    project_name = _repo_project_name()
    registry_dir = Path(__file__).resolve().parents[1] / "agent_fleet" / "registry"
    try:
        dir_mtime_ns = registry_dir.stat().st_mtime_ns
    except OSError:
        conf_path = Path(__file__).resolve().parents[2] / "agents" / "agents.conf"
        names: set[str] = set()
        try:
            for raw_line in conf_path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = [part.strip() for part in line.split("|")]
                if len(parts) >= 2 and parts[1] == project_name and (match := _AGENT_LABEL_RE.match(parts[0])):
                    names.add(match.group(1))
        except OSError:
            return frozenset()
        return frozenset(names)

    if _AGENTS_CACHE is not None and _AGENTS_CACHE[:2] == (str(registry_dir), dir_mtime_ns):
        return _AGENTS_CACHE[2]
    names = set()
    for md_path in sorted(registry_dir.glob("*.md")):
        if md_path.name == "TEMPLATE.md":
            continue
        try:
            agent = agent_registry.parse_registry_file(md_path)
        except (OSError, ValueError):
            continue
        if agent.name and agent.project == project_name:
            names.add(agent.name)
    result = frozenset(names)
    _AGENTS_CACHE = (str(registry_dir), dir_mtime_ns, result)
    return result


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _gib(bytes_value: Any) -> float | None:
    numeric = _number(bytes_value)
    return None if numeric is None else round(numeric / 1024**3, 1)


def _format_limit_label(warn_val: int | None, crit_val: int | None, unit: str) -> str | None:
    parts = ([f"警戒 {warn_val}{unit}"] if warn_val is not None else []) + ([f"危險 {crit_val}{unit}"] if crit_val is not None else [])
    return "，".join(parts) if parts else None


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
    warn_int, crit_int = (int(warn) if warn is not None else None), (int(crit) if crit is not None else None)
    return {
        **base, "status": level, "value": int(used_percent) if used_percent.is_integer() else round(used_percent, 1),
        "detail": detail, "limit": warn_int, "critical_limit": crit_int,
        "limit_label": _format_limit_label(warn_int, crit_int, "%"), "_available_gib": avail_gib,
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
    base = _base_metric(
        "溫度", "°C", "讀不到溫度感測器", SENSORS_HREF, avg=None, max=None, group_label=None,
        limit=TEMP_WARN_C, critical_limit=TEMP_CRIT_C, limit_label=_format_limit_label(TEMP_WARN_C, TEMP_CRIT_C, "°C"),
    )
    temps = sensors_payload.get("temperatures") if isinstance(sensors_payload, dict) else None
    if not isinstance(temps, dict):
        return base, "cpu"
    warn_c, crit_c = _number(temps.get("warn_c")), _number(temps.get("critical_c"))
    warn_limit = int(warn_c) if warn_c is not None else TEMP_WARN_C
    crit_limit = int(crit_c) if crit_c is not None else TEMP_CRIT_C
    limit_label = _format_limit_label(warn_limit, crit_limit, "°C")
    raw_groups = temps.get("groups")
    groups = [grp for grp in (raw_groups if isinstance(raw_groups, list) else []) if isinstance(grp, dict) and _number(grp.get("max")) is not None]
    if not groups:
        return {**base, "limit": warn_limit, "critical_limit": crit_limit, "limit_label": limit_label}, "cpu"

    hottest = max(groups, key=lambda grp: float(grp["max"]))
    cpu_group = next((grp for grp in groups if grp.get("id") == "cpu"), None)
    peak = float(hottest["max"])
    status = "critical" if peak >= crit_limit else "warn" if peak >= warn_limit else "normal"
    primary = hottest if status != "normal" else (cpu_group or hottest)
    raw_id = primary.get("id")
    primary_id = raw_id.strip() if isinstance(raw_id, str) and raw_id.strip() else ""
    primary_label = str(primary.get("label") or "CPU 核心")
    primary_avg, primary_max = _number(primary.get("avg")), float(primary["max"])
    detail = f"{primary_label}平均 {primary_avg:.1f}°C，最高 {primary_max:.1f}°C" if primary_avg is not None else f"{primary_label}最高 {primary_max:.1f}°C"
    return {
        **base, "status": status, "value": round(primary_max, 1), "avg": round(primary_avg, 1) if primary_avg is not None else None,
        "max": round(primary_max, 1), "group_label": primary_label, "detail": detail,
        "limit": warn_limit, "critical_limit": crit_limit, "limit_label": limit_label,
    }, primary_id


def _error_task_name(raw_name: Any, known_agents: Collection[str]) -> str:
    if not isinstance(raw_name, str):
        return _OTHER_SCHEDULE
    cleaned = raw_name.strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or not cleaned.endswith("-error.log"):
        return _OTHER_SCHEDULE
    task = _LOG_DATE_SPLIT_RE.split(cleaned[:-len("-error.log")], maxsplit=1)[0]
    return task if task in known_agents else _OTHER_SCHEDULE


def _parse_errors(raw_errors: Any, now_ts: float, known_agents: Collection[str]) -> tuple[list[tuple[float, dict[str, Any]]] | None, dict[str, Any]]:
    if not isinstance(raw_errors, dict) or not isinstance(raw_errors.get("errors"), list) or raw_errors.get("available") is False:
        return None, make_err("讀不到最近 7 天的錯誤紀錄")
    raw_unreadable = raw_errors.get("unreadable", 0)
    unreadable = raw_unreadable if isinstance(raw_unreadable, int) and not isinstance(raw_unreadable, bool) and raw_unreadable > 0 else 0
    cutoff, recent = now_ts - ERROR_WINDOW_SEC, []
    # Keep stat failures and legacy counts. Future entries are flagged below.
    unreadable_mtimes = raw_errors.get("unreadable_mtimes")
    if isinstance(unreadable_mtimes, list):
        for mtime in unreadable_mtimes:
            ts = parse_iso_timestamp(mtime)
            if unreadable and ts is not None and not cutoff <= ts <= now_ts:
                unreadable -= 1
    for item in raw_errors["errors"]:
        if not isinstance(item, dict):
            unreadable += 1
            continue
        parsed_ts = parse_iso_timestamp(item.get("mtime"))
        if parsed_ts is None or parsed_ts > now_ts:
            unreadable += 1
            continue
        if parsed_ts < cutoff:
            continue
        recent.append((parsed_ts, {
            "kind": "error", "name": _error_task_name(item.get("name"), known_agents),
            "at": str(item.get("mtime")), "reason": _ERROR_REASON, "href": ERRORS_HREF,
        }))
    return recent, make_err(f"{unreadable} 份錯誤紀錄讀不到") if unreadable else dict(OK)


def _over_limit_entry(key: str, metric: dict[str, Any]) -> dict[str, Any] | None:
    status = metric["status"]
    if status not in ("warn", "critical"):
        return None
    severity = 2 if status == "critical" else 1
    limit_word = "危險值" if status == "critical" else "警戒值"
    if key == "disk":
        warn, crit, avail_gib = float(metric["limit"] or 90), float(metric["critical_limit"] or 95), metric.get("_available_gib")
        limit_hit = int(crit if status == "critical" else warn)
        title = f"磁碟 {metric['value']}%，空間危急" if status == "critical" else f"磁碟 {metric['value']}%，快滿了"
        summary = f"已超過{limit_word} {limit_hit}%，目前只剩 {avail_gib:.1f} GiB 可用。" if avail_gib is not None else f"已超過{limit_word} {limit_hit}%，請查看哪些資料夾佔用最多空間。"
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
            "summary": f"{group_label}最高溫 {peak:.1f}°C，超過{limit_word} {limit_hit}°C，請檢查高負載程式或散熱。",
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
    read_errors: Callable[[], dict[str, Any]], crash_dirs: Sequence[Path | str] | None = None,
    now: float | None = None, known_agents: Collection[str] | None = None,
) -> dict[str, Any]:
    fixed_now = None if now is None else float(now)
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
    wanted_keys = ["disk.used_pct", "mem.available_pct"]
    if temp_group_id:
        wanted_keys.extend([f"temp.{temp_group_id}", f"temp.{temp_group_id}.max"])

    history_payload, history_meta = None, None
    try:
        until = int(time.time() if fixed_now is None else fixed_now)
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
    temp_candidates = [
        ("max", f"temp.{temp_group_id}.max"), ("max", f"temp.{temp_group_id}"),
        ("avg", f"temp.{temp_group_id}.max"), ("avg", f"temp.{temp_group_id}"),
    ] if temp_group_id else []
    temp_metric["series"] = _extract_series(history_payload, temp_candidates, "max")

    active_agents = load_own_agents() if known_agents is None else frozenset(known_agents)
    raw_errors: Any = None
    errors_read_ok = False
    try:
        raw_errors = read_errors()
        errors_read_ok = True
    except Exception:
        errors_read_ok = False

    try:
        crash_entries, sources["crashes"] = read_crashes(crash_dirs, fixed_now)
    except Exception:
        crash_entries, sources["crashes"] = [], make_err("讀不到當機紀錄")

    now_ts = time.time() if fixed_now is None else fixed_now
    parsed_errors: list[tuple[float, dict[str, Any]]] | None = None
    if errors_read_ok:
        try:
            parsed_errors, sources["errors"] = _parse_errors(raw_errors, now_ts, active_agents)
        except Exception:
            parsed_errors = None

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
