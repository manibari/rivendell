"""Read-only development console API."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException

_PLATFORM_DIR = str(Path(__file__).resolve().parents[3] / "platform")
if _PLATFORM_DIR not in sys.path:
    sys.path.insert(0, _PLATFORM_DIR)
from console import STATIONS, build_org  # noqa: E402

router = APIRouter()
_default_build_org = build_org
_cache: dict[str, dict[str, Any]] = {}
_project_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
CACHE_TTL_S = 15
OVERVIEW_MAX_WORKERS = 4
STOCK_DEFAULT_LIMIT = 50
STOCK_MAX_LIMIT = 100
NOT_FOUND_MESSAGE = "找不到這個專案"
READ_ERROR_MESSAGE = "無法讀取專案狀態"


def _home() -> Path:
    override = os.environ.get("SK_CONSOLE_HOME")
    if override:
        return Path(override).expanduser().resolve()
    return Path.home().resolve()


def _project_roots(home: Path) -> tuple[Path, ...]:
    return (
        home / "Code" / "Personal",
        home / "Code" / "Chimes",
    )


def _display_name(court_path: Path, fallback: str) -> str:
    try:
        raw = json.loads(court_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return fallback
    if isinstance(raw, dict):
        name = raw.get("project")
        if isinstance(name, str):
            stripped = name.strip()
            if stripped and "/" not in stripped and "\\" not in stripped:
                return stripped
    return fallback


def _discover_projects(home: Path) -> dict[str, dict[str, Any]]:
    discovered: dict[str, dict[str, Any]] = {}
    for root in _project_roots(home):
        if not root.is_dir():
            continue
        try:
            children = sorted(root.iterdir(), key=lambda path: path.name.lower())
        except OSError:
            continue
        for child in children:
            if not child.is_dir():
                continue
            court_path = child / ".sk" / "court.json"
            if not court_path.is_file():
                continue
            project_id = child.name
            if project_id in discovered:
                continue
            discovered[project_id] = {
                "id": project_id,
                "name": _display_name(court_path, project_id),
                "dir": child.resolve(),
            }
    return discovered


def _lock_for(project: str) -> threading.Lock:
    with _locks_guard:
        lock = _project_locks.get(project)
        if lock is None:
            lock = threading.Lock()
            _project_locks[project] = lock
        return lock


def _stock_page(
    stock_meta: dict[str, Any],
    all_items: list[dict[str, Any]],
    *,
    offset: int,
    limit: int,
) -> dict[str, Any]:
    safe_offset = max(0, offset)
    safe_limit = min(max(limit, 1), STOCK_MAX_LIMIT)
    page_items = all_items[safe_offset : safe_offset + safe_limit]
    total = int(stock_meta.get("total", len(all_items)))
    next_offset = safe_offset + len(page_items) if safe_offset + len(page_items) < total else None
    return {
        "total": total,
        "no_session": int(stock_meta.get("no_session", 0)),
        "by_module": list(stock_meta.get("by_module") or []),
        "items": page_items,
        "next": next_offset,
    }


def _build_cached_project(project_dir: Path, home: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if build_org is _default_build_org:
        full = build_org(project_dir, home=home, stock_limit=None)
    else:
        full = build_org(project_dir, home=home)
    stock = full.get("stock") if isinstance(full.get("stock"), dict) else {}
    all_items = list(stock.get("items") or [])
    org = dict(full)
    if isinstance(full.get("stock"), dict):
        org["stock"] = _stock_page(stock, all_items, offset=0, limit=STOCK_DEFAULT_LIMIT)
    return org, all_items


def _get_project_cached(entry: dict[str, Any], home: Path) -> dict[str, Any]:
    project = entry["id"]
    project_dir = str(entry["dir"])
    with _lock_for(project):
        now = time.monotonic()
        with _locks_guard:
            cached = _cache.get(project)
        if cached is None or cached.get("dir") != project_dir or now >= cached.get("until", 0):
            value, stock_items = _build_cached_project(entry["dir"], home)
            cache_entry = {
                "dir": project_dir,
                "value": value,
                "stock_items": stock_items,
                "until": now + CACHE_TTL_S,
            }
            with _locks_guard:
                _cache[project] = cache_entry
            return cache_entry
        return cached


def _get_project_org(entry: dict[str, Any], home: Path) -> dict[str, Any]:
    return _get_project_cached(entry, home)["value"]


def _zero_counts() -> dict[str, int]:
    return {station: 0 for station in STATIONS}


def _failed_sources(reason: str) -> dict[str, dict[str, Any]]:
    failure = {"ok": False, "reason": reason}
    return {
        "court": dict(failure),
        "issues": dict(failure),
        "release": dict(failure),
        "code_runs": dict(failure),
        "runner": dict(failure),
    }


def _build_overview_item(entry: dict[str, Any], home: Path) -> dict[str, Any]:
    counts = _zero_counts()
    try:
        org = _get_project_org(entry, home)
    except Exception:
        return {
            "id": entry["id"],
            "name": entry["name"],
            "counts": counts,
            "needs_owner": 0,
            "stock": {"total": 0, "no_session": 0},
            "sources": _failed_sources(READ_ERROR_MESSAGE),
        }
    for card in org.get("cards", []):
        station = card.get("station")
        if station in counts:
            counts[station] += 1
    stock = org.get("stock") if isinstance(org.get("stock"), dict) else {}
    return {
        "id": entry["id"],
        "name": entry["name"],
        "counts": counts,
        "needs_owner": len(org.get("needs_owner", [])),
        "stock": {
            "total": int(stock.get("total", 0)),
            "no_session": int(stock.get("no_session", 0)),
        },
        "sources": org.get("sources") or _failed_sources(READ_ERROR_MESSAGE),
    }


@router.get("/api/console/projects", tags=["Console"])
def api_console_projects() -> dict[str, Any]:
    projects = _discover_projects(_home())
    return {
        "projects": [
            {"id": entry["id"], "name": entry["name"]}
            for entry in projects.values()
        ],
    }


@router.get("/api/console/overview", tags=["Console"])
def api_console_overview() -> dict[str, Any]:
    home = _home()
    projects = list(_discover_projects(home).values())
    if not projects:
        return {"projects": []}
    max_workers = min(OVERVIEW_MAX_WORKERS, len(projects))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        items = list(executor.map(lambda entry: _build_overview_item(entry, home), projects))
    return {"projects": items}


@router.get("/api/console/{project}/org", tags=["Console"])
def api_console_org(project: str) -> dict[str, Any]:
    home = _home()
    projects = _discover_projects(home)
    entry = projects.get(project)
    if entry is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND_MESSAGE)
    return _get_project_org(entry, home)


@router.get("/api/console/{project}/stock", tags=["Console"])
def api_console_stock(project: str, offset: int = 0, limit: int = STOCK_DEFAULT_LIMIT) -> dict[str, Any]:
    home = _home()
    projects = _discover_projects(home)
    entry = projects.get(project)
    if entry is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND_MESSAGE)
    cached = _get_project_cached(entry, home)
    stock_meta = cached["value"].get("stock") if isinstance(cached["value"].get("stock"), dict) else {}
    return _stock_page(stock_meta, cached["stock_items"], offset=offset, limit=limit)
