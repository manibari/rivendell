"""Official subscription quota vs token usage, per account and reset window.

The quota is the server's number and the one that actually runs out; token
counts are local and exact. This module lines them up:

  - accounts used, with first / last sighting, plan, latest reading, reset time
    and remaining quota
  - per reset window: quota % at the first and last reading, the tokens spent
    between them (four disjoint categories), and tokens per 1% of quota
  - per weekly cycle: an estimate from its ten largest clean local 1% steps

Quota readings:
  - Codex: every rollout token_count event carries rate_limits.primary
    (used_percent, window_minutes, resets_at). The account is the login seen at
    that moment (tokens_accounts.codex_account_at), not the session's creator:
    after a login switch a running session is charged to the new account.
  - Claude: only the statusLine sees rate_limits; skills/platform/token-quota-log
    appends every change to CLAUDE_QUOTA_LOG. No history before it was installed.

Cost bounds. Codex rollouts are parsed whole once and cached by (mtime, size)
(~2s for the full history). Claude logs are far larger (GBs a week), so they are
read only from the start of the earliest still-open window, incrementally, in a
    child process; a window's result is stored in SQLite so a finished window is
never recomputed. Requests only read the cache and never parse.
"""

from __future__ import annotations

import bisect
import fcntl
import json
import os
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from lib import tokens_accounts as accounts
from lib.tokens import PROJECTS_DIR, _history_db_path
from lib.tokens_codex import CODEX_SESSION_DIRS, _usage_delta
from lib.tokens_quota_advice import advise
from lib.tokens_quota_attribution import attribute_rows
from lib.tokens_timeline import _epoch, _seek_offset

CLAUDE_QUOTA_LOG = Path.home() / ".claude" / "usage-quota" / "claude-rate-limits.jsonl"
CLAUDE_WINDOWS = {"five_hour": 300, "seven_day": 10080}
WEEK_MIN = 10080
ESTIMATE_TOP_STEPS = 10
CLAUDE_LOOKBACK_S = 8 * 86400   # never parse Claude logs further back than this
REFRESH_S = 60
IDLE_HIDE_S = 30 * 86400   # an account unused this long is not listed
_FIELDS = ("input", "output", "cache_read", "cache_create")


@dataclass
class Reading:
    source: str
    account: str
    window_min: int
    resets_at: int     # rounded to the hour: the window key (server jitters it by seconds)
    at: float
    used: float
    plan: str = ""
    reset_exact: float = 0.0   # the server's own value, for display


@dataclass
class _ClaudeTail:
    inode: int = 0
    offset: int = 0
    covered_from: float = 0.0
    rows: dict[str, tuple] = field(default_factory=dict)   # key -> (at, in, out, cr, cc, model)


_codex_cache: dict[str, tuple[float, int, list, list]] = {}
_claude_tails: dict[str, _ClaudeTail] = {}
_lock = threading.Lock()
_started = False


# ── storage ─────────────────────────────────────────────────────────────

