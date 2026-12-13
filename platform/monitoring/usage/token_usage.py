"""Token usage read model backed by incremental SQLite facts."""

from __future__ import annotations

from contextlib import closing

import json
import os
import re
import sqlite3
import threading
import time
from collections import defaultdict
from functools import lru_cache
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from monitoring.usage.usage_store import (ROLLUP_VERSION, connect, read_connect,
                                          db_path, ingest_status)

from lib.tokens_codex import (UNKNOWN_CODEX_MODEL, estimate_codex_cost,  # noqa: F401
                              is_codex_model, iter_codex_sessions, parse_codex_session)
from lib.tokens_qwen import is_qwen_model, iter_qwen_sessions
from lib.tokens_gemini import (estimate_gemini_cost, gateway_log_path, is_gemini_model,
                               iter_gemini_sessions, parse_gateway_calls)

PROJECTS_DIR = Path.home() / ".claude" / "projects"
_CACHE_TTL = 60.0  # seconds; refresh merged usage after one minute

# Pricing per million tokens
PRICING: dict[str, dict[str, float]] = {
    "claude-fable-5":               {"input": 10.0, "output": 50.0, "cache_read": 1.0, "cache_create": 12.5},
    "claude-opus-4-8":              {"input": 5.0,  "output": 25.0, "cache_read": 0.5, "cache_create": 6.25},
    "claude-opus-4-7":              {"input": 5.0,  "output": 25.0, "cache_read": 0.5, "cache_create": 6.25},
    "claude-opus-4-7[1m]":          {"input": 5.0,  "output": 25.0, "cache_read": 0.5, "cache_create": 6.25},
    "claude-opus-4-6":              {"input": 5.0,  "output": 25.0, "cache_read": 0.5, "cache_create": 6.25},
    "claude-opus-4-5-20251101":     {"input": 5.0,  "output": 25.0, "cache_read": 0.5, "cache_create": 6.25},
    "claude-opus-4-1":              {"input": 15.0, "output": 75.0, "cache_read": 1.5, "cache_create": 18.75},
    "claude-sonnet-4-5-20250929":   {"input": 3.0,  "output": 15.0, "cache_read": 0.3, "cache_create": 3.75},
    "claude-sonnet-4-6":            {"input": 3.0,  "output": 15.0, "cache_read": 0.3, "cache_create": 3.75},
    "claude-sonnet-5":              {"input": 2.0,  "output": 10.0, "cache_read": 0.2, "cache_create": 2.5},
    "claude-haiku-4-5-20251001":    {"input": 1.0,  "output": 5.0,  "cache_read": 0.1, "cache_create": 1.25},
}
DEFAULT_PRICING = {"input": 15.0, "output": 75.0, "cache_read": 1.5, "cache_create": 18.75}


@dataclass
class DailyUsage:
    date: str
    sessions: int
    messages: int
    tool_calls: int
    tokens_total: int
    cost_usd: float
    cache_tokens: int = 0  # cache_read + cache_create: context re-read, not new work
    models: dict[str, int] = field(default_factory=dict)


@dataclass
class ProjectUsage:
    project: str
    sessions: int
    messages: int
    tool_calls: int
    tokens_total: int
    cost_usd: float
    cache_tokens: int = 0  # cache_read + cache_create: context re-read, not new work


@dataclass
class ModelSummary:
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_create_tokens: int
    cost_usd: float
    source: str = "claude"      # "claude" | "codex" | "qwen" | "gemini"
    billing: str = "api"        # "api" (priced) | "subscription" (cost = API equivalent, not billed)
                                # | "unpriced" (no price recorded, cost 0) | "gateway" (company gateway list-price equivalent)


def model_source(model: str) -> str:
    if is_gemini_model(model):
        return "gemini"
    if is_qwen_model(model):
        return "qwen"
    return "codex" if is_codex_model(model) else "claude"


_BILLING = {"claude": "api", "codex": "subscription", "qwen": "unpriced", "gemini": "gateway"}


def _estimate_cost(model: str, input_t: int, output_t: int,
                   cache_read: int, cache_create: int) -> float:
    if is_qwen_model(model):
        return 0.0
    if is_gemini_model(model):
        return estimate_gemini_cost(model, input_t, output_t, cache_read, cache_create)
    if is_codex_model(model):
        # ChatGPT subscription: this is the OpenAI API list-price equivalent,
        # not an actual bill (2026-09-26, Peter asked for the conversion).
        return estimate_codex_cost(model, input_t, output_t, cache_read, cache_create)
    p = PRICING.get(model, DEFAULT_PRICING)
    return (
        input_t * p["input"] / 1_000_000
        + output_t * p["output"] / 1_000_000
        + cache_read * p["cache_read"] / 1_000_000
        + cache_create * p["cache_create"] / 1_000_000
    )


