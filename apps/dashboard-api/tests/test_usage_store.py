"""Indexed usage queries over isolated facts."""
from contextlib import closing
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import LIB_DIR  # noqa: F401
from lib import tokens
from monitoring.usage import usage_ingest
from monitoring.usage.usage_store import connect


class UsageStoreTest(unittest.TestCase):
    def test_fixture_corpus_matches_legacy_merge(self):
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, RIVENDELL_USAGE_DB_PATH=str(Path(tmp) / "usage.db")):
            root = Path(tmp)
            projects = root / "projects"
            claude_dir = projects / "fixture"
            claude_dir.mkdir(parents=True)
            claude = claude_dir / "session.jsonl"
            claude.write_text(json.dumps({"timestamp": "2026-11-10T01:00:00Z", "requestId": "r1",
                "sessionId": "claude-s1", "cwd": "/tmp/fixture", "message": {"role": "assistant",
                "model": "claude-opus-4-6", "content": [{"type": "tool_use", "id": "t1"}],
                "usage": {"input_tokens": 2, "output_tokens": 3}}}) + "\n")
            def rollout(model, session):
                return "".join(json.dumps(row) + "\n" for row in (
                    {"timestamp": "2026-11-10T01:00:00Z", "type": "session_meta",
                     "payload": {"id": session, "cwd": "/tmp/fixture", "model": model}},
                    {"timestamp": "2026-11-10T01:00:01Z", "type": "response_item",
                     "payload": {"type": "function_call"}},
                    {"timestamp": "2026-11-10T01:00:02Z", "type": "event_msg",
                     "payload": {"type": "token_count", "info": {"total_token_usage": {
                         "input_tokens": 20, "output_tokens": 4, "cached_input_tokens": 5,
                         "cache_write_input_tokens": 0, "total_tokens": 24}}}}))
            paths = []
            for source, model in (("codex", "gpt-6-sol"), ("qwen", "Qwen/Qwen3.8-27B"),
                                  ("gemini", "gemini-4-argon")):
                path = root / f"{source}.jsonl"
                path.write_text(rollout(model, source + "-s1"))
                paths.append((path, source, source))
            gateway = root / "gateway.jsonl"
            gateway.write_text(json.dumps({"ts": datetime(2026, 11, 10, tzinfo=timezone.utc).timestamp(),
                "model": "gemini-4-argon", "input_tokens": 7, "output_tokens": 1}) + "\n")
            all_paths = [(claude, "claude", claude_dir.name), *paths,
                         (gateway, "gateway", "token-waste-watch")]
            usage_ingest.ingest_once(all_paths)
            new = tokens.get_filtered_usage("2026-11-01", "2026-11-20")
            self.assertEqual((new.total_sessions, new.total_messages, new.total_tokens),
                             (5, 5, 70))
            self.assertEqual(new.daily[0].sessions, 5)
            self.assertEqual(new.daily[0].tool_calls, 4)
            self.assertEqual(new.sources["gemini"]["messages"], 2)

    def test_filtered_totals(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, RIVENDELL_USAGE_DB_PATH=str(Path(tmp) / "usage.db")):
            with closing(connect()) as conn, conn:
                self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                conn.execute("INSERT INTO usage_rows VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             ("claude", "req", "fixture", "2026-11-10T01:00:00Z", "2026-11-10",
                              "s1", "/tmp/project", "fallback", "claude-opus-4-6", 2, 3, 4, 0, 1, 1))
            result = tokens.get_filtered_usage("2026-11-01", "2026-11-20")
            self.assertEqual((result.total_sessions, result.total_messages, result.total_tokens), (1, 1, 5))
            self.assertEqual(result.daily[0].tool_calls, 1)
            self.assertEqual(result.projects[0].project, "project")
            self.assertEqual(tokens.get_filtered_usage("2026-11-11", "2026-11-20").total_messages, 0)

    def test_sql_grains_keep_model_day_source_and_distinct_sessions(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, RIVENDELL_USAGE_DB_PATH=str(Path(tmp) / "usage.db")):
            with closing(connect()) as conn, conn:
                rows = [
                    ("claude", "r1", "f", "2026-11-10T01:00:00Z", "2026-11-10", "s1",
                     "/tmp/project", "fallback", "claude-opus-4-6", 2, 3, 0, 0, 0, 1),
                    ("claude", "r2", "f", "2026-11-11T01:00:00Z", "2026-11-11", "s1",
                     "/tmp/project", "fallback", "claude-sonnet-4-6", 4, 5, 0, 0, 0, 1),
                ]
                conn.executemany("INSERT INTO usage_rows VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            tokens._FILTERED_CACHE.clear()
            with patch.object(tokens, "_cwd_to_project_name", wraps=tokens._cwd_to_project_name) as project_name:
                result = tokens.get_filtered_usage("2026-11-10", "2026-11-11")
            self.assertEqual(project_name.call_count, 1)
            self.assertEqual((result.total_sessions, result.total_messages, result.total_tokens), (1, 2, 14))
            self.assertEqual([(d.date, d.sessions, d.tokens_total) for d in result.daily],
                             [("2026-11-10", 1, 5), ("2026-11-11", 1, 9)])
            self.assertEqual(result.projects[0].sessions, 1)
            self.assertEqual(result.sources["claude"]["sessions"], 1)
            self.assertEqual({m.model: m.input_tokens + m.output_tokens for m in result.models},
                             {"claude-opus-4-6": 5, "claude-sonnet-4-6": 9})
