"""SQLite storage for incremental token usage facts."""

from __future__ import annotations

from contextlib import closing

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ROLLUP_VERSION = "1"


def rebuild_rollups(conn: sqlite3.Connection) -> None:
    """Recreate both aggregate grains from the authoritative facts."""
    with conn:
        conn.execute("DELETE FROM usage_daily")
        conn.execute("DELETE FROM usage_day_sessions")
        conn.execute("""INSERT INTO usage_daily
            SELECT day, source, model, project_dir, cwd, COUNT(*),
                   SUM(input), SUM(output), SUM(cache_read), SUM(cache_create),
                   SUM(tool_calls), SUM(messages)
            FROM usage_rows GROUP BY day, source, model, project_dir, cwd""")
        conn.execute("""INSERT INTO usage_day_sessions
            SELECT day, source, project_dir, cwd, session_id, COUNT(*)
            FROM usage_rows WHERE messages > 0 OR record_key LIKE 'session:%'
            GROUP BY day, source, project_dir, cwd, session_id""")
        conn.execute("INSERT INTO ingest_meta(key, value) VALUES ('usage_rollup_version', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (ROLLUP_VERSION,))


def _rollup_triggers(conn: sqlite3.Connection) -> None:
    columns = "day, source, model, project_dir, cwd"
    metrics = "input, output, cache_read, cache_create, tool_calls, messages"
    keys = " AND ".join(f"{column}=OLD.{column}" for column in columns.split(", "))
    session_keys = " AND ".join(f"{column}=OLD.{column}" for column in
                                ("day", "source", "project_dir", "cwd", "session_id"))
    insert = f"""INSERT INTO usage_daily ({columns}, row_count, {metrics})
        VALUES (NEW.day, NEW.source, NEW.model, NEW.project_dir, NEW.cwd, 1,
                NEW.input, NEW.output, NEW.cache_read, NEW.cache_create,
                NEW.tool_calls, NEW.messages)
        ON CONFLICT({columns}) DO UPDATE SET
        row_count=row_count+1, """ + ", ".join(
            f"{column}={column}+excluded.{column}" for column in metrics.split(", ")) + ";"
    insert += """INSERT INTO usage_day_sessions
        SELECT NEW.day, NEW.source, NEW.project_dir, NEW.cwd, NEW.session_id, 1
        WHERE NEW.messages > 0 OR NEW.record_key LIKE 'session:%'
        ON CONFLICT(day, source, project_dir, cwd, session_id)
        DO UPDATE SET row_count=row_count+1;"""
    delete = "UPDATE usage_daily SET row_count=row_count-1, " + ", ".join(
        f"{column}={column}-OLD.{column}" for column in metrics.split(", ")) + f" WHERE {keys};"
    delete += f"DELETE FROM usage_daily WHERE row_count=0 AND {keys};"
    delete += f"""UPDATE usage_day_sessions SET row_count=row_count-1
        WHERE {session_keys} AND (OLD.messages > 0 OR OLD.record_key LIKE 'session:%');
        DELETE FROM usage_day_sessions WHERE row_count=0 AND {session_keys};"""
    conn.execute(f"CREATE TRIGGER IF NOT EXISTS usage_rollup_insert AFTER INSERT ON usage_rows BEGIN {insert} END")
    conn.execute(f"CREATE TRIGGER IF NOT EXISTS usage_rollup_delete AFTER DELETE ON usage_rows BEGIN {delete} END")
    conn.execute(f"CREATE TRIGGER IF NOT EXISTS usage_rollup_update AFTER UPDATE ON usage_rows BEGIN {delete} {insert} END")


def db_path() -> Path:
    configured = os.environ.get("RIVENDELL_USAGE_DB_PATH")
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parents[3] / "apps/dashboard-legacy/data/usage.db"


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    try:
        return _prepare(conn)
    except BaseException:
        conn.close()
        raise


def _prepare(conn: sqlite3.Connection) -> sqlite3.Connection:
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
    missing = any(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                               (name,)).fetchone() is None
                  for name in ("usage_daily", "usage_day_sessions"))
    conn.execute("""CREATE TABLE IF NOT EXISTS usage_daily (
        day TEXT NOT NULL, source TEXT NOT NULL, model TEXT NOT NULL,
        project_dir TEXT NOT NULL, cwd TEXT NOT NULL, row_count INTEGER NOT NULL,
        input INTEGER NOT NULL, output INTEGER NOT NULL, cache_read INTEGER NOT NULL,
        cache_create INTEGER NOT NULL, tool_calls INTEGER NOT NULL,
        messages INTEGER NOT NULL,
        PRIMARY KEY(day, source, model, project_dir, cwd)) WITHOUT ROWID""")
    conn.execute("""CREATE TABLE IF NOT EXISTS usage_day_sessions (
        day TEXT NOT NULL, source TEXT NOT NULL, project_dir TEXT NOT NULL,
        cwd TEXT NOT NULL, session_id TEXT NOT NULL, row_count INTEGER NOT NULL,
        PRIMARY KEY(day, source, project_dir, cwd, session_id)) WITHOUT ROWID""")
    conn.execute("CREATE INDEX IF NOT EXISTS usage_daily_location_idx "
                 "ON usage_daily(project_dir, cwd, source, day)")
    conn.execute("CREATE INDEX IF NOT EXISTS usage_sessions_location_idx "
                 "ON usage_day_sessions(project_dir, cwd, source, day)")
    # Triggers first: a row that another writer adds after this point updates the rollups, and a
    # rebuild below (one transaction; SQLite has one writer) recounts every row already present.
    _rollup_triggers(conn)
    version = conn.execute("SELECT value FROM ingest_meta WHERE key='usage_rollup_version'").fetchone()
    if missing or version is None or version[0] != ROLLUP_VERSION:
        rebuild_rollups(conn)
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
