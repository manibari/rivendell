"""Child launchers and cross-process quota metadata."""

import fcntl
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import LIB_DIR  # noqa: F401
from lib import tokens_accounts as accounts
from lib import tokens_quota as quota


class ChildJobTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "history.db"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_quota_meta_written_by_another_process(self) -> None:
        code = (
            "import sys; from server import LIB_DIR; from lib import tokens_quota as q; "
            "from pathlib import Path; q._history_db_path = lambda: Path(sys.argv[1]); "
            "q._write_meta(1234, 'sample error')"
        )
        subprocess.run([sys.executable, "-c", code, str(self.db)], check=True)
        with patch.object(quota, "_history_db_path", return_value=self.db), \
                patch.object(accounts, "_history_db_path", return_value=self.db):
            result = quota.get_quota()
            self.assertEqual((result["computed_at"], result["error"]), (1234, "sample error"))

    def test_lock_prevents_second_job(self) -> None:
        for module, work, suffix in ((quota, "refresh", ".quota.lock"),
                                     (accounts, "observe", ".accounts.lock")):
            lock_path = Path(str(self.db) + suffix)
            with lock_path.open("a+b") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with patch.object(module, "_history_db_path", return_value=self.db), \
                        patch.object(module, work) as job:
                    module._run_once()
                    job.assert_not_called()

    def test_failed_refresh_preserves_last_success_time(self) -> None:
        with patch.object(quota, "_history_db_path", return_value=self.db), \
                patch.object(accounts, "_history_db_path", return_value=self.db):
            quota._write_meta(1234, None)
            with patch.object(quota, "refresh", side_effect=ValueError("bad log")):
                quota._run_once()
            result = quota.get_quota()
        self.assertEqual(result["computed_at"], 1234)
        self.assertIn("配額更新失敗", result["error"])

    def test_launchers_wait_for_child_before_next_launch(self) -> None:
        for module in (quota, accounts):
            child = Mock()
            with patch.object(module.subprocess, "Popen", return_value=child) as popen, \
                    patch.object(module.time, "sleep", side_effect=StopIteration):
                with self.assertRaises(StopIteration):
                    module._loop()
            popen.assert_called_once()
            child.wait.assert_called_once()


if __name__ == "__main__":
    unittest.main()
