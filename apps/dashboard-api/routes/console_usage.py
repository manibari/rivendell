"""Owner-only usage summary. Never refresh a project from GitHub here."""
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from routes import console
from console.usage import read_usage
from lib.tokens import get_project_source_usage
from lib.tokens_quota import get_quota

router = APIRouter(dependencies=[Depends(console._require_owner)])


def _catalog(home):
    discovered, _ = console._discover_projects(home)
    entries = {**console._load_registered_projects(home), **discovered}
    with console._locks_guard:
        cache = console._cache.copy()
    catalog = {}
    for project, entry in entries.items():
        cached = cache.get(project, {})
        if cached.get("dir") != str(entry["dir"]):
            cached = {}
        board = cached.get("value", {})
        repo = board.get("repo")
        if not repo:
            try:
                path = entry["dir"] / ".sk/court.json"
                repo = json.loads(path.read_text(encoding="utf-8"))["repo"]
            except (OSError, ValueError, KeyError, TypeError):
                continue
        if isinstance(repo, str) and repo:
            cards = [*board.get("cards", []), *cached.get("stock_items", [])]
            cards.extend(dict(card, gate=19) for card in board.get("closed") or [])
            catalog[repo.lower()] = (project, cards)
    return catalog


@router.get("/api/console/usage")
def api_console_usage():
    return read_usage(console._home(), datetime.now(timezone.utc), get_quota,
                      get_project_source_usage, _catalog)