_CACHE: dict[str, Any] = {"ts": 0.0, "result": None}
_FILTERED_CACHE: dict[tuple[str | None, str | None], tuple[float, FilteredUsage]] = {}
_FILTERED_LOCK = threading.Lock()


def _cached_full_usage() -> "FilteredUsage":
    """Cache all-time SQL results until ingestion advances or the TTL expires."""
    now = time.time()
    status = ingest_status()
    generation = (status["state"], status["files_done"], status["last_run_at"])
    if (_CACHE["result"] is None or now - _CACHE["ts"] > _CACHE_TTL
            or _CACHE.get("generation") != generation):
        _CACHE["result"] = get_filtered_usage()
        _CACHE["ts"] = now
        _CACHE["generation"] = generation
    return _CACHE["result"]


def get_all_time_usage() -> "FilteredUsage":
    """Return cached all-time usage, refreshed when ingestion advances."""
    return _cached_full_usage()


def get_daily_usage(days: int | None = 30) -> list[DailyUsage]:
    """Merge indexed facts with older snapshots, preferring indexed days."""
    full = _cached_full_usage()
    by_date: dict[str, DailyUsage] = {d.date: d for d in full.daily}

    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d") if days else ""
    history = read_daily_history(start_date=cutoff or None)
    for h in history:
        by_date.setdefault(h.date, h)  # JSONL wins on overlap

    results = sorted(by_date.values(), key=lambda x: x.date)
    if cutoff:
        results = [d for d in results if d.date >= cutoff]
    return results


def get_model_summary() -> list[ModelSummary]:
    """Per-model totals from stored usage facts."""
    return list(_cached_full_usage().models)


def get_total_stats() -> dict[str, Any]:
    """High-level totals merged from usage facts and historical snapshots."""
    full = _cached_full_usage()
    history = read_daily_history()
    jsonl_dates = {d.date for d in full.daily}
    history_only = [h for h in history if h.date not in jsonl_dates]

    history_cost = sum(h.cost_usd for h in history_only)
    history_messages = sum(h.messages for h in history_only)
    history_sessions = sum(h.sessions for h in history_only)

    all_dates = sorted({d.date for d in full.daily} | {h.date for h in history})
    first_date = all_dates[0] if all_dates else ""
    last_date = all_dates[-1] if all_dates else ""

    return {
        "total_sessions": full.total_sessions + history_sessions,
        "total_messages": full.total_messages + history_messages,
        "first_session": first_date,
        "last_computed": last_date,
        "total_cost_usd": full.total_cost_usd + history_cost,
        "total_input": sum(m.input_tokens for m in full.models),
        "total_output": sum(m.output_tokens for m in full.models),
        "total_cache_read": sum(m.cache_read_tokens for m in full.models),
    }


# ─── Daily history persistence ──────────────────────────────────────────────
# JSONL files get rotated by Claude Code (~5 weeks back). These functions
# persist completed-day snapshots to SQLite so totals survive rotation.

def _history_db_path() -> Path:
    configured = os.environ.get("RIVENDELL_DB_PATH")
    if configured:
        return Path(configured)
    repo = Path(__file__).resolve().parent.parent.parent.parent
    return repo / "apps" / "dashboard-legacy" / "data" / "rivendell.db"


