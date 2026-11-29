"""Incremental usage ingestion against isolated JSONL fixtures."""
from contextlib import closing
from dataclasses import asdict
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
from monitoring.usage.usage_store import connect, ingest_status


class IngestTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.patch = patch.dict(os.environ, RIVENDELL_USAGE_DB_PATH=str(self.root / "usage.db"))
        self.patch.start()
        self.path = self.root / "session.jsonl"

    def tearDown(self):
        self.patch.stop()
        self.temp.cleanup()

    def claude(self, request, output):
        return {"timestamp": "2026-11-10T01:00:00Z", "requestId": request,
                "sessionId": "s1", "cwd": "/tmp/project",
                "message": {"role": "assistant", "model": "claude-opus-4-6",
                            "usage": {"input_tokens": 2, "output_tokens": output}}}

    def write(self, *items):
        with self.path.open("ab") as stream:
            for item in items:
                stream.write(json.dumps(item).encode() + b"\n")

    def values(self):
        with closing(connect()) as conn, conn:
            return conn.execute("SELECT record_key, output FROM usage_rows ORDER BY record_key").fetchall()

    def assert_rollups_match(self):
        for start, end in ((None, None), ("2026-11-10", "2026-11-10"),
                           ("2026-10-22", "2026-11-20")):
            tokens._FILTERED_CACHE.clear()
            actual = asdict(tokens.get_filtered_usage(start, end))
            expected = asdict(tokens._compute_filtered_usage_rows(start, end))
            actual.pop("ingest")
            expected.pop("ingest")
            for result in (actual, expected):
                result["models"].sort(key=lambda row: row["model"])
                result["projects"].sort(key=lambda row: row["project"])
            self.assertEqual(actual, expected, (start, end))

    def test_append_partial_replacement_and_no_change(self):
        self.write(self.claude("r1", 3))
        first_size = self.path.stat().st_size
        self.assertEqual(usage_ingest.ingest_file(self.path, "claude", "project"), first_size)
        self.assert_rollups_match()
        self.assertEqual(usage_ingest.ingest_file(self.path, "claude", "project"), 0)
        self.assertEqual(usage_ingest.ingest_once([(self.path, "claude", "project")]), 0)
        self.assertEqual(ingest_status()["state"], "ok")
        with self.path.open("ab") as stream:
            stream.write(json.dumps(self.claude("r2", 4)).encode()[:-5])
        self.assertEqual(usage_ingest.ingest_file(self.path, "claude", "project"), 0)
        with self.path.open("ab") as stream:
            stream.write(b' 0}}\n')
        # The partial JSON is malformed; it is consumed only once complete.
        self.assertGreater(usage_ingest.ingest_file(self.path, "claude", "project"), 0)
        self.assert_rollups_match()
        self.write(self.claude("r1", 7))
        usage_ingest.ingest_file(self.path, "claude", "project")
        self.assert_rollups_match()
        self.assertEqual([(r[0], r[1]) for r in self.values()], [("r1", 7)])
        self.path.write_text(json.dumps(self.claude("r3", 9)) + "\n")
        usage_ingest.ingest_file(self.path, "claude", "project")
        self.assert_rollups_match()
        self.assertEqual([(r[0], r[1]) for r in self.values()], [("r3", 9)])

    def test_unchanged_file_skips_ingest_file(self):
        self.write(self.claude("r1", 3))
        usage_ingest.ingest_once([(self.path, "claude", "project")])
        with patch.object(usage_ingest, "ingest_file", side_effect=AssertionError("opened")):
            self.assertEqual(usage_ingest.ingest_once([(self.path, "claude", "project")]), 0)

    def test_same_inode_and_size_new_mtime_replays_from_zero(self):
        self.write(self.claude("r1", 3))
        original_size = self.path.stat().st_size
        usage_ingest.ingest_once([(self.path, "claude", "project")])
        prior = self.path.stat()
        self.path.write_text(json.dumps(self.claude("r1", 8)) + "\n")
        os.utime(self.path, ns=(prior.st_atime_ns, prior.st_mtime_ns + 1_000_000_000))
        self.assertEqual(self.path.stat().st_ino, prior.st_ino)
        self.assertEqual(self.path.stat().st_size, original_size)
        self.assertEqual(usage_ingest.ingest_once([(self.path, "claude", "project")]), original_size)
        self.assert_rollups_match()
        self.assertEqual([(r[0], r[1]) for r in self.values()], [("r1", 8)])

    def test_cross_file_first_wins_and_copy(self):
        self.write(self.claude("same", 3))
        usage_ingest.ingest_file(self.path, "claude", "project")
        copy = self.root / "copy.jsonl"
        losing = self.claude("same", 8)
        losing["sessionId"] = "s2"
        copy.write_text(json.dumps(losing) + "\n")
        usage_ingest.ingest_file(copy, "claude", "project")
        self.assert_rollups_match()
        self.assertEqual([(r[0], r[1]) for r in self.values() if r[0] == "same"], [("same", 3)])
        tokens._FILTERED_CACHE.clear()
        result = tokens.get_filtered_usage("2026-11-10", "2026-11-10")
        self.assertEqual((result.total_sessions, result.total_messages, result.total_tokens),
                         (2, 1, 5))

    def test_complete_partial_line_and_inode_replacement(self):
        encoded = json.dumps(self.claude("partial", 5)).encode() + b"\n"
        self.path.write_bytes(encoded[:-1])
        self.assertEqual(usage_ingest.ingest_file(self.path, "claude", "project"), 0)
        self.assertEqual(len(self.values()), 0)
        with self.path.open("ab") as stream:
            stream.write(b"\n")
        self.assertEqual(usage_ingest.ingest_file(self.path, "claude", "project"), len(encoded))
        self.assertEqual(len(self.values()), 1)
        replacement = self.root / "replacement.jsonl"
        replacement.write_text(json.dumps(self.claude("new", 7)) + "\n")
        os.replace(replacement, self.path)
        usage_ingest.ingest_file(self.path, "claude", "project")
        self.assertEqual([(r[0], r[1]) for r in self.values()], [("new", 7)])

    def test_codex_deltas_cross_chunks(self):
        meta = {"timestamp": "2026-11-10T01:00:00Z", "type": "session_meta",
                "payload": {"id": "codex-session", "model": "gpt-6-sol"}}
        def count(n):
            return {"timestamp": "2026-11-10T01:00:00Z", "type": "event_msg",
                    "payload": {"type": "token_count", "info": {"total_token_usage": {
                        "input_tokens": n, "output_tokens": n // 10,
                        "cached_input_tokens": 0, "cache_write_input_tokens": 0,
                        "total_tokens": n + n // 10}}}}
        self.write(meta, count(100))
        usage_ingest.ingest_file(self.path, "codex", "codex")
        self.write(count(150))
        usage_ingest.ingest_file(self.path, "codex", "codex")
        with closing(connect()) as conn, conn:
            totals = conn.execute("SELECT SUM(input), SUM(output), SUM(messages) FROM usage_rows").fetchone()
        self.assertEqual(tuple(totals), (150, 15, 2))
