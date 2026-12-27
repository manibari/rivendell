"""Unit tests for the console health reader."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

_PLATFORM_DIR = str(Path(__file__).resolve().parents[1])
if _PLATFORM_DIR not in sys.path:
    sys.path.insert(0, _PLATFORM_DIR)

from console import crashes as crashes_mod, health as health_mod  # noqa: E402
from console.health import HISTORY_MAX_POINTS, read_health  # noqa: E402
from monitoring.system import history as system_history  # noqa: E402
from monitoring.system.sensors import TEMP_CRIT_C, TEMP_WARN_C  # noqa: E402

NOW = datetime(2026, 12, 27, 12, 0, 0, tzinfo=timezone.utc).timestamp()


def make_sensors(
    *,
    disk_pct: int = 62,
    disk_level: str = "normal",
    disk_status: str = "ok",
    mem_avail_pct: float = 42.0,
    mem_pressure: str | None = "normal",
    mem_status: str = "ok",
    cpu_avg: float = 58.0,
    cpu_max: float = 64.0,
    extra_groups: list[dict] | None = None,
) -> dict:
    groups = [{"id": "cpu", "label": "CPU 核心", "avg": cpu_avg, "max": cpu_max, "sensors": {"Tp00": cpu_max}}]
    if extra_groups:
        groups.extend(extra_groups)
    disk = (
        {"status": "unavailable", "error": "disk unreadable"}
        if disk_status != "ok"
        else {
            "status": "ok",
            "total_bytes": 500 * 1024**3,
            "used_bytes": int(500 * disk_pct / 100) * 1024**3,
            "available_bytes": int(500 * (100 - disk_pct) / 100) * 1024**3,
            "used_percent": disk_pct,
            "level": disk_level,
            "warn_percent": 90,
            "critical_percent": 95,
            "mount": "/",
        }
    )
    memory = (
        {"status": "unavailable", "error": "memory unreadable"}
        if mem_status != "ok"
        else {
            "status": "ok",
            "pressure_level": mem_pressure,
            "pressure_level_raw": {"normal": 1, "warn": 2, "critical": 4}.get(mem_pressure or ""),
            "total_bytes": 48 * 1024**3,
            "used_bytes": int(48 * (100 - mem_avail_pct) / 100) * 1024**3,
            "available_bytes": int(48 * mem_avail_pct / 100) * 1024**3,
            "available_percent": mem_avail_pct,
        }
    )
    return {
        "status": "ok",
        "temperatures": {
            "groups": groups,
            "other": {},
            "warn_c": TEMP_WARN_C,
            "critical_c": TEMP_CRIT_C,
        },
        "disk": disk,
        "memory": memory,
    }


def make_history(points: int = 24, status: str = "ok") -> dict:
    if status == "empty":
        return {
            "status": "empty",
            "ts": [],
            "avg": {},
            "max": {},
            "collector": {"last_sample": None, "running": False},
        }
    start = int(NOW) - 86400
    step = max(1, 86400 // max(points, 1))
    ts = [start + idx * step for idx in range(points)]
    return {
        "status": "ok",
        "ts": ts,
        "avg": {
            "disk.used_pct": [60.0 + idx * 0.1 for idx in range(points)],
            "mem.available_pct": [45.0 - idx * 0.1 for idx in range(points)],
            "temp.cpu": [55.0 + idx * 0.1 for idx in range(points)],
        },
        "max": {
            "temp.cpu.max": [60.0 + idx * 0.2 for idx in range(points)],
        },
        "collector": {"last_sample": int(NOW) - 5, "running": True},
    }


def make_errors(items: list[dict] | None = None) -> dict:
    return {"recent_days": 14, "total": len(items or []), "errors": items or []}


class ConsoleHealthReaderTest(unittest.TestCase):
    def test_all_normal_returns_all_ok_and_no_over_limit(self) -> None:
        result = read_health(
            read_sensors=lambda: make_sensors(),
            read_history=lambda since, until, keys, points: make_history(),
            read_errors=lambda: make_errors([]),
            now=NOW,
        )
        self.assertEqual(result["over_limit_count"], 0)
        self.assertEqual(result["first"]["title"], "都正常")
        self.assertEqual(result["first"]["status"], "normal")
        self.assertFalse(result["first"]["over_limit"])
        self.assertEqual(result["metrics"]["disk"]["value"], 62)
        self.assertEqual(result["metrics"]["memory"]["value"], 42.0)
        self.assertEqual(result["metrics"]["temperature"]["value"], 64.0)
        self.assertEqual(result["metrics"]["temperature"]["limit"], TEMP_WARN_C)
        self.assertEqual(result["metrics"]["temperature"]["critical_limit"], TEMP_CRIT_C)
        self.assertEqual(result["errors"], [])
        self.assertTrue(all(src["ok"] for src in result["sources"].values()))

    def test_one_limit_passed_disk_warn(self) -> None:
        result = read_health(
            read_sensors=lambda: make_sensors(disk_pct=92, disk_level="warn"),
            read_history=lambda since, until, keys, points: make_history(),
            read_errors=lambda: make_errors([]),
            now=NOW,
        )
        self.assertEqual(result["over_limit_count"], 1)
        self.assertTrue(result["first"]["over_limit"])
        self.assertEqual(result["first"]["metric"], "disk")
        self.assertIn("92%", result["first"]["title"])
        self.assertEqual(result["first"]["href"], "/ops/health/disk")

    def test_one_limit_passed_temperature_uses_shared_limits(self) -> None:
        result = read_health(
            read_sensors=lambda: make_sensors(cpu_avg=78.0, cpu_max=float(TEMP_WARN_C)),
            read_history=lambda since, until, keys, points: make_history(),
            read_errors=lambda: make_errors([]),
            now=NOW,
        )
        self.assertEqual(result["over_limit_count"], 1)
        self.assertEqual(result["first"]["metric"], "temperature")
        self.assertEqual(result["first"]["status"], "warn")
        self.assertEqual(result["first"]["href"], "/ops/health/sensors")

    def test_two_limits_passed_picks_worst_first(self) -> None:
        result = read_health(
            read_sensors=lambda: make_sensors(
                disk_pct=92,
                disk_level="warn",
                cpu_avg=89.0,
                cpu_max=float(TEMP_CRIT_C + 2),
            ),
            read_history=lambda since, until, keys, points: make_history(),
            read_errors=lambda: make_errors([]),
            now=NOW,
        )
        self.assertEqual(result["over_limit_count"], 2)
        self.assertEqual(result["first"]["metric"], "temperature")
        self.assertEqual(result["first"]["status"], "critical")

        both_warn = read_health(
            read_sensors=lambda: make_sensors(
                disk_pct=94,
                disk_level="warn",
                cpu_avg=81.0,
                cpu_max=86.0,
            ),
            read_history=lambda since, until, keys, points: make_history(),
            read_errors=lambda: make_errors([]),
            now=NOW,
        )
        self.assertEqual(both_warn["over_limit_count"], 2)
        self.assertEqual(both_warn["first"]["metric"], "disk")

    def test_sensors_not_readable_never_normal_and_other_parts_still_answer(self) -> None:
        result = read_health(
            read_sensors=lambda: {"status": "unavailable", "error": "AppleSMC closed"},
            read_history=lambda since, until, keys, points: make_history(points=10),
            read_errors=lambda: make_errors([
                {"name": "job-error.log", "size": 120, "mtime": "2026-12-26T10:00:00+00:00", "tail": "boom"}
            ]),
            now=NOW,
        )
        self.assertFalse(result["sources"]["sensors"]["ok"])
        self.assertTrue(result["sources"]["history"]["ok"])
        self.assertTrue(result["sources"]["errors"]["ok"])
        self.assertEqual(result["first"]["status"], "unavailable")
        self.assertFalse(result["first"]["over_limit"])
        self.assertNotIn("正常", result["first"]["title"])
        for key in ("disk", "memory", "temperature"):
            self.assertIsNone(result["metrics"][key]["value"])
            self.assertEqual(result["metrics"][key]["status"], "unavailable")
            self.assertEqual(len(result["metrics"][key]["series"]), 10)
        self.assertEqual(len(result["errors"]), 1)

    def test_partial_unreadable_memory_pressure_never_normal(self) -> None:
        result = read_health(
            read_sensors=lambda: make_sensors(mem_pressure=None),
            read_history=lambda since, until, keys, points: make_history(),
            read_errors=lambda: make_errors([]),
            now=NOW,
        )
        self.assertEqual(result["metrics"]["memory"]["status"], "unavailable")
        self.assertEqual(result["first"]["status"], "unavailable")
        self.assertNotIn("都正常", result["first"]["title"])

    def test_no_history_and_history_failure(self) -> None:
        empty = read_health(
            read_sensors=lambda: make_sensors(),
            read_history=lambda since, until, keys, points: make_history(status="empty"),
            read_errors=lambda: make_errors([]),
            now=NOW,
        )
        self.assertTrue(empty["sources"]["history"]["ok"])
        self.assertEqual(empty["history"]["status"], "empty")
        self.assertEqual(empty["metrics"]["disk"]["series"], [])

        failed = read_health(
            read_sensors=lambda: make_sensors(),
            read_history=lambda since, until, keys, points: {"status": "unavailable", "error": "missing db"},
            read_errors=lambda: make_errors([]),
            now=NOW,
        )
        self.assertFalse(failed["sources"]["history"]["ok"])
        self.assertIsNone(failed["history"])
        self.assertIsNone(failed["metrics"]["disk"]["series"])
        self.assertTrue(failed["sources"]["sensors"]["ok"])
        self.assertTrue(failed["sources"]["errors"]["ok"])

    def test_history_series_capped_at_120_points(self) -> None:
        result = read_health(
            read_sensors=lambda: make_sensors(),
            read_history=lambda since, until, keys, points: make_history(points=150),
            read_errors=lambda: make_errors([]),
            now=NOW,
        )
        for key in ("disk", "memory", "temperature"):
            self.assertLessEqual(len(result["metrics"][key]["series"]), HISTORY_MAX_POINTS)
            self.assertEqual(len(result["metrics"][key]["series"]), HISTORY_MAX_POINTS)

    def test_errors_filter_older_than_7_days_and_sort_newest_first(self) -> None:
        result = read_health(
            read_sensors=lambda: make_sensors(),
            read_history=lambda since, until, keys, points: make_history(),
            read_errors=lambda: make_errors([
                {"name": "old-error.log", "size": 50, "mtime": "2026-12-19T10:00:00+00:00", "tail": "too old"},
                {"name": "mid-error.log", "size": 50, "mtime": "2026-12-22T08:00:00+00:00", "tail": "first\nolder issue"},
                {"name": "new-error.log", "size": 50, "mtime": "2026-12-27T09:00:00+00:00", "tail": "newest issue"},
            ]),
            now=NOW,
        )
        self.assertEqual([row["at"] for row in result["errors"]], ["2026-12-27T09:00:00+00:00", "2026-12-22T08:00:00+00:00"])
        self.assertEqual([row["name"] for row in result["errors"]], ["其他排程", "其他排程"])
        self.assertEqual([row["reason"] for row in result["errors"]], ["排程執行時有錯誤訊息", "排程執行時有錯誤訊息"])
        self.assertEqual(result["errors"][0]["href"], "/ops/health/errors")

    def test_unreadable_errors_use_the_same_window_as_entries(self) -> None:
        warning = "1 份錯誤紀錄讀不到"
        for days, reason, visible in ((10, "", False), (7, warning, True), (2, warning, True),
                                      (None, warning, False), (-1, warning, False)):
            with self.subTest(days=days):
                times = []
                if days is not None:
                    times.append((datetime.fromtimestamp(NOW, timezone.utc) - timedelta(days=days)).isoformat())
                payload = make_errors([{"name": "job-error.log", "mtime": t, "tail": ""} for t in times])
                payload.update(unreadable=1, unreadable_mtimes=times)
                result = read_health(
                    read_sensors=make_sensors,
                    read_history=lambda *args: make_history(),
                    read_errors=lambda: payload,
                    crash_dirs=(),
                    now=NOW,
                    known_agents=(),
                )
                self.assertEqual(result["sources"]["errors"], {"ok": not reason, "reason": reason})
                self.assertEqual([row["at"] for row in result["errors"]], times if visible else [])

    def test_errors_failure_is_isolated(self) -> None:
        def fail_errors() -> dict:
            raise OSError("cannot read reports")

        result = read_health(
            read_sensors=lambda: make_sensors(),
            read_history=lambda since, until, keys, points: make_history(),
            read_errors=fail_errors,
            now=NOW,
        )
        self.assertFalse(result["sources"]["errors"]["ok"])
        self.assertIsNone(result["errors"])
        self.assertTrue(result["sources"]["sensors"]["ok"])
        self.assertTrue(result["sources"]["history"]["ok"])

    def _write_jetsam(
        self,
        folder: Path,
        stamp: datetime,
        processes: list[dict],
        *,
        largest_process: str | None = None,
    ) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        report_path = folder / f"JetsamEvent-{stamp:%Y-%m-%d-%H%M%S}.ips"
        date_str = stamp.strftime("%Y-%m-%d %H:%M:%S.00 %z")
        header = {"bug_type": "298", "timestamp": date_str}
        body: dict = {"date": date_str, "memoryStatus": {"pageSize": 16384}, "processes": processes}
        if largest_process is not None:
            body["largestProcess"] = largest_process
        report_path.write_text(json.dumps(header) + "\n" + json.dumps(body), encoding="utf-8")
        os.utime(report_path, (stamp.timestamp(), stamp.timestamp()))
        return report_path

    def test_crashes_jetsam_old_broken_panic_and_cache(self) -> None:
        now_dt = datetime.fromtimestamp(NOW, tz=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            root, retired = Path(tmp), Path(tmp) / "Retired"
            self._write_jetsam(
                root,
                now_dt - timedelta(hours=2),
                [
                    {"name": "node", "reason": "jettisoned"},
                    {"name": "node", "reason": "vm-compressor-space-shortage"},
                    {"name": "node"},
                    {"name": "zsh"},
                ],
                largest_process="node",
            )
            self._write_jetsam(retired, now_dt - timedelta(hours=5), [{"name": "python"}, {"name": "python"}])
            old_path = self._write_jetsam(root, now_dt - timedelta(days=8), [{"name": "old", "reason": "jettisoned"}])
            broken = root / "JetsamEvent-2026-12-27-110000.ips"
            broken.write_text("not valid json", encoding="utf-8")
            os.utime(broken, (NOW - 3600, NOW - 3600))
            panic = root / "panic-full-2026-12-27-103000.ips"
            panic.write_text(
                json.dumps({"bug_type": "210", "timestamp": "2026-12-27 10:30:00.00 +0000"}) + "\nSECRET_PANIC_STACK_TRACE",
                encoding="utf-8",
            )
            os.utime(panic, (NOW - 5400, NOW - 5400))

            crashes_mod._JETSAM_CACHE.clear()
            loaded_args: list[list[Path]] = []
            real_load = crashes_mod.jetsam.load_reports

            def spy_load(paths: list[Path]) -> list[dict]:
                loaded_args.append(list(paths))
                return real_load(paths)

            err_item = {"name": "job-error.log", "size": 50, "mtime": (now_dt - timedelta(hours=1)).isoformat(), "tail": "job failed"}
            with patch.object(crashes_mod.jetsam, "load_reports", side_effect=spy_load):
                result = read_health(
                    read_sensors=lambda: make_sensors(), read_history=lambda *args: make_history(),
                    read_errors=lambda: make_errors([err_item]), crash_dirs=(root, retired), now=NOW,
                )
                second = read_health(
                    read_sensors=lambda: make_sensors(), read_history=lambda *args: make_history(),
                    read_errors=lambda: make_errors([]), crash_dirs=(root, retired), now=NOW,
                )

        self.assertEqual(len(loaded_args), 2)
        self.assertEqual(loaded_args[1], [broken])
        self.assertIn(old_path, loaded_args[0])
        self.assertFalse(result["sources"]["crashes"]["ok"])
        self.assertEqual(result["sources"]["crashes"]["reason"], "1 份當機報告讀不到")
        self.assertEqual([row["reason"] for row in result["errors"]], [
            "排程執行時有錯誤訊息", "電腦當機重開", "記憶體不足，系統關掉了 2 個程式", "記憶體不足的警告",
        ])
        self.assertEqual(result["errors"][1]["name"], "")
        self.assertNotIn("SECRET_PANIC_STACK_TRACE", json.dumps(result, ensure_ascii=False))
        self.assertEqual((result["errors"][2]["name"], result["errors"][2]["href"]), ("當時最佔記憶體的是 Node.js", "/ops/health/sensors"))
        self.assertEqual(result["errors"][3]["name"], "")
        self.assertEqual(len(second["errors"]), 3)

    def test_jetsam_largest_process_virtualization_and_single_parse(self) -> None:
        now_dt = datetime.fromtimestamp(NOW, tz=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_jetsam(
                root,
                now_dt - timedelta(hours=1),
                [{"name": "distnoted", "reason": "jettisoned"}],
                largest_process="com.apple.Virtualization.VirtualMachine",
            )
            self._write_jetsam(
                root,
                now_dt - timedelta(hours=2),
                [{"name": "distnoted"}],
                largest_process="com.apple.Virtualization.Virtua",
            )
            self._write_jetsam(
                root,
                now_dt - timedelta(hours=3),
                [{"name": "distnoted"}],
                largest_process="   ",
            )

            crashes_mod._JETSAM_CACHE.clear()
            parsed_paths: list[str] = []
            real_parse = crashes_mod.jetsam.parse_report

            def spy_parse(path: Path) -> dict:
                parsed_paths.append(str(path))
                return real_parse(path)

            with patch.object(crashes_mod.jetsam, "parse_report", side_effect=spy_parse):
                result = read_health(
                    read_sensors=lambda: make_sensors(),
                    read_history=lambda *args: make_history(),
                    read_errors=lambda: make_errors([]),
                    crash_dirs=(root,),
                    now=NOW,
                )

        self.assertEqual(len(parsed_paths), 3)
        self.assertEqual(
            [row["name"] for row in result["errors"]],
            ["當時最佔記憶體的是 虛擬機（Docker）", "當時最佔記憶體的是 虛擬機（Docker）", ""],
        )

    def test_crashes_no_folder_unreadable_folder_and_no_reports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = read_health(
                read_sensors=lambda: make_sensors(), read_history=lambda *args: make_history(),
                read_errors=lambda: make_errors([]), crash_dirs=(root / "missing", root / "missing" / "Retired"), now=NOW,
            )
            self.assertEqual((missing["sources"]["crashes"]["ok"], missing["sources"]["crashes"]["reason"]), (False, "讀不到當機紀錄"))
            empty = read_health(
                read_sensors=lambda: make_sensors(), read_history=lambda *args: make_history(),
                read_errors=lambda: make_errors([]), crash_dirs=(root, root / "Retired"), now=NOW,
            )
            self.assertEqual((empty["sources"]["crashes"]["ok"], empty["errors"]), (True, []))
            with patch.object(crashes_mod.os, "scandir", side_effect=PermissionError("denied")):
                unreadable = read_health(
                    read_sensors=lambda: make_sensors(), read_history=lambda *args: make_history(),
                    read_errors=lambda: make_errors([]), crash_dirs=(root,), now=NOW,
                )
            self.assertEqual((unreadable["sources"]["crashes"]["ok"], unreadable["sources"]["crashes"]["reason"]), (False, "讀不到當機紀錄"))

    def test_memory_line_uses_bucket_min_and_disk_temp_use_bucket_max(self) -> None:
        now_sec = int(datetime.now(timezone.utc).timestamp()) // 60 * 60
        start_sec = now_sec - 3600
        with tempfile.TemporaryDirectory() as tmp:
            db_dir = Path(tmp)
            conn = system_history.connect(db_dir)
            try:
                for offset, mem_val, disk_val, temp_val in ((0, 82.0, 70.0, 60.0), (5, 67.5, 88.0, 84.5), (10, 80.0, 72.0, 65.0)):
                    system_history.write(conn, start_sec + offset, {"mem.available_pct": mem_val, "disk.used_pct": disk_val, "temp.cpu.max": temp_val})
                system_history.rollup(conn, now_sec)
            finally:
                conn.close()
            with patch.object(system_history, "MAX_ROWS", 100):
                rolled = system_history.query(start_sec, now_sec, keys=["mem.available_pct", "disk.used_pct", "temp.cpu.max"], points=10, db_dir=db_dir)
            self.assertEqual(rolled["tier"], "1m")
            self.assertIn(67.5, rolled["min"]["mem.available_pct"])
            self.assertIn(88.0, rolled["max"]["disk.used_pct"])
            result = read_health(
                read_sensors=lambda: make_sensors(),
                read_history=lambda since, until, keys, points: system_history.query(since, until, keys, points, db_dir=db_dir),
                read_errors=lambda: make_errors([]), now=float(now_sec),
            )
        self.assertIn(67.5, [pt["value"] for pt in result["metrics"]["memory"]["series"] if pt["value"] is not None])
        self.assertIn(88.0, [pt["value"] for pt in result["metrics"]["disk"]["series"] if pt["value"] is not None])
        self.assertIn(84.5, [pt["value"] for pt in result["metrics"]["temperature"]["series"] if pt["value"] is not None])


    def test_private_text_never_leaks_from_error_logs_or_crash_reports(self) -> None:
        now_dt = datetime.fromtimestamp(NOW, tz=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_jetsam(
                root,
                now_dt - timedelta(hours=2),
                [{"name": "/Users/alice/Code/AcmeSecret/bin/alice-job", "reason": "jettisoned"}],
                largest_process="/Users/alice/Code/AcmeSecret/bin/alice-job",
            )
            crashes_mod._JETSAM_CACHE.clear()
            with patch.dict(os.environ, {"USER": "alice"}):
                result = read_health(
                    read_sensors=lambda: make_sensors(),
                    read_history=lambda *args: make_history(),
                    read_errors=lambda: make_errors([
                        {
                            "name": "harvest-2026-12-27-alice-mac-error.log",
                            "size": 80,
                            "mtime": (now_dt - timedelta(minutes=30)).isoformat(),
                            "tail": "Error in /Users/alice/Code/AcmeSecret/main.py for alice",
                        },
                        {
                            "name": "workflow-retro-2026-W52-error.log",
                            "size": 80,
                            "mtime": (now_dt - timedelta(minutes=40)).isoformat(),
                            "tail": "failed at /Users/alice/AcmeSecret",
                        },
                        {
                            "name": "sales-crm-projection-2026-12-27-error.log",
                            "size": 80,
                            "mtime": (now_dt - timedelta(minutes=50)).isoformat(),
                            "tail": "external project error",
                        },
                        {
                            "name": "AcmeSecret-2026-12-27-error.log",
                            "size": 80,
                            "mtime": (now_dt - timedelta(minutes=60)).isoformat(),
                            "tail": "customer fail",
                        },
                    ]),
                    crash_dirs=(root,),
                    now=NOW,
                )

        self.assertEqual(
            [(row["name"], row["reason"]) for row in result["errors"]],
            [
                ("harvest", "排程執行時有錯誤訊息"),
                ("workflow-retro", "排程執行時有錯誤訊息"),
                ("其他排程", "排程執行時有錯誤訊息"),
                ("其他排程", "排程執行時有錯誤訊息"),
                ("當時最佔記憶體的是 其他程式", "記憶體不足，系統關掉了 1 個程式"),
            ],
        )
        dumped = json.dumps(result, ensure_ascii=False)
        for private in ("/Users/alice", "alice", "AcmeSecret", "sales-crm-projection"):
            self.assertNotIn(private, dumped)

    def test_unreadable_errors_folder_files_and_future_error_timestamps(self) -> None:
        now_dt = datetime.fromtimestamp(NOW, tz=timezone.utc)
        missing_dir = read_health(
            read_sensors=lambda: make_sensors(),
            read_history=lambda *args: make_history(),
            read_errors=lambda: {"recent_days": 14, "total": 0, "errors": [], "available": False, "unreadable": 0},
            now=NOW,
        )
        self.assertFalse(missing_dir["sources"]["errors"]["ok"])
        self.assertEqual(missing_dir["sources"]["errors"]["reason"], "讀不到最近 7 天的錯誤紀錄")
        self.assertIsNone(missing_dir["errors"])

        unreadable_files = read_health(
            read_sensors=lambda: make_sensors(),
            read_history=lambda *args: make_history(),
            read_errors=lambda: {"recent_days": 14, "total": 0, "errors": [], "available": True, "unreadable": 2},
            now=NOW,
        )
        self.assertFalse(unreadable_files["sources"]["errors"]["ok"])
        self.assertEqual(unreadable_files["sources"]["errors"]["reason"], "2 份錯誤紀錄讀不到")

        future_err = read_health(
            read_sensors=lambda: make_sensors(),
            read_history=lambda *args: make_history(),
            read_errors=lambda: make_errors([
                {"name": "harvest-2026-12-27-error.log", "size": 50, "mtime": now_dt.isoformat(), "tail": "at now"},
                {"name": "facts-2026-12-27-error.log", "size": 50, "mtime": (now_dt + timedelta(seconds=1)).isoformat(), "tail": "in future"},
            ]),
            now=NOW,
        )
        self.assertEqual(len(future_err["errors"]), 1)
        self.assertEqual(future_err["errors"][0]["name"], "harvest")
        self.assertFalse(future_err["sources"]["errors"]["ok"])
        self.assertEqual(future_err["sources"]["errors"]["reason"], "1 份錯誤紀錄讀不到")

    def test_read_health_sets_now_after_reading_sources_when_no_now_given(self) -> None:
        clock = [NOW]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def slow_sensors() -> dict:
                clock[0] = NOW + 2
                panic = root / "midcall.panic"
                panic.write_text(
                    json.dumps({"bug_type": "210", "timestamp": "2026-12-27 12:00:01.50 +0000"}),
                    encoding="utf-8",
                )
                os.utime(panic, (NOW + 1.5, NOW + 1.5))
                return make_sensors()

            def read_errors_during_call() -> dict:
                clock[0] = NOW + 4
                return make_errors([
                    {
                        "name": "harvest-2026-12-27-error.log",
                        "size": 50,
                        "mtime": datetime.fromtimestamp(NOW + 3, tz=timezone.utc).isoformat(),
                        "tail": "written mid-call",
                    }
                ])

            with (
                patch.object(health_mod.time, "time", side_effect=lambda: clock[0]),
                patch.object(crashes_mod.time, "time", side_effect=lambda: clock[0]),
            ):
                result = read_health(
                    read_sensors=slow_sensors,
                    read_history=lambda *args: make_history(),
                    read_errors=read_errors_during_call,
                    crash_dirs=(root,),
                    known_agents=("harvest",),
                )

        self.assertTrue(result["sources"]["errors"]["ok"])
        self.assertTrue(result["sources"]["crashes"]["ok"])
        self.assertEqual(len(result["errors"]), 2)
        self.assertEqual([row["kind"] for row in result["errors"]], ["error", "panic"])

    def test_hottest_temperature_group_uses_own_history_or_empty_series(self) -> None:
        requested_keys: list[list[str]] = []

        def history_with_gpu(since: int, until: int, keys: list[str], points: int) -> dict:
            requested_keys.append(list(keys))
            payload = make_history(points=4)
            payload["avg"]["temp.gpu"] = [82.0, 84.0, 86.0, 88.0]
            payload["max"]["temp.gpu.max"] = [85.0, 87.0, 89.0, 91.0]
            return payload

        gpu_result = read_health(
            read_sensors=lambda: make_sensors(
                cpu_avg=58.0,
                cpu_max=64.0,
                extra_groups=[{"id": "gpu", "label": "GPU", "avg": 86.0, "max": 91.0, "sensors": {"Tg00": 91.0}}],
            ),
            read_history=history_with_gpu,
            read_errors=lambda: make_errors([]),
            now=NOW,
        )
        self.assertIn("temp.gpu", requested_keys[0])
        self.assertIn("temp.gpu.max", requested_keys[0])
        self.assertEqual([pt["value"] for pt in gpu_result["metrics"]["temperature"]["series"]], [85.0, 87.0, 89.0, 91.0])
        self.assertEqual(gpu_result["metrics"]["temperature"]["group_label"], "GPU")

        no_group_history = read_health(
            read_sensors=lambda: make_sensors(
                cpu_avg=58.0,
                cpu_max=64.0,
                extra_groups=[{"id": "ssd", "label": "SSD (NAND)", "avg": 84.0, "max": 88.0, "sensors": {"TH0A": 88.0}}],
            ),
            read_history=lambda since, until, keys, points: make_history(points=4),
            read_errors=lambda: make_errors([]),
            now=NOW,
        )
        self.assertTrue(no_group_history["sources"]["history"]["ok"])
        self.assertEqual(no_group_history["metrics"]["temperature"]["group_label"], "SSD (NAND)")
        self.assertEqual(no_group_history["metrics"]["temperature"]["series"], [])
        self.assertEqual(len(no_group_history["metrics"]["disk"]["series"]), 4)
        self.assertEqual(len(no_group_history["metrics"]["memory"]["series"]), 4)

    def test_temperature_and_disk_warn_and_critical_wording_and_labels(self) -> None:
        temp_crit = read_health(
            read_sensors=lambda: make_sensors(cpu_avg=88.0, cpu_max=96.6),
            read_history=lambda *args: make_history(),
            read_errors=lambda: make_errors([]),
            now=NOW,
        )
        self.assertEqual(
            temp_crit["first"]["summary"],
            "CPU 核心最高溫 96.6°C，超過危險值 95°C，請檢查高負載程式或散熱。",
        )
        self.assertEqual(temp_crit["metrics"]["temperature"]["limit_label"], "警戒 85°C，危險 95°C")

        temp_warn = read_health(
            read_sensors=lambda: make_sensors(cpu_avg=80.0, cpu_max=88.0),
            read_history=lambda *args: make_history(),
            read_errors=lambda: make_errors([]),
            now=NOW,
        )
        self.assertEqual(
            temp_warn["first"]["summary"],
            "CPU 核心最高溫 88.0°C，超過警戒值 85°C，請檢查高負載程式或散熱。",
        )
        self.assertEqual(temp_warn["metrics"]["temperature"]["limit_label"], "警戒 85°C，危險 95°C")

        disk_warn = read_health(
            read_sensors=lambda: make_sensors(disk_pct=92, disk_level="warn"),
            read_history=lambda *args: make_history(),
            read_errors=lambda: make_errors([]),
            now=NOW,
        )
        self.assertIn("超過警戒值 90%", disk_warn["first"]["summary"])
        self.assertEqual(disk_warn["metrics"]["disk"]["limit_label"], "警戒 90%，危險 95%")

        disk_crit = read_health(
            read_sensors=lambda: make_sensors(disk_pct=96, disk_level="critical"),
            read_history=lambda *args: make_history(),
            read_errors=lambda: make_errors([]),
            now=NOW,
        )
        self.assertIn("超過危險值 95%", disk_crit["first"]["summary"])
        self.assertEqual(disk_crit["metrics"]["disk"]["limit_label"], "警戒 90%，危險 95%")

if __name__ == "__main__":
    unittest.main()