def upsert_daily_usage(usage: DailyUsage) -> None:
    """Write/overwrite a single day's snapshot to the token_usage table.

    Idempotent: re-running for the same date overwrites. Caller decides
    which days to snapshot (typically: every completed day except today).

    Never shrinks a day (2026-10-05): once some of a day's session files have
    rotated away, the re-parse is smaller than the truth, and the nightly
    snapshot used to overwrite the complete figure with it. A row is only
    replaced when the new tokens_total is at least the stored one; to force a
    correction downward, delete the row first.
    """
    import sqlite3
    db_path = _history_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    details = json.dumps({
        "tool_calls": usage.tool_calls,
        "models": usage.models,
    })
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS token_usage (
                date TEXT PRIMARY KEY,
                sessions INTEGER,
                api_calls INTEGER,
                tokens_total INTEGER,
                cost_usd REAL,
                details_json TEXT
            )
        """)
        conn.execute("""
            INSERT INTO token_usage(date, sessions, api_calls, tokens_total, cost_usd, details_json)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(date) DO UPDATE SET
                sessions=excluded.sessions,
                api_calls=excluded.api_calls,
                tokens_total=excluded.tokens_total,
                cost_usd=excluded.cost_usd,
                details_json=excluded.details_json
            WHERE excluded.tokens_total >= token_usage.tokens_total
        """, (usage.date, usage.sessions, usage.messages,
              usage.tokens_total, usage.cost_usd, details))
        conn.commit()
    finally:
        conn.close()


def upsert_project_usage(day: str, rows: list[tuple[str, int, float]]) -> None:
    """Persist one day's per-project breakdown (project, tokens, cost_usd).

    Why (2026-07-05, Peter): the JSONL session files rotate away after ~5
    weeks, and they are the ONLY source of the per-project split — the daily
    token_usage table stores totals only. Without this table the answer to
    '這些 token 是做了什麼/花在哪個專案' silently disappears for older dates.
    Idempotent per (date, project); the day's rows are replaced wholesale.
    Queryable directly: sqlite3 data/rivendell.db
    'select * from token_project_usage where date=...'
    """
    import sqlite3
    db_path = _history_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS token_project_usage (
                date TEXT NOT NULL,
                project TEXT NOT NULL,
                tokens_total INTEGER,
                cost_usd REAL,
                PRIMARY KEY (date, project)
            )
        """)
        conn.execute("DELETE FROM token_project_usage WHERE date = ?", (day,))
        conn.executemany(
            "INSERT INTO token_project_usage(date, project, tokens_total, cost_usd) VALUES (?, ?, ?, ?)",
            [(day, p, tk, c) for p, tk, c in rows],
        )
        conn.commit()
    finally:
        conn.close()


def read_project_history(start_date: str | None = None,
                         end_date: str | None = None) -> list[dict[str, Any]]:
    """Read per-project daily rows from token_project_usage (oldest first)."""
    import sqlite3
    db_path = _history_db_path()
    if not db_path.exists():
        return []
    conn = sqlite3.connect(str(db_path))
    try:
        q = "SELECT date, project, tokens_total, cost_usd FROM token_project_usage"
        cond, args = [], []
        if start_date:
            cond.append("date >= ?"); args.append(start_date)
        if end_date:
            cond.append("date <= ?"); args.append(end_date)
        if cond:
            q += " WHERE " + " AND ".join(cond)
        q += " ORDER BY date, cost_usd DESC"
        try:
            rows = conn.execute(q, args).fetchall()
        except sqlite3.OperationalError:
            return []
        return [{"date": r[0], "project": r[1], "tokens_total": r[2], "cost_usd": r[3]} for r in rows]
    finally:
        conn.close()


def read_daily_history(start_date: str | None = None,
                       end_date: str | None = None) -> list[DailyUsage]:
    """Read per-day snapshots from token_usage. Empty list if table absent."""
    import sqlite3
    db_path = _history_db_path()
    if not db_path.exists():
        return []
    conn = sqlite3.connect(str(db_path))
    try:
        sql = "SELECT date, sessions, api_calls, tokens_total, cost_usd, details_json FROM token_usage"
        clauses, params = [], []
        if start_date:
            clauses.append("date >= ?")
            params.append(start_date)
        if end_date:
            clauses.append("date <= ?")
            params.append(end_date)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY date"
        try:
            rows = conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return []  # table doesn't exist yet
        results = []
        for date, sessions, api_calls, tokens, cost, details in rows:
            d = json.loads(details) if details else {}
            results.append(DailyUsage(
                date=date, sessions=sessions or 0,
                messages=api_calls or 0,
                tool_calls=d.get("tool_calls", 0),
                tokens_total=tokens or 0, cost_usd=cost or 0.0,
                models=d.get("models", {}),
            ))
        return results
    finally:
        conn.close()


# Keep in sync with SKIP_PARENT_DIRS in bin/sk (cmd_audit's token block) —
# the dashboard and the CLI audit must name projects identically.
# Compared lowercased: macOS paths are case-insensitive, and a machine with
# ~/Code (not ~/code) otherwise rolls every repo up into one 'Code' project.
_SKIP_PARENT_DIRS = {"documents", "projects", "desktop", "repos", "src", "code", "dev",
                     "company", "engineering"}


