"""Read-only development console API."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import stat
import sys
import threading
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from auth import FORBIDDEN, get_current_user

_PLATFORM_DIR = str(Path(__file__).resolve().parents[3] / "platform")
if _PLATFORM_DIR not in sys.path:
    sys.path.insert(0, _PLATFORM_DIR)
from console import STATIONS, build_org  # noqa: E402
from console.sources import mask, parse_iso_timestamp  # noqa: E402


def _require_owner(request: Request) -> dict[str, Any]:
    user = get_current_user(request)
    if user.get("role") != "owner":
        raise HTTPException(status_code=403, detail=FORBIDDEN)
    return user


router = APIRouter(dependencies=[Depends(_require_owner)])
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
DIR_READ_ERROR_MESSAGE = "無法讀取專案目錄"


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


def _display_path(path: Path, home: Path) -> str:
    text = str(path)
    home_str = str(home)
    if home_str and text.startswith(home_str):
        text = "~" + text[len(home_str):]
    return str(mask(text))


def _display_name(court_path: Path, fallback: str) -> str:
    try:
        raw = json.loads(court_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return str(mask(fallback))
    if isinstance(raw, dict):
        name = raw.get("project")
        if isinstance(name, str):
            stripped = name.strip()
            if stripped and "/" not in stripped and "\\" not in stripped:
                return str(mask(stripped))
    return str(mask(fallback))


def _load_registered_projects(home: Path) -> dict[str, dict[str, Any]]:
    registry_path = home / ".claude" / "projects.json"
    try:
        raw = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    registered: dict[str, dict[str, Any]] = {}
    for name, item in raw.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(item, dict):
            continue
        project_id = name.strip()
        if project_id in (".", "..") or "/" in project_id or "\\" in project_id:
            continue
        repo_raw = item.get("repo")
        if not isinstance(repo_raw, str) or not repo_raw.strip():
            continue
        try:
            repo_dir = Path(repo_raw.strip()).expanduser().resolve()
        except (OSError, ValueError):
            continue
        court_path = repo_dir / ".sk" / "court.json"
        registered[project_id] = {
            "id": project_id,
            "name": _display_name(court_path, project_id),
            "dir": repo_dir,
        }
    return registered


def _resolve_project(project: str, home: Path) -> dict[str, Any] | None:
    if not project or project in (".", "..") or "/" in project or "\\" in project:
        return None
    discovered, _ = _discover_projects(home)
    if project in discovered:
        return discovered[project]
    registered = _load_registered_projects(home)
    if project in registered:
        return registered[project]
    for entry in registered.values():
        if entry["dir"].name == project:
            return {**entry, "id": project}
    return None


def _discover_projects(home: Path) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    discovered: dict[str, dict[str, Any]] = {}
    problems: list[dict[str, str]] = []
    for root in _project_roots(home):
        try:
            root_stat = root.stat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            problems.append({"path": _display_path(root, home), "reason": DIR_READ_ERROR_MESSAGE})
            continue
        if not stat.S_ISDIR(root_stat.st_mode):
            continue
        try:
            children = sorted(root.iterdir(), key=lambda path: path.name.lower())
        except OSError:
            problems.append({"path": _display_path(root, home), "reason": DIR_READ_ERROR_MESSAGE})
            continue
        for child in children:
            try:
                child_stat = child.stat()
            except FileNotFoundError:
                continue
            except OSError:
                problems.append({"path": _display_path(child, home), "reason": DIR_READ_ERROR_MESSAGE})
                continue
            if not stat.S_ISDIR(child_stat.st_mode):
                continue
            court_path = child / ".sk" / "court.json"
            try:
                court_stat = court_path.stat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                problems.append({"path": _display_path(child, home), "reason": DIR_READ_ERROR_MESSAGE})
                continue
            if not stat.S_ISREG(court_stat.st_mode):
                continue
            project_id = child.name
            if project_id in discovered:
                continue
            discovered[project_id] = {
                "id": project_id,
                "name": _display_name(court_path, project_id),
                "dir": child.resolve(),
            }
    return discovered, problems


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
        "live_no_label": int(stock_meta.get("live_no_label", 0)),
        "by_module": list(stock_meta.get("by_module") or []),
        "items": page_items,
        "next": next_offset,
    }


def _build_cached_project(project_dir: Path, home: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if build_org is _default_build_org:
        full = build_org(project_dir, home=home, stock_limit=None, include_gates=True)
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
            finished_at = time.monotonic()
            cache_entry = {
                "dir": project_dir,
                "value": value,
                "stock_items": stock_items,
                "until": finished_at + CACHE_TTL_S,
            }
            with _locks_guard:
                _cache[project] = cache_entry
            return cache_entry
        return cached


def _get_project_org(entry: dict[str, Any], home: Path) -> dict[str, Any]:
    value = _get_project_cached(entry, home)["value"]
    return {k: v for k, v in value.items() if k != "closed"}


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


def _source_ok(sources: dict[str, Any], key: str) -> bool:
    entry = sources.get(key)
    return isinstance(entry, dict) and bool(entry.get("ok"))


def _build_overview_item(entry: dict[str, Any], home: Path) -> dict[str, Any]:
    try:
        org = _get_project_org(entry, home)
    except Exception:
        return {
            "id": entry["id"],
            "name": entry["name"],
            "counts": None,
            "needs_owner": 0,
            "stock": None,
            "sources": _failed_sources(READ_ERROR_MESSAGE),
        }
    sources = org.get("sources") if isinstance(org.get("sources"), dict) else _failed_sources(READ_ERROR_MESSAGE)
    # The overview counts only legacy stations.
    station_sources = _failed_sources("")
    sources = {k: v for k, v in sources.items() if k in station_sources}
    if not _source_ok(sources, "court") or not _source_ok(sources, "issues"):
        return {
            "id": entry["id"],
            "name": entry["name"],
            "counts": None,
            "needs_owner": len(org.get("needs_owner", [])),
            "stock": None,
            "sources": sources,
        }
    counts = _zero_counts()
    for card in org.get("cards", []):
        station = card.get("station")
        if station in counts and card.get("state19") != "暫緩":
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
            "live_no_label": int(stock.get("live_no_label", 0)),
        },
        "sources": sources,
    }


@router.get("/api/console/projects", tags=["Console"])
def api_console_projects() -> dict[str, Any]:
    projects, problems = _discover_projects(_home())
    return {
        "projects": [
            {"id": entry["id"], "name": entry["name"]}
            for entry in projects.values()
        ],
        "problems": problems,
    }


@router.get("/api/console/overview", tags=["Console"])
def api_console_overview() -> dict[str, Any]:
    home = _home()
    discovered, problems = _discover_projects(home)
    projects = list(discovered.values())
    if not projects:
        return {"projects": [], "problems": problems}
    max_workers = min(OVERVIEW_MAX_WORKERS, len(projects))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        items = list(executor.map(lambda entry: _build_overview_item(entry, home), projects))
    return {"projects": items, "problems": problems}


@router.get("/api/console/{project}/org", tags=["Console"])
def api_console_org(project: str) -> dict[str, Any]:
    home = _home()
    entry = _resolve_project(project, home)
    if entry is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND_MESSAGE)
    return _get_project_org(entry, home)


@router.get("/api/console/{project}/stock", tags=["Console"])
def api_console_stock(project: str, offset: int = 0, limit: int = STOCK_DEFAULT_LIMIT) -> dict[str, Any]:
    home = _home()
    entry = _resolve_project(project, home)
    if entry is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND_MESSAGE)
    cached = _get_project_cached(entry, home)
    org_value = cached["value"]
    stock_meta = org_value.get("stock") if isinstance(org_value.get("stock"), dict) else {}
    page = _stock_page(stock_meta, cached["stock_items"], offset=offset, limit=limit)
    page["read_at"] = org_value.get("read_at")
    page["sources"] = org_value.get("sources") or _failed_sources(READ_ERROR_MESSAGE)
    return page


def _project_cards(project: str):
    home = _home()
    entry = _resolve_project(project, home)
    if entry is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND_MESSAGE)
    cached = _get_project_cached(entry, home)
    org = cached["value"]
    return org, [*org["cards"], *cached["stock_items"]]


@router.get("/api/console/{project}/cards", tags=["Console"])
def api_console_cards(project: str) -> dict[str, Any]:
    org, cards = _project_cards(project)
    fields = ("project", "read_at", "sources", "version", "live_version", "main_version",
              "opened_7d", "done_7d", "closed_7d")
    result = {field: org.get(field) for field in fields}
    closed = org.get("closed")
    fields = ("number", "id", "title", "url", "closed_at")
    result["closed"] = None if closed is None else [{k: card[k] for k in fields} for card in closed]
    result["cards"] = []
    for card in cards:
        summary = {k: v for k, v in card.items() if k not in ("history", "session_id")}
        history = card.get("history")
        summary["last"] = history[-1] if history else None
        result["cards"].append(summary)
    return result


@router.get("/api/console/{project}/cards/{number}", tags=["Console"])
def api_console_card(project: str, number: int) -> dict[str, Any]:
    org, cards = _project_cards(project)
    for card in [*cards, *(org.get("closed") or [])]:
        if card["number"] == number:
            detail = {**card, "sources": org["sources"], "read_at": org["read_at"]}
            if "closed_at" in card:
                start = parse_iso_timestamp(card["created_at"])
                end = parse_iso_timestamp(card["closed_at"])
                detail["open_minutes"] = (
                    int((end - start) // 60) if start is not None and end is not None and end >= start else None
                )
            return detail
    if not _source_ok(org["sources"], "issues"):
        raise HTTPException(status_code=503, detail="讀不到 GitHub 的票")
    raise HTTPException(status_code=404, detail="找不到這張票")
