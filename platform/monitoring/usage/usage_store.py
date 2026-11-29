"""SQLite storage for incremental token usage facts."""

from __future__ import annotations

from contextlib import closing

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def db_path() -> Path:
    configured = os.environ.get("RIVENDELL_USAGE_DB_PATH")
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parents[3] / "apps/dashboard-legacy/data/usage.db"


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""CREATE TABLE IF NOT EXISTS usage_rows (
        source TEXT NOT NULL, record_key TEXT NOT NULL UNIQUE,
        file_path TEXT NOT NULL, ts TEXT NOT NULL, day TEXT NOT NULL,
        session_id TEXT NOT NULL, cwd TEXT NOT NULL, project_dir TEXT NOT NULL,
        model TEXT NOT NULL, input INTEGER NOT NULL, output INTEGER NOT NULL,
        cache_read INTEGER NOT NULL, cache_create INTEGER NOT NULL,
        tool_calls INTEGER NOT NULL, messages INTEGER NOT NULL)""")
    conn.execute("CREATE INDEX IF NOT EXISTS usage_day_idx ON usage_rows(day)")
    conn.execute("CREATE INDEX IF NOT EXISTS usage_source_day_idx ON usage_rows(source, day)")
    conn.execute("CREATE INDEX IF NOT EXISTS usage_session_idx ON usage_rows(session_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS usage_location_day_idx "
                 "ON usage_rows(project_dir, cwd, source, day)")
    conn.execute("CREATE INDEX IF NOT EXISTS usage_aggregate_idx ON usage_rows "
                 "(day, model, source, input, output, cache_read, cache_create, tool_calls, messages)")
    conn.execute("""CREATE TABLE IF NOT EXISTS ingest_files (
        path TEXT PRIMARY KEY, inode INTEGER NOT NULL, size INTEGER NOT NULL,
        offset INTEGER NOT NULL, mtime REAL NOT NULL, parser_state TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS ingest_meta (
        key TEXT PRIMARY KEY, value TEXT NOT NULL)""")
    return conn


def read_connect() -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path()}?mode=ro", uri=True, timeout=1)
    conn.row_factory = sqlite3.Row
    return conn


def ingest_status() -> dict:
    path = db_path()
    if not path.exists():
        return {"state": "catching_up", "files_done": 0,
                "files_total": 0, "last_run_at": None}
    try:
        with closing(read_connect()) as conn:
            values = dict(conn.execute("SELECT key, value FROM ingest_meta").fetchall())
    except sqlite3.OperationalError:
        values = {}
    done = int(values.get("files_done", 0))
    total = int(values.get("files_total", 0))
    return {"state": "ok" if values.get("state") == "ok" else "catching_up",
            "files_done": done, "files_total": total,
            "last_run_at": values.get("last_run_at")}


def write_status(conn: sqlite3.Connection, **values: object) -> None:
    for key, value in values.items():
        conn.execute("INSERT INTO ingest_meta(key, value) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (key, str(value)))


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()