@lru_cache(maxsize=1)
def _known_repos() -> tuple[str, ...]:
    """Actual top-level repo dir names under ~/code, longest-encoded-first.

    Used to resolve the dash-encoded project dir names unambiguously:
    '-...-code-mops-dbs-apps-analytics' can't be split on dashes alone
    (both '/' and '_' encode to '-'), but prefix-matching against the real
    repo names ('mops_dbs') recovers the right top-level project.
    """
    code = Path.home() / "code"
    try:
        names = [d.name for d in code.iterdir() if d.is_dir()]
    except OSError:
        return ()
    return tuple(sorted(names, key=lambda n: len(re.sub(r"[/_]", "-", n)), reverse=True))


def _dir_to_project_name(dir_name: str) -> str:
    """Convert project dir name to the TOP-LEVEL project name.

    e.g. '-Users-manibari-code-tukey-or-apps-web' → 'tukey-or'
         '-Users-manibari-code-mops-dbs-apps-analytics' → 'mops_dbs'

    Attribution is deliberately rolled up to the top-level repo (2026-07-05,
    Peter): subfolder sessions (apps/web, apps/api, backend, …) fragmented the
    per-project view and made 'where does my money go' unanswerable. The dir
    name encodes the absolute path with '-' replacing both '/' AND '_', so we
    prefix-match against the real dir names under ~/code (longest first)
    instead of splitting on dashes.

    Used as a FALLBACK only — per-line cwd is preferred (_cwd_to_project_name).
    """
    home = str(Path.home())  # e.g. /Users/manibari
    home_prefix = home.replace("/", "-")  # → -Users-manibari
    name = dir_name
    if name.startswith(home_prefix):
        name = name[len(home_prefix):]
        name = name.lstrip("-")
        parts = name.split("-")
        # Drop generic parent dirs (code, Documents, …) before matching
        idx = 0
        while idx < len(parts) and parts[idx].lower() in _SKIP_PARENT_DIRS:
            idx += 1
        remainder = "-".join(parts[idx:])
        if not remainder:
            return name if name else dir_name
        # Resolve against real ~/code repo names (handles '-' vs '_' ambiguity)
        for repo in _known_repos():
            enc = re.sub(r"[/_]", "-", repo)
            if remainder == enc or remainder.startswith(enc + "-"):
                return repo
        # Unknown root (Vault/…, deleted repo): first segment only — no subfolders
        name = parts[idx]
    return name if name else dir_name


def _cwd_to_project_name(cwd: str) -> str:
    """Convert a real cwd path to the TOP-LEVEL project name.

    e.g. '/Users/manibari/code/tukey-or/apps/web' → 'tukey-or'
         '/Users/manibari/code/IC-YMS/backend'   → 'IC-YMS'
         '/Users/manibari/Vault/Peter/Family'    → 'Vault'

    Rolled up to the first segment after the generic parent dirs (2026-07-05,
    Peter): sub-folder sessions (apps/web, backend, …) must attribute to the
    enclosing repo, never appear as their own 'project'. The earlier design
    kept the full sub-path on purpose (finer attribution); that fragmented the
    per-project cost view, so the roll-up now wins.
    """
    if not cwd:
        return ""
    home = str(Path.home())
    if cwd.startswith(home):
        rel = cwd[len(home):].lstrip("/")
        if not rel:
            return Path(cwd).name or ""
        parts = rel.split("/")
        idx = 0
        while idx < len(parts) and parts[idx].lower() in _SKIP_PARENT_DIRS:
            idx += 1
        if idx < len(parts):
            return parts[idx]
        return parts[-1] if parts else ""
    # Path outside home — use last segment
    return Path(cwd).name or cwd


@dataclass
class FilteredUsage:
    """All usage data filtered by inclusive local day range."""
    models: list[ModelSummary]
    projects: list[ProjectUsage]
    daily: list[DailyUsage]
    total_sessions: int
    total_messages: int
    total_cost_usd: float
    total_tokens: int
    # per-source split of the combined totals
    sources: dict[str, dict[str, int | float]] = field(default_factory=dict)
    ingest: dict[str, Any] = field(default_factory=ingest_status)




