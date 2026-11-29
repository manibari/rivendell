"""Health requests do not execute slow checks synchronously."""
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from routes.monitoring import overview


class HealthCacheTest(unittest.TestCase):
    def test_pending_answer_is_fast_with_slow_check(self):
        gate = threading.Event()
        with patch.object(overview, "_results", {}), patch.object(overview, "_checked_at", None), \
                patch.object(overview, "get_probes", return_value=[]), \
                patch.object(overview, "_check", side_effect=lambda *a, **k: gate.wait(5) or {}):
            worker = threading.Thread(target=overview.refresh_health, daemon=True)
            worker.start()
            start = time.monotonic()
            response = overview.api_health()
            self.assertLess(time.monotonic() - start, 1)
            self.assertEqual(response["ssot_drift"]["state"], "pending")
            self.assertIsNone(response["checked_at"])
            gate.set()
            worker.join(1)