def _connect() -> sqlite3.Connection:
    path = _history_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS token_quota_window (
            source TEXT NOT NULL,
            account_id TEXT NOT NULL,
            window_min INTEGER NOT NULL,
            resets_at INTEGER NOT NULL,
            plan TEXT NOT NULL DEFAULT '',
            first_at REAL NOT NULL,
            last_at REAL NOT NULL,
            used_from REAL NOT NULL,
            used_to REAL NOT NULL,
            readings INTEGER NOT NULL,
            input INTEGER NOT NULL,
            output INTEGER NOT NULL,
            cache_read INTEGER NOT NULL,
            cache_create INTEGER NOT NULL,
            reset_exact REAL,
            PRIMARY KEY (source, account_id, window_min, resets_at)
        )
    """)
    # Added after the table first shipped (2026-10-04); older DBs lack it.
    columns = {row[1] for row in conn.execute("PRAGMA table_info(token_quota_window)")}
    if "reset_exact" not in columns:
        conn.execute("ALTER TABLE token_quota_window ADD COLUMN reset_exact REAL")
    # Single 1% steps (2026-10-07): the same account burns quota on other
    # computers too, so the whole-window average underestimates; keep the
    # per-step median and how many clean steps fed it.
    if "step_tokens_per_percent" not in columns:
        conn.execute("ALTER TABLE token_quota_window ADD COLUMN step_tokens_per_percent REAL")
    if "clean_steps" not in columns:
        conn.execute("ALTER TABLE token_quota_window ADD COLUMN clean_steps INTEGER NOT NULL DEFAULT 0")
    # Per-model split (2026-10-08): which model spent each clean 1% step and
    # the total tokens per model, so the weekly estimate can be split by model.
    if "step_ratios_by_model" not in columns:
        conn.execute("ALTER TABLE token_quota_window ADD COLUMN step_ratios_by_model TEXT NOT NULL DEFAULT '{}'")
    if "step_ratios" not in columns:
        conn.execute("ALTER TABLE token_quota_window ADD COLUMN step_ratios TEXT NOT NULL DEFAULT '[]'")
    if "model_tokens" not in columns:
        conn.execute("ALTER TABLE token_quota_window ADD COLUMN model_tokens TEXT NOT NULL DEFAULT '{}'")
    conn.execute("""CREATE TABLE IF NOT EXISTS token_quota_meta (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        computed_at INTEGER,
        error TEXT
    )""")
    return conn


def _write_meta(computed_at: int | None, error: str | None) -> None:
    with _connect() as conn:
        conn.execute("""INSERT INTO token_quota_meta (id, computed_at, error)
            VALUES (1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                computed_at = COALESCE(excluded.computed_at, token_quota_meta.computed_at),
                error = excluded.error""", (computed_at, error))


def _read_meta() -> tuple[int | None, str | None]:
    try:
        with _connect() as conn:
            row = conn.execute(
                "SELECT computed_at, error FROM token_quota_meta WHERE id = 1").fetchone()
    except sqlite3.Error:
        return None, None
    return (row[0], row[1]) if row else (None, None)


# ── Codex ───────────────────────────────────────────────────────────────

def _parse_codex(path: Path) -> tuple[list[Reading], list[tuple]]:
    """Readings and per-event token deltas (at, account, in, out, cr, cc, model) of one rollout."""
    readings: list[Reading] = []
    usage: list[tuple] = []
    account, prev, model = "", {}, ""
    with open(path, "rb") as f:
        for raw in f:
            if b'"session_meta"' in raw and not account:
                try:
                    account = (json.loads(raw).get("payload") or {}).get("creator_account_id") or ""
                except json.JSONDecodeError:
                    pass
                continue
            # turn_context carries the model of the current turn; remember it so
            # the usage rows that follow are tagged (a file can switch models).
            if b'"turn_context"' in raw:
                try:
                    model = (json.loads(raw).get("payload") or {}).get("model") or ""
                except json.JSONDecodeError:
                    pass
                continue
            if b'"token_count"' not in raw and b"usage_limit_exceeded" not in raw:
                continue
            try:
                entry = json.loads(raw)
            except json.JSONDecodeError:
                continue
            payload = entry.get("payload") or {}
            at = _epoch(entry.get("timestamp", ""))
            if at is None:
                continue
            # A refused request writes no rate_limits reading, only this error
            # event; it means the account's window is fully used, so record it as
            # a 100% reading with no window yet (window_min == 0 marks a hit).
            if b"usage_limit_exceeded" in raw:
                error = payload.get("error") or {}
                if payload.get("type") in ("task_complete", "error") and \
                        error.get("codex_error_info") == "usage_limit_exceeded":
                    readings.append(Reading("codex", account, 0, 0, at, 100.0))
                continue
            if payload.get("type") != "token_count":
                continue
            total = (payload.get("info") or {}).get("total_token_usage")
            if total:
                d = _usage_delta(prev, total)
                prev = total
                cached, write = d["cached_input_tokens"], d["cache_write_input_tokens"]
                fresh = max(0, d["input_tokens"] - cached - write)
                if fresh or d["output_tokens"] or cached or write:
                    usage.append((at, account, fresh, d["output_tokens"], cached, write, model))
            limits = payload.get("rate_limits") or {}
            primary = limits.get("primary") or {}
            if primary.get("used_percent") is not None and primary.get("resets_at"):
                readings.append(Reading(
                    "codex", account, int(primary.get("window_minutes") or 0),
                    _hour(primary["resets_at"]), at, float(primary["used_percent"]),
                    limits.get("plan_type") or "", float(primary["resets_at"])))
    return readings, usage


def _codex_all() -> tuple[list[Reading], list[tuple]]:
    readings: list[Reading] = []
    usage: list[tuple] = []
    seen = set()
    for root in CODEX_SESSION_DIRS:
        if not root.is_dir():
            continue
        for path in root.rglob("*.jsonl"):
            key = str(path)
            try:
                st = path.stat()
            except OSError:
                continue
            seen.add(key)
            hit = _codex_cache.get(key)
            if not hit or hit[0] != st.st_mtime or hit[1] != st.st_size:
                try:
                    r, u = _parse_codex(path)
                except OSError:
                    continue
                hit = _codex_cache[key] = (st.st_mtime, st.st_size, r, u)
            readings += hit[2]
            usage += hit[3]
    for key in [k for k in _codex_cache if k not in seen]:
        del _codex_cache[key]
    # The cache keeps the creator id; attribution is applied per call so a new
    # login sighting re-labels old rows without reparsing.
    if not readings and not usage:
        return readings, usage
    since = min([r.at for r in readings] + [u[0] for u in usage])
    spans = accounts.intervals("codex", since)
    readings = [replace(r, account=accounts.codex_account_at(spans, r.at, r.account))
                for r in readings]
    usage = [(u[0], accounts.codex_account_at(spans, u[0], u[1]), *u[2:]) for u in usage]
    # A limit-hit reading (window_min == 0) has no window of its own yet. Attach
    # it to the still-open window of the same account; if none is open (no
    # earlier reading, or that window already reset) it is dropped, so no
    # window_min == 0 reading can ever reach _windows.
    hits = [r for r in readings if r.window_min == 0]
    if hits:
        real = [r for r in readings if r.window_min > 0]
        kept = []
        for h in hits:
            earlier = [r for r in real if r.account == h.account and r.at <= h.at]
            if not earlier:
                continue
            latest = max(earlier, key=lambda r: r.at)
            if (latest.reset_exact or latest.resets_at) > h.at:
                kept.append(replace(h, window_min=latest.window_min, resets_at=latest.resets_at,
                                    plan=latest.plan, reset_exact=latest.reset_exact))
        readings = real + kept
    return readings, usage


# ── Claude ──────────────────────────────────────────────────────────────

def _claude_readings(with_corrections: bool = False) -> list[Reading] | tuple[list[Reading], dict]:
    out: list[Reading] = []
    try:
        lines = CLAUDE_QUOTA_LOG.read_text(encoding="utf-8").splitlines()
    except OSError:
        return (out, {}) if with_corrections else out
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    corrections = {}
    for row in attribute_rows(rows):
        for name, window_min in CLAUDE_WINDOWS.items():
            limit = (row.get("limits") or {}).get(name) or {}
            if limit.get("used_percentage") is None or not limit.get("resets_at"):
                continue
            if row.get("relabeled"):
                corrections[(window_min, _hour(limit["resets_at"]),
                             row.get("original_account_id") or "")] = (row.get("account_id") or "",
                                                                row.get("plan") or "")
            out.append(Reading("claude", row.get("account_id") or "", window_min,
                               _hour(limit["resets_at"]), float(row["ts"]),
                               float(limit["used_percentage"]), row.get("plan") or "",
                               reset_exact=float(limit["resets_at"])))
    return (out, corrections) if with_corrections else out


def _claude_usage(since: float) -> list[tuple]:
    """(at, account, in, out, cr, cc, model) for every Claude request since `since`."""
    rows: dict[str, tuple] = {}
    if PROJECTS_DIR.is_dir():
        for path in PROJECTS_DIR.rglob("*.jsonl"):
            try:
                st = path.stat()
            except OSError:
                continue
            if st.st_mtime < since:
                continue
            tail = _advance_claude(path, st, since)
            for key, rec in tail.rows.items():
                if rec[0] >= since:
                    rows.setdefault(key, rec)
    spans = accounts.intervals("claude", since)
    return [(r[0], accounts.account_at(spans, r[0]) or "", *r[1:]) for r in rows.values()]


def _advance_claude(path: Path, st, since: float) -> _ClaudeTail:
    key = str(path)
    tail = _claude_tails.get(key)
    if (tail is None or tail.inode != st.st_ino or st.st_size < tail.offset
            or since < tail.covered_from):
        tail = _claude_tails[key] = _ClaudeTail(inode=st.st_ino, covered_from=since)
        with open(path, "rb") as f:
            tail.offset = _seek_offset(f, st.st_size, since)
    with open(path, "rb") as f:
        f.seek(tail.offset)
        for raw in f:
            if not raw.endswith(b"\n"):
                break  # a row still being written; read it next time
            tail.offset += len(raw)
            if b'"usage"' not in raw:
                continue
            try:
                entry = json.loads(raw)
            except json.JSONDecodeError:
                continue
            msg = entry.get("message") or {}
            usage = msg.get("usage") if isinstance(msg, dict) else None
            at = _epoch(entry.get("timestamp", ""))
            if not usage or at is None:
                continue
            # <synthetic> is not a real model; treat it as unknown.
            model = msg.get("model") or ""
            if model == "<synthetic>":
                model = ""
            # Same dedup rule as tokens_timeline: one request, last row wins.
            rid = entry.get("requestId") or msg.get("id") or f"{key}:{tail.offset}"
            tail.rows[rid] = (at, usage.get("input_tokens", 0) or 0,
                              usage.get("output_tokens", 0) or 0,
                              usage.get("cache_read_input_tokens", 0) or 0,
                              usage.get("cache_creation_input_tokens", 0) or 0,
                              model)
    if tail.rows and min(r[0] for r in tail.rows.values()) < since:
        tail.rows = {k: r for k, r in tail.rows.items() if r[0] >= since}
    return tail


# ── windows ─────────────────────────────────────────────────────────────

def _hour(epoch: float) -> int:
    return int(round(float(epoch) / 3600) * 3600)


def _windows(readings: list[Reading], usage: list[tuple]) -> list[dict]:
    """One row per (source, account, window length, reset): quota moved vs tokens spent."""
    groups: dict[tuple, list[Reading]] = {}
    for r in readings:
        groups.setdefault((r.source, r.account, r.window_min, r.resets_at), []).append(r)
    by_account: dict[str, list[tuple]] = {}
    for u in usage:
        by_account.setdefault(u[1], []).append(u)
    # Per account: sorted times and running token totals, so the tokens in any
    # (t0, t1] are two bisects, not a scan of the full history per step. Per
    # model too, so a clean 1% step can be attributed to the model that spent it.
    timeline: dict[str, tuple[list[float], list[int], dict[str, list[int]]]] = {}
    for acct_id, rows in by_account.items():
        rows.sort(key=lambda u: u[0])
        n = len(rows)
        totals, running = [0] * (n + 1), 0
        for i, u in enumerate(rows, 1):
            running += sum(u[2:6])
            totals[i] = running
        # Per-model prefix sums, aligned to the same row indices as `totals`,
        # so tokens for one model in (t0, t1] are two bisects per model.
        models: list[str] = []
        for u in rows:
            if u[6] not in models:
                models.append(u[6])
        per_model: dict[str, list[int]] = {}
        for m in models:
            series, run = [0] * (n + 1), 0
            for i, u in enumerate(rows, 1):
                if u[6] == m:
                    run += sum(u[2:6])
                series[i] = run
            per_model[m] = series
        timeline[acct_id] = ([u[0] for u in rows], totals, per_model)

    def tokens_between(acct_id: str, t0: float, t1: float) -> int:
        times, totals = timeline.get(acct_id, ([], [0], {}))[0:2]
        return totals[bisect.bisect_right(times, t1)] - totals[bisect.bisect_right(times, t0)]

    def model_tokens_between(acct_id: str, t0: float, t1: float) -> dict[str, int]:
        times, _, per_model = timeline.get(acct_id, ([], [0], {}))
        i0, i1 = bisect.bisect_right(times, t0), bisect.bisect_right(times, t1)
        out: dict[str, int] = {}
        for model, series in per_model.items():
            v = series[i1] - series[i0]
            if v:
                out[model] = v
        return out
    out = []
    for (source, account, window_min, resets_at), rs in groups.items():
        rs.sort(key=lambda r: r.at)
        first, last = rs[0], rs[-1]
        sums = dict.fromkeys(_FIELDS, 0)
        for u in by_account.get(account, ()):
            if first.at < u[0] <= last.at:
                for name, value in zip(_FIELDS, u[2:6]):
                    sums[name] += value
        # Several sessions report stale quota values, so readings go up and
        # down; only a new high is a real step, and the local tokens between
        # the old high and the new one are what spent that step.
        hi, hi_at = first.used, first.at
        ratios: list[float] = []
        clean_steps = 0
        ratios_by_model: dict[str, list[int]] = {}
        model_tokens: dict[str, int] = {}
        for r in rs[1:]:
            if r.used <= hi:
                continue
            tokens = tokens_between(account, hi_at, r.at)
            delta = r.used - hi
            mt_by_model = model_tokens_between(account, hi_at, r.at)
            # Rows with no model ("") count in the totals but are not a model.
            mt_by_model.pop("", None)
            for model, mt in mt_by_model.items():
                model_tokens[model] = model_tokens.get(model, 0) + mt
            if 0 < delta <= 1.5 and tokens > 0:
                clean_steps += 1
                ratios.append(tokens / delta)
                for model, mt in mt_by_model.items():
                    if mt / tokens >= 0.8:
                        ratios_by_model.setdefault(model, []).append(int(mt / delta))
            hi, hi_at = r.used, r.at
        out.append({
            "source": source, "account_id": account, "window_min": window_min,
            "resets_at": resets_at, "reset_exact": last.reset_exact or resets_at,
            "plan": last.plan, "first_at": first.at,
            "last_at": last.at, "used_from": first.used, "used_to": last.used,
            "readings": len(rs), **sums,
            "step_tokens_per_percent": int(statistics.median(ratios)) if len(ratios) >= 5 else None,
            "clean_steps": clean_steps,
            "step_ratios": [int(v) for v in ratios],
            "step_ratios_by_model": {m: [int(v) for v in vals]
                                     for m, vals in ratios_by_model.items()},
            "model_tokens": model_tokens,
        })
    return out


def _store(rows: list[dict], replace_source: str | None = None) -> None:
    """Upsert window rows. `replace_source` drops that source's rows first: Codex
    is recomputed from its full history each time, so a row whose attribution
    changed must not linger under the old account."""
    cols = ("source", "account_id", "window_min", "resets_at", "reset_exact", "plan",
            "first_at", "last_at",
            "used_from", "used_to", "readings", *_FIELDS,
            "step_tokens_per_percent", "clean_steps",
            "step_ratios", "step_ratios_by_model", "model_tokens")
    with _connect() as conn:
        if replace_source:
            conn.execute("DELETE FROM token_quota_window WHERE source = ?", (replace_source,))
        if not rows:
            return
        conn.executemany(
            f"INSERT OR REPLACE INTO token_quota_window({', '.join(cols)}) "
            f"VALUES ({', '.join('?' * len(cols))})",
            [tuple(json.dumps(r[c]) if c in ("step_ratios", "step_ratios_by_model", "model_tokens")
                   else r[c] for c in cols) for r in rows])


def _repair_claude_accounts(corrections: dict, now: float) -> None:
    """Move stored closed windows to attributed accounts, preserving usage totals."""
    with _connect() as conn:
        conn.row_factory = sqlite3.Row
        for (window_min, reset, old_account), (new_account, new_plan) in corrections.items():
            if old_account == new_account:
                continue
            key = ("claude", old_account, window_min, reset)
            old = conn.execute("SELECT * FROM token_quota_window WHERE source = ? "
                               "AND account_id = ? AND window_min = ? AND resets_at = ?", key).fetchone()
            if old is None or (old["reset_exact"] or reset) > now:
                continue
            target = conn.execute("SELECT * FROM token_quota_window WHERE source = ? "
                                  "AND account_id = ? AND window_min = ? AND resets_at = ?",
                                  ("claude", new_account, window_min, reset)).fetchone()
            if target is None:
                conn.execute("UPDATE token_quota_window SET account_id = ?, plan = ? WHERE source = ? "
                             "AND account_id = ? AND window_min = ? AND resets_at = ?",
                             (new_account, new_plan, *key))
                continue
            merged = dict(target)
            merged["first_at"] = min(target["first_at"], old["first_at"])
            merged["last_at"] = max(target["last_at"], old["last_at"])
            merged["used_from"] = min(target["used_from"], old["used_from"])
            merged["used_to"] = max(target["used_to"], old["used_to"])
            for column in ("readings", "input", "output", "cache_read", "cache_create", "clean_steps"):
                merged[column] = (target[column] or 0) + (old[column] or 0)
            ratios = json.loads(target["step_ratios"] or "[]") + json.loads(old["step_ratios"] or "[]")
            merged["step_ratios"] = json.dumps(ratios)
            merged["step_tokens_per_percent"] = statistics.median(ratios) if ratios else None
            for column in ("step_ratios_by_model", "model_tokens"):
                values = json.loads(target[column] or "{}")
                for model, amount in json.loads(old[column] or "{}").items():
                    if column == "model_tokens":
                        values[model] = values.get(model, 0) + amount
                    else:
                        values.setdefault(model, []).extend(amount)
                merged[column] = json.dumps(values)
            conn.execute("DELETE FROM token_quota_window WHERE source = ? AND "
                         "account_id = ? AND window_min = ? AND resets_at = ?", key)
            columns = tuple(merged)
            conn.execute(f"INSERT OR REPLACE INTO token_quota_window ({', '.join(columns)}) "
                         f"VALUES ({', '.join('?' for _ in columns)})",
                         tuple(merged[column] for column in columns))


def refresh(now: float | None = None) -> None:
    """Recompute open windows from the logs and store them. Runs in the background."""
    now = time.time() if now is None else now
    codex_readings, codex_usage = _codex_all()
    # A closed Claude window keeps the result stored while it was open: its logs
    # are no longer read, so recomputing it now would store zero tokens.
    all_claude_readings, corrections = _claude_readings(with_corrections=True)
    claude_readings = [r for r in all_claude_readings if r.resets_at > now]
    claude_usage = []
    if claude_readings:
        since = min(r.at for r in claude_readings)
        claude_usage = _claude_usage(max(since, now - CLAUDE_LOOKBACK_S))
    _store(_windows(codex_readings, codex_usage), replace_source="codex")
    with _connect() as conn:
        conn.execute("DELETE FROM token_quota_window WHERE source = ? AND "
                     "(reset_exact > ? OR (reset_exact IS NULL AND resets_at > ?))",
                     ("claude", now, now))
    _store(_windows(claude_readings, claude_usage))
    _repair_claude_accounts(corrections, now)


# ── read side ───────────────────────────────────────────────────────────

def _stored_windows() -> list[dict]:
    try:
        with _connect() as conn:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute(
                "SELECT * FROM token_quota_window ORDER BY resets_at DESC")]
    except sqlite3.Error:
        return []


def _sightings() -> dict[tuple[str, str], list[float]]:
    try:
        with accounts._connect() as conn:
            rows = conn.execute(
                "SELECT source, account_id, MIN(observed_from), MAX(observed_to) "
                "FROM token_account_log GROUP BY source, account_id").fetchall()
    except sqlite3.Error:
        return {}
    return {(s, a): [lo, hi] for s, a, lo, hi in rows}


def _json_obj(value: Any) -> dict:
    """Decode a stored JSON object column; bad or NULL values become {}."""
    if value is None or value == "":
        return {}
    try:
        obj = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return {}
    return obj if isinstance(obj, dict) else {}


def _json_list(value: Any) -> list:
    """Decode a stored JSON list column; bad or NULL values become []."""
    if value is None or value == "":
        return []
    try:
        obj = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return []
    return obj if isinstance(obj, list) else []


def _cycle_estimate(w: dict) -> dict | None:
    """Estimate a single weekly cycle from its largest clean local steps."""
    by_model_ratios = w["step_ratios_by_model"]
    ratios = w["step_ratios"]
    if not ratios:
        ratios = [value for series in by_model_ratios.values() for value in series]
    if ratios:
        top = sorted(ratios, reverse=True)[:ESTIMATE_TOP_STEPS]
        per_percent = int(statistics.median(top))
        basis, steps, rough = "top_steps", len(top), len(top) < ESTIMATE_TOP_STEPS
    elif w["tokens_per_percent"] is not None and w["used_to"] - w["used_from"] >= 10:
        per_percent = w["tokens_per_percent"]
        basis, steps, rough = "average", 0, True
    else:
        return None
    by_model = []
    for model, series in by_model_ratios.items():
        if len(series) < 5:
            continue
        top = sorted(series, reverse=True)[:ESTIMATE_TOP_STEPS]
        value = int(statistics.median(top))
        by_model.append({"model": model, "per_percent": value,
                         "week_tokens": value * 100, "steps": len(top),
                         "rough": len(top) < ESTIMATE_TOP_STEPS})
    by_model.sort(key=lambda e: (-w["model_tokens"].get(e["model"], 0), e["model"]))
    return {"per_percent": per_percent, "week_tokens": per_percent * 100,
            "basis": basis, "steps": steps, "rough": rough,
            "model": w["main_model"], "by_model": by_model}


def get_quota(now: float | None = None) -> dict[str, Any]:
    """Accounts with their latest quota reading, plus every reset window."""
    now = time.time() if now is None else now
    computed_at, error = _read_meta()
    windows = _stored_windows()
    names = accounts.labels()
    seen = _sightings()
    acct: dict[tuple[str, str], dict] = {}
    for w in windows:
        key = (w["source"], w["account_id"])
        a = acct.setdefault(key, {"source": key[0], "account_id": key[1] or None,
                                  "label": names.get(key) if key[1] else None,
                                  "plan": "", "first_seen": w["first_at"],
                                  "last_seen": w["last_at"], "quota": {}})
        a["first_seen"] = min(a["first_seen"], w["first_at"])
        a["last_seen"] = max(a["last_seen"], w["last_at"])
        latest = a["quota"].get(str(w["window_min"]))
        if latest is None or w["last_at"] > latest["read_at"]:
            exact = w.get("reset_exact") or w["resets_at"]
            reset = exact <= now
            a["quota"][str(w["window_min"])] = {
                "used_percent": 0.0 if reset else w["used_to"],
                "remaining_percent": 100.0 if reset else max(0.0, 100 - w["used_to"]),
                "resets_at": exact, "read_at": w["last_at"],
                "reset_since_read": reset,
                # where this window's readings start, for the burn rate
                "window_first_at": w["first_at"], "window_used_from": w["used_from"],
            }
            if w["plan"]:
                a["plan"] = w["plan"]
    for key, (lo, hi) in seen.items():
        a = acct.setdefault(key, {"source": key[0], "account_id": key[1],
                                  "label": names.get(key), "plan": "",
                                  "first_seen": lo, "last_seen": hi, "quota": {}})
        a["first_seen"] = min(a["first_seen"], lo)
        a["last_seen"] = max(a["last_seen"], hi)
    for w in windows:
        tokens = sum(w[f] for f in _FIELDS)
        moved = w["used_to"] - w["used_from"]
        w["tokens"] = tokens
        w["label"] = names.get((w["source"], w["account_id"])) if w["account_id"] else None
        w["tokens_per_percent"] = round(tokens / moved) if moved > 0 else None
        # Whole-window average kept as is; the step median is the estimate that
        # ignores quota moved by other computers, and the split between them.
        step = w.get("step_tokens_per_percent")
        w["step_tokens_per_percent"] = step
        w["clean_steps"] = w.get("clean_steps") or 0
        # Per-model step ratios and tokens, stored as JSON text (may be NULL or
        # malformed in an old row); decode to dicts so the client gets objects.
        w["step_ratios_by_model"] = _json_obj(w.get("step_ratios_by_model"))
        w["step_ratios"] = _json_list(w.get("step_ratios"))
        model_tokens = _json_obj(w.get("model_tokens"))
        w["model_tokens"] = model_tokens
        w["main_model"] = (max(model_tokens, key=lambda m: model_tokens[m])
                           if model_tokens else None)
        if step is None:
            w["local_percent"] = None
            w["other_percent"] = None
        else:
            local_percent = round(tokens / step, 1)
            w["local_percent"] = local_percent
            w["other_percent"] = round(max(0.0, moved - local_percent), 1)
        w["week_estimate"] = _cycle_estimate(w) if w["window_min"] == WEEK_MIN else None
    by_account: dict[tuple, list[dict]] = {}
    for w in windows:
        by_account.setdefault((w["source"], w["account_id"]), []).append(w)
    for a in acct.values():
        current = [w for w in by_account.get((a["source"], a["account_id"] or ""), ())
                   if w["window_min"] == WEEK_MIN
                   and (w.get("reset_exact") or w["resets_at"]) > now]
        latest = max(current, key=lambda w: w["last_at"], default=None)
        a["week_estimate"] = latest["week_estimate"] if latest else None
        a["week_estimate_resets_at"] = (
            latest.get("reset_exact") or latest["resets_at"]) if latest else None
    # Accounts idle for over a month are left off the panel and the advice;
    # their data stays, so using one again brings it straight back.
    shown = [a for a in acct.values() if a["last_seen"] >= now - IDLE_HIDE_S]
    advise(shown, now)
    return {
        "generated_at": int(now),
        "computed_at": computed_at,
        "error": error,
        "claude_log_present": CLAUDE_QUOTA_LOG.exists(),
        "hidden_idle_accounts": len(acct) - len(shown),
        "accounts": sorted(shown, key=lambda a: -a["last_seen"]),
        "windows": windows,
    }


def _run_once() -> None:
    lock_path = Path(str(_history_db_path()) + ".quota.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        try:
            refresh()
            _write_meta(int(time.time()), None)
        except Exception as exc:
            _write_meta(None, f"配額更新失敗：{type(exc).__name__}: {exc}")


def _run_forever(parent: int) -> None:
    """Refresh every REFRESH_S in one long-lived child, so the per-file parse cache
    (_codex_cache, the Claude tails) stays warm. Exit when the API process is gone."""
    while os.getppid() == parent:
        _run_once()
        time.sleep(REFRESH_S)


def _loop() -> None:
    python_path = os.pathsep.join([str(Path(__file__).resolve().parents[2]), *sys.path])
    code = ("import os; os.nice(10); "
            "from monitoring.usage.token_quota import _run_forever; "
            f"_run_forever({os.getpid()})")
    while True:
        child = subprocess.Popen([sys.executable, "-c", code],
                                 env={**os.environ, "PYTHONPATH": python_path},
                                 start_new_session=True)
        child.wait()
        time.sleep(REFRESH_S)


def start_refresher() -> None:
    """Launch one quota refresh child at a time from a daemon thread."""
    global _started
    with _lock:
        if _started:
            return
        _started = True

    threading.Thread(target=_loop, name="token-quota-launcher", daemon=True).start()