def get_filtered_usage(date_start: str | None = None,
                       date_end: str | None = None) -> FilteredUsage:
    """Return usage facts from the indexed database for an inclusive day range."""
    key = (str(db_path()), date_start, date_end)
    with _FILTERED_LOCK:
        cached = _FILTERED_CACHE.get(key)
        if cached and time.monotonic() - cached[0] < _CACHE_TTL:
            return cached[1]
        if db_path().exists():
            with closing(read_connect()) as conn:
                try:
                    version = conn.execute("SELECT value FROM ingest_meta WHERE key='usage_rollup_version'").fetchone()
                    tables = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
                                          "AND name IN ('usage_daily', 'usage_day_sessions')").fetchone()[0]
                except sqlite3.OperationalError:
                    version, tables = None, 0
            if version is None or version[0] != ROLLUP_VERSION or tables != 2:
                with closing(connect()):
                    pass
        result = _compute_filtered_usage(date_start, date_end)
        _FILTERED_CACHE[key] = (time.monotonic(), result)
        return result


def _compute_filtered_usage_rows(date_start: str | None = None,
                                 date_end: str | None = None) -> FilteredUsage:
    """Reference calculation directly from usage_rows for rollup verification."""
    return _compute_filtered_usage(date_start, date_end, raw=True)


def _compute_filtered_usage(date_start: str | None,
                            date_end: str | None, raw: bool = False) -> FilteredUsage:
    if not db_path().exists():
        return FilteredUsage([], [], [], 0, 0, 0.0, 0,
                             {src: {"sessions": 0, "messages": 0, "tokens": 0,
                                    "cache_tokens": 0, "cost_usd": 0.0}
                              for src in ("claude", "codex", "qwen", "gemini")})
    clauses, params = [], []
    if date_start:
        clauses.append("day >= ?")
        params.append(date_start)
    if date_end:
        clauses.append("day <= ?")
        params.append(date_end)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    models: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    days: dict[str, dict] = defaultdict(lambda: {"sessions": 0, "messages": 0,
        "tool_calls": 0, "tokens": 0, "cache": 0, "cost": 0.0,
        "models": defaultdict(int)})
    projects: dict[str, dict] = defaultdict(lambda: {"sessions": 0, "messages": 0,
        "tool_calls": 0, "tokens": 0, "cache": 0, "cost": 0.0})
    sources = {src: {"sessions": 0, "messages": 0, "tokens": 0,
                     "cache_tokens": 0, "cost_usd": 0.0}
               for src in ("claude", "codex", "qwen", "gemini")}
    totals = "SUM(input) AS input, SUM(output) AS output, SUM(cache_read) AS cache_read, " \
             "SUM(cache_create) AS cache_create, SUM(tool_calls) AS tool_calls, " \
             "SUM(messages) AS messages"
    def add(slot: dict, row: sqlite3.Row, cost: float) -> None:
        slot["messages"] += row["messages"]
        slot["tool_calls"] += row["tool_calls"]
        slot["tokens"] += row["input"] + row["output"]
        slot["cache"] += row["cache_read"] + row["cache_create"]
        slot["cost"] += cost

    facts = "usage_rows" if raw else "usage_daily"
    sessions = "usage_rows" if raw else "usage_day_sessions"
    try:
        with closing(read_connect()) as conn:
            # Resolve each location once, then let SQLite aggregate each output
            # at its own grain. Session counts stay distinct across models/cwds.
            locations = conn.execute("SELECT DISTINCT project_dir, cwd, source FROM " + facts + where, params).fetchall()
            names = {}
            for r in locations:
                source = "gemini" if r["source"] == "gateway" else r["source"]
                names[(r["project_dir"], r["cwd"], r["source"])] = (
                    _cwd_to_project_name(r["cwd"]) or
                    (_dir_to_project_name(r["project_dir"])
                     if source == "claude" else r["project_dir"]))
            conn.execute("CREATE TEMP TABLE project_names (project_dir TEXT, cwd TEXT, source TEXT, name TEXT, "
                         "PRIMARY KEY(project_dir, cwd, source)) WITHOUT ROWID")
            conn.executemany("INSERT INTO project_names VALUES (?,?,?,?)",
                             ((*key, value) for key, value in names.items()))
            for r in conn.execute("SELECT day, model, source, " + totals + " FROM " + facts + where +
                                  " GROUP BY day, model, source", params):
                for i, value in enumerate((r["input"], r["output"],
                                           r["cache_read"], r["cache_create"])):
                    models[r["model"]][i] += value
                cost = _estimate_cost(r["model"], r["input"], r["output"],
                                      r["cache_read"], r["cache_create"])
                add(days[r["day"]], r, cost)
                days[r["day"]]["models"][r["model"]] += r["input"] + r["output"]
                source = "gemini" if r["source"] == "gateway" else r["source"]
                src = sources[source]
                src["messages"] += r["messages"]
                src["tokens"] += r["input"] + r["output"]
                src["cache_tokens"] += r["cache_read"] + r["cache_create"]
                src["cost_usd"] += cost
            for r in conn.execute("SELECT p.name, u.model, " + totals +
                                  " FROM " + facts + " u JOIN project_names p ON "
                                  "p.project_dir=u.project_dir AND p.cwd=u.cwd AND p.source=u.source" +
                                  where.replace("day", "u.day") + " GROUP BY p.name, u.model", params):
                add(projects[r["name"]], r, _estimate_cost(r["model"], r["input"],
                    r["output"], r["cache_read"], r["cache_create"]))
            # Session markers retain a losing cross-file request's session.
            session_where = where
            if raw:
                session_where += ((" AND " if where else " WHERE ") +
                                  "(messages > 0 OR record_key LIKE 'session:%')")
            project_session_where = session_where.replace("day", "u.day").replace(
                "messages", "u.messages").replace("record_key", "u.record_key")
            for r in conn.execute("SELECT day, COUNT(DISTINCT session_id) AS n FROM " + sessions +
                                  session_where + " GROUP BY day", params):
                days[r["day"]]["sessions"] = r["n"]
            for r in conn.execute("SELECT p.name, COUNT(DISTINCT u.session_id) AS n "
                                  "FROM " + sessions + " u JOIN project_names p ON "
                                  "p.project_dir=u.project_dir AND p.cwd=u.cwd AND p.source=u.source" +
                                  project_session_where + " GROUP BY p.name", params):
                projects[r["name"]]["sessions"] = r["n"]
            for r in conn.execute("SELECT source, COUNT(DISTINCT session_id) AS n FROM " + sessions +
                                  session_where + " GROUP BY source", params):
                source = "gemini" if r["source"] == "gateway" else r["source"]
                sources[source]["sessions"] += r["n"]
            total_sessions = conn.execute("SELECT COUNT(DISTINCT session_id) FROM " + sessions +
                                          session_where, params).fetchone()[0]
    except sqlite3.OperationalError as exc:
        if "no such table: usage_rows" not in str(exc):
            raise
        total_sessions = 0
    model_results = [ModelSummary(model, *numbers,
        _estimate_cost(model, *numbers), model_source(model),
        _BILLING[model_source(model)]) for model, numbers in models.items()]
    model_results.sort(key=lambda m: m.input_tokens + m.output_tokens, reverse=True)
    project_results = [ProjectUsage(name, value["sessions"], value["messages"],
        value["tool_calls"], value["tokens"], round(value["cost"], 12), value["cache"])
        for name, value in projects.items()]
    project_results.sort(key=lambda p: p.cost_usd, reverse=True)
    daily_results = [DailyUsage(day, value["sessions"], value["messages"],
        value["tool_calls"], value["tokens"], round(value["cost"], 12), value["cache"],
        dict(value["models"])) for day, value in sorted(days.items())]
    for source in sources.values():
        source["cost_usd"] = round(source["cost_usd"], 12)
    return FilteredUsage(model_results, project_results, daily_results,
        total_sessions, sum(v["messages"] for v in days.values()),
        sum(m.cost_usd for m in model_results),
        sum(m.input_tokens + m.output_tokens for m in model_results), sources)


