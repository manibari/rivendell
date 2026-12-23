import os
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "platform/monitoring/system"))
import disk


class DiskTest(unittest.TestCase):
    def sample(self, used, available, warn="", critical=""):
        stats = SimpleNamespace(f_frsize=1024, f_blocks=200, f_bavail=available)
        output = f"device 200 {used} {available} 0% /Data Volume\n"
        with patch.object(disk.os, "statvfs", return_value=stats), \
             patch.object(disk.subprocess, "check_output", return_value=output), \
             patch.dict(os.environ, SK_DISK_WARN_PCT=warn, SK_DISK_CRIT_PCT=critical):
            return disk._read_snapshot()

    def test_thresholds(self):
        for pct, level in [(89, "normal"), (90, "warn"), (94, "warn"), (95, "critical")]:
            with self.subTest(pct=pct):
                reading = self.sample(pct, 100 - pct)
                self.assertEqual(reading["used_percent"], pct)
                self.assertEqual(reading["level"], level)

    def test_environment_thresholds(self):
        reading = self.sample(80, 20, "80", "85")
        self.assertEqual(reading["warn_percent"], 80)
        self.assertEqual(reading["critical_percent"], 85)
        self.assertEqual(reading["level"], "warn")
        self.assertEqual(self.sample(85, 15, "80", "85")["level"], "critical")

    def test_shared_volume_and_rounding(self):
        reading = self.sample(89, 10)
        self.assertEqual(reading["total_bytes"], 200 * 1024)
        self.assertEqual(reading["available_bytes"], 10 * 1024)
        self.assertEqual(reading["used_bytes"], 89 * 1024)
        self.assertEqual(reading["used_percent"], 90)
        self.assertEqual(reading["level"], "warn")
        self.assertEqual(reading["mount"], "/Data Volume")

    def test_statvfs_failure_is_cached(self):
        with patch.object(disk, "_cache", None), patch.object(disk, "_cache_until", 0), \
             patch.object(disk.os, "statvfs", side_effect=OSError) as stat:
            reading = disk.snapshot()
            self.assertEqual(reading["status"], "unavailable")
            self.assertTrue(reading["error"])
            self.assertEqual(disk.snapshot(), reading)
            stat.assert_called_once_with(Path.home())

    def test_home_capacity_matches_df(self):
        reading = disk.snapshot()
        self.assertEqual(reading["status"], "ok", reading)
        output = subprocess.check_output(["df", "-k", str(Path.home())], text=True)
        self.assertEqual(reading["used_percent"], int(output.splitlines()[-1].split()[4].rstrip("%")))
