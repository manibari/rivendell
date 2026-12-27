"""API tests for GET /api/console/health."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import auth  # noqa: E402
from lib import db  # noqa: E402
from routes import console_health  # noqa: E402
from routes.monitoring import errors as errors_route  # noqa: E402
import server  # noqa: E402


def make_sensors(
    *,
    disk_pct: int = 60,
    disk_level: str = "normal",
    mem_avail_pct: float = 45.0,
    mem_pressure: str | None = "normal",
    cpu_avg: float = 55.0,
    cpu_max: float = 63.0,
) -> dict:
    return {
        "status": "ok",
        "temperatures": {
            "groups": [{"id": "cpu", "label": "CPU 核心", "avg": cpu_avg, "max": cpu_max, "sensors": {"Tp00": cpu_max}}],
            "other": {},
            "warn_c": 85,
            "critical_c": 95,
        },
        "disk": {
            "status": "ok",
            "total_bytes": 500 * 1024**3,
            "used_bytes": int(500 * disk_pct / 100) * 1024**3,
            "available_bytes": int(500 * (100 - disk_pct) / 100) * 1024**3,
            "used_percent": disk_pct,
            "level": disk_level,
            "warn_percent": 90,
            "critical_percent": 95,
            "mount": "/",
        },
        "memory": {
            "status": "ok",
            "pressure_level": mem_pressure,
            "pressure_level_raw": {"normal": 1, "warn": 2, "critical": 4}.get(mem_pressure or ""),
            "total_bytes": 48 * 1024**3,
            "used_bytes": int(48 * (100 - mem_avail_pct) / 100) * 1024**3,
            "available_bytes": int(48 * mem_avail_pct / 100) * 1024**3,
            "available_percent": mem_avail_pct,
        },
    }


def make_history(status: str = "ok") -> dict:
    if status == "empty":
        return {"status": "empty", "ts": [], "avg": {}, "max": {}, "collector": {"last_sample": None, "running": False}}
    return {
        "status": "ok",
        "ts": [1766750400, 1766793600, 1766836800],
        "avg": {
            "disk.used_pct": [60.0, 61.0, 62.0],
            "mem.available_pct": [46.0, 45.0, 44.0],
            "temp.cpu": [54.0, 56.0, 55.0],
        },
        "max": {"temp.cpu.max": [60.0, 64.0, 63.0]},
        "collector": {"last_sample": 1766836800, "running": True},
    }


class ConsoleHealthApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.old_db_path = db.DB_PATH
        db.DB_PATH = Path(self.temp.name) / "dashboard.db"
        db.init_db()
        self.addCleanup(self._restore_db)

        self.env = patch.dict(os.environ, {
            "RIVENDELL_JWT_SECRET": "test-only-secret-not-for-production",
        })
        self.env.start()
        self.addCleanup(self.env.stop)

        conn = db.get_conn()
        tokens: dict[str, dict[str, str]] = {}
        for role in ("owner", "viewer"):
            cursor = conn.execute(
                "INSERT INTO dashboard_users (email, password_hash, role) VALUES (?, ?, ?)",
                (f"{role}@example.test", auth.hash_password(secrets.token_urlsafe(12)), role),
            )
            tokens[role] = {"Authorization": f"Bearer {auth.create_token({'id': cursor.lastrowid, 'role': role})}"}
        conn.commit()
        conn.close()
        self.owner_headers = tokens["owner"]
        self.viewer_headers = tokens["viewer"]

        self.client = TestClient(server.app)
        self.addCleanup(self.client.close)

    def _restore_db(self) -> None:
        db.DB_PATH = self.old_db_path

    def _get_health(
        self,
        *,
        sensors: dict | None = None,
        history: dict | None = None,
        errors: dict | None = None,
        crash_dirs: tuple[Path, ...] | None = None,
        headers: dict[str, str] | None = None,
    ):
        empty_crashes = Path(self.temp.name) / "empty_crashes"
        empty_crashes.mkdir(exist_ok=True)
        dirs = crash_dirs if crash_dirs is not None else (empty_crashes,)
        with (
            patch.object(console_health.system_sensors, "snapshot", return_value=sensors if sensors is not None else make_sensors()),
            patch.object(console_health.system_history, "query", return_value=history if history is not None else make_history()),
            patch.object(console_health, "api_recent_errors", return_value=errors if errors is not None else {"recent_days": 14, "total": 0, "errors": []}),
            patch.object(console_health, "CRASH_DIRS", dirs),
        ):
            return self.client.get("/api/console/health", headers=headers)

    def test_auth_401_and_403_and_owner_200(self) -> None:
        unauth = self._get_health(headers=None)
        self.assertEqual((unauth.status_code, unauth.json()), (401, {"detail": auth.UNAUTHENTICATED}))

        non_owner = self._get_health(headers=self.viewer_headers)
        self.assertEqual((non_owner.status_code, non_owner.json()), (403, {"detail": auth.FORBIDDEN}))

        owner = self._get_health(headers=self.owner_headers)
        self.assertEqual(owner.status_code, 200)
        self.assertEqual(owner.json()["first"]["title"], "都正常")

    def test_one_limit_and_two_limits_worst_first(self) -> None:
        one = self._get_health(
            sensors=make_sensors(disk_pct=92, disk_level="warn"),
            headers=self.owner_headers,
        ).json()
        self.assertEqual(one["over_limit_count"], 1)
        self.assertEqual(one["first"]["metric"], "disk")
        self.assertTrue(one["first"]["over_limit"])

        two = self._get_health(
            sensors=make_sensors(disk_pct=92, disk_level="warn", mem_avail_pct=8.0, mem_pressure="critical"),
            headers=self.owner_headers,
        ).json()
        self.assertEqual(two["over_limit_count"], 2)
        self.assertEqual(two["first"]["metric"], "memory")
        self.assertEqual(two["first"]["status"], "critical")

    def test_unreadable_sensors_no_history_and_old_errors(self) -> None:
        unreadable = self._get_health(
            sensors={"status": "unavailable", "error": "no smc"},
            history=make_history(status="empty"),
            errors={
                "recent_days": 14,
                "total": 1,
                "errors": [
                    {"name": "ancient-error.log", "size": 100, "mtime": "2020-01-01T00:00:00+00:00", "tail": "old"}
                ],
            },
            headers=self.owner_headers,
        ).json()
        self.assertFalse(unreadable["sources"]["sensors"]["ok"])
        self.assertTrue(unreadable["sources"]["history"]["ok"])
        self.assertTrue(unreadable["sources"]["errors"]["ok"])
        self.assertEqual(unreadable["first"]["status"], "unavailable")
        self.assertNotIn("正常", unreadable["first"]["title"])
        self.assertIsNone(unreadable["metrics"]["disk"]["value"])
        self.assertEqual(unreadable["metrics"]["disk"]["series"], [])
        self.assertEqual(unreadable["errors"], [])

    def test_route_reads_jetsam_and_panic_from_crash_dirs(self) -> None:
        crash_root = Path(self.temp.name) / "diag"
        crash_root.mkdir()
        stamp = datetime.now(timezone.utc) - timedelta(hours=1)
        date_str = stamp.strftime("%Y-%m-%d %H:%M:%S.00 %z")
        jetsam_file = crash_root / f"JetsamEvent-{stamp:%Y-%m-%d-%H%M%S}.ips"
        jetsam_file.write_text(
            json.dumps({"bug_type": "298", "timestamp": date_str}) + "\n"
            + json.dumps({
                "date": date_str,
                "largestProcess": "node",
                "memoryStatus": {"pageSize": 16384},
                "processes": [{"name": "node", "reason": "jettisoned"}],
            }),
            encoding="utf-8",
        )
        os.utime(jetsam_file, (stamp.timestamp(), stamp.timestamp()))
        panic_file = crash_root / "Kernel-2026-12-27.ips"
        panic_date_str = (stamp + timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S.00 %z")
        panic_file.write_text(json.dumps({"bug_type": "210", "timestamp": panic_date_str}) + "\ndo not leak", encoding="utf-8")

        body = self._get_health(crash_dirs=(crash_root, crash_root / "Retired"), headers=self.owner_headers).json()
        self.assertTrue(body["sources"]["crashes"]["ok"])
        self.assertEqual([row["reason"] for row in body["errors"]], ["電腦當機重開", "記憶體不足，系統關掉了 1 個程式"])
        self.assertEqual(body["errors"][1]["name"], "當時最佔記憶體的是 Node.js")
        self.assertEqual(body["errors"][1]["href"], "/ops/health/sensors")


    def test_recent_errors_preserves_keys_and_reports_missing_or_unreadable(self) -> None:
        missing_dir = Path(self.temp.name) / "no_reports"
        with patch.dict(os.environ, {"REPORTS_DIR": str(missing_dir)}):
            missing = errors_route.api_recent_errors()
        self.assertEqual(list(missing.keys())[:3], ["recent_days", "total", "errors"])
        self.assertEqual((missing["recent_days"], missing["total"], missing["errors"]), (14, 0, []))
        self.assertFalse(missing["available"])
        self.assertEqual(missing["unreadable"], 0)
        self.assertEqual(missing["unreadable_mtimes"], [])

        with (
            patch.object(console_health.system_sensors, "snapshot", return_value=make_sensors()),
            patch.object(console_health.system_history, "query", return_value=make_history()),
            patch.dict(os.environ, {"REPORTS_DIR": str(missing_dir)}),
            patch.object(console_health, "CRASH_DIRS", (Path(self.temp.name),)),
        ):
            missing_health = self.client.get("/api/console/health", headers=self.owner_headers).json()
        self.assertFalse(missing_health["sources"]["errors"]["ok"])
        self.assertEqual(missing_health["sources"]["errors"]["reason"], "讀不到最近 7 天的錯誤紀錄")

        reports_dir = Path(self.temp.name) / "reports"
        reports_dir.mkdir()
        broken_link = reports_dir / "harvest-2026-12-27-error.log"
        broken_link.symlink_to(reports_dir / "nonexistent-target.log")
        unreadable_file = reports_dir / "facts-2026-12-27-error.log"
        unreadable_file.write_text("cannot read this", encoding="utf-8")
        real_read_text = Path.read_text

        def fail_read(path_self: Path, *args, **kwargs):
            if path_self == unreadable_file:
                raise PermissionError("denied")
            return real_read_text(path_self, *args, **kwargs)

        with (
            patch.dict(os.environ, {"REPORTS_DIR": str(reports_dir)}),
            patch.object(Path, "read_text", autospec=True, side_effect=fail_read),
        ):
            partial = errors_route.api_recent_errors()
        self.assertEqual(list(partial.keys())[:3], ["recent_days", "total", "errors"])
        self.assertTrue(partial["available"])
        self.assertEqual(partial["unreadable"], 2)
        self.assertEqual(partial["unreadable_mtimes"], [partial["errors"][0]["mtime"]])

        with (
            patch.object(console_health.system_sensors, "snapshot", return_value=make_sensors()),
            patch.object(console_health.system_history, "query", return_value=make_history()),
            patch.dict(os.environ, {"REPORTS_DIR": str(reports_dir)}),
            patch.object(Path, "read_text", autospec=True, side_effect=fail_read),
            patch.object(console_health, "CRASH_DIRS", (Path(self.temp.name),)),
        ):
            partial_health = self.client.get("/api/console/health", headers=self.owner_headers).json()
        self.assertFalse(partial_health["sources"]["errors"]["ok"])
        self.assertEqual(partial_health["sources"]["errors"]["reason"], "2 份錯誤紀錄讀不到")

    def test_route_hides_private_paths_username_and_project_from_json(self) -> None:
        reports_dir = Path(self.temp.name) / "priv_reports"
        reports_dir.mkdir()
        log_file = reports_dir / "AcmeProject-2026-12-27-error.log"
        log_file.write_text("Traceback /Users/alice/Code/AcmeProject/run.py for alice\n", encoding="utf-8")

        crash_root = Path(self.temp.name) / "priv_diag"
        crash_root.mkdir()
        stamp = datetime.now(timezone.utc) - timedelta(hours=1)
        date_str = stamp.strftime("%Y-%m-%d %H:%M:%S.00 %z")
        jetsam_file = crash_root / f"JetsamEvent-{stamp:%Y-%m-%d-%H%M%S}.ips"
        jetsam_file.write_text(
            json.dumps({"bug_type": "298", "timestamp": date_str}) + "\n"
            + json.dumps({
                "date": date_str,
                "largestProcess": "/Users/alice/Code/AcmeProject/alice_worker",
                "memoryStatus": {"pageSize": 16384},
                "processes": [{"name": "/Users/alice/Code/AcmeProject/alice_worker", "reason": "jettisoned"}],
            }),
            encoding="utf-8",
        )
        os.utime(jetsam_file, (stamp.timestamp(), stamp.timestamp()))

        with (
            patch.dict(os.environ, {"REPORTS_DIR": str(reports_dir), "USER": "alice"}),
            patch.object(console_health.system_sensors, "snapshot", return_value=make_sensors()),
            patch.object(console_health.system_history, "query", return_value=make_history()),
            patch.object(console_health, "CRASH_DIRS", (crash_root,)),
        ):
            response = self.client.get("/api/console/health", headers=self.owner_headers)
        self.assertEqual(response.status_code, 200)
        dumped = json.dumps(response.json(), ensure_ascii=False)
        for private in ("/Users/alice", "alice", "AcmeProject"):
            self.assertNotIn(private, dumped)

if __name__ == "__main__":
    unittest.main()