def get_project_usage() -> list[ProjectUsage]:
    return list(_cached_full_usage().projects)

def _parse_codex(path: Path, fallback_project: str) -> dict:
    return parse_codex_session(path, fallback_project, _cwd_to_project_name)


def _parse_qwen(path: Path, fallback_project: str) -> dict:
    """Codex parser, with request keys prefixed `qwen:` for the source split."""
    agg = parse_codex_session(path, fallback_project, _cwd_to_project_name)
    for day in agg.values():
        for p in day.values():
            for req in p.get("requests", []):
                req["key"] = "qwen:" + req["key"].removeprefix("codex:")
    return agg


def _parse_gemini(path: Path, fallback_project: str) -> dict:
    agg = parse_codex_session(path, fallback_project, _cwd_to_project_name)
    for day in agg.values():
        for project in day.values():
            for req in project.get("requests", []):
                req["key"] = "gemini:" + req["key"].removeprefix("codex:")
    return agg


def _parse_gateway(path: Path, fallback_project: str) -> dict:
    return parse_gateway_calls(path, fallback_project)


def _parse_jsonl_granular(path: Path, fallback_project: str) -> dict:
    from monitoring.usage.usage_ingest import aggregate_file
    return aggregate_file(path, "claude", fallback_project, _cwd_to_project_name)
