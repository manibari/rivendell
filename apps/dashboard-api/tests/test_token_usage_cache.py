"""Concurrent requests share one SQLite aggregate computation."""
import json
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import LIB_DIR  # noqa: F401
from lib import tokens
from monitoring.usage import usage_ingest


class TokenUsageCacheTest(unittest.TestCase):
    def test_same_range_computes_once_for_concurrent_calls(self):
        """The old per-file cache test now checks four requests on the new path."""
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, RIVENDELL_USAGE_DB_PATH=str(Path(tmp) / 'usage.db')):
            session = Path(tmp) / 'session.jsonl'
            session.write_text(json.dumps({
                'timestamp': '2026-10-20T00:00:00Z', 'requestId': 'r1',
                'sessionId': 's1', 'message': {'role': 'assistant',
                'model': 'claude-opus-4-6', 'usage': {'input_tokens': 2, 'output_tokens': 5}}
            }) + '\n')
            usage_ingest.ingest_once([(session, 'claude', 'project')])
            tokens._FILTERED_CACHE.clear()
            original = tokens._compute_filtered_usage
            with patch.object(tokens, '_compute_filtered_usage', wraps=original) as compute:
                with ThreadPoolExecutor(max_workers=4) as pool:
                    results = list(pool.map(
                        lambda _: tokens.get_filtered_usage('2026-10-01', '2026-10-23'), range(4)))
            self.assertTrue(all(result is results[0] for result in results))
            self.assertEqual(compute.call_count, 1)
