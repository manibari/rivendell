"""Tests for the read-only development console API routes."""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import stat
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import auth  # noqa: E402
from lib import db  # noqa: E402
from routes import console as console_route  # noqa: E402
import server  # noqa: E402

FAKE_GH = """#!/usr/bin/env python3
import fcntl
import json
import os
import re
import sys
from pathlib import Path

api_arg = sys.argv[2] if len(sys.argv) > 2 else ""
with open(os.environ["FAKE_GH_COUNTER"], "a", encoding="utf-8") as handle:
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    handle.write(api_arg + "\\n")
    handle.flush()
    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

fail_repo = os.environ.get("FAKE_GH_FAIL_REPO", "")
if fail_repo and f"repos/{fail_repo}/" in api_arg:
    print(f"secret failure at {os.environ.get('HOME', '')}", file=sys.stderr)
    sys.exit(1)

if api_arg.endswith("/releases/latest"):
    rel_path = os.environ.get("FAKE_GH_RELEASE", "")
    if rel_path and Path(rel_path).exists():
        print(Path(rel_path).read_text(encoding="utf-8"))
        sys.exit(0)
    print("gh: Not Found (HTTP 404)", file=sys.stderr)
    sys.exit(1)

ISSUES = re.search("[&]page=([0-9]+)$", api_arg)
if ISSUES:
    data = json.loads(Path(os.environ["FAKE_GH_DATA"]).read_text(encoding="utf-8"))
    if isinstance(data, list):
        flat = [item for entry in data for item in (entry if isinstance(entry, list) else [entry])]
        page = int(ISSUES.group(1))
        data = flat[(page - 1) * 100:page * 100]
    print(json.dumps(data))
"""


def make_court(project: str, repo: str) -> dict:
    return {
        "version": 1,
        "project": project,
        "repo": repo,
        "teams": [{
            "id": "team-1",
            "name": "第一組",
            "dev": {"id": "codex-1", "name": "Codex 1", "executor": "codex"},
            "qa": {"id": "claude-1", "name": "Claude 1", "executor": "claude"},
        }],
        "censors": [
            {"id": "gemini-2", "name": "Gemini 2", "executor": "gemini"},
            {"id": "claude-2", "name": "Claude 2", "executor": "claude"},
        ],
    }


def make_empty_org(name: str) -> dict:
    return {
        "project": name,
        "repo": f"org/{name}",
        "read_at": "2026-12-25T12:00:00+00:00",
        "version": None,
        "sources": {key: {"ok": True, "reason": ""} for key in ("court", "issues", "release", "code_runs", "runner")},
        "needs_owner": [],
        "conflicts": [],
        "teams": [],
        "cards": [],
        "stock": {"total": 0, "no_session": 0, "by_module": [], "items": [], "next": None},
    }


def make_issue(number: int, title: str, body: str, labels: list[str]) -> dict:
    return {
        "number": number,
        "title": title,
        "body": body,
        "state": "open",
        "html_url": f"https://github.com/manibari/rivendell/issues/{number}",
        "labels": [{"name": label} for label in labels],
    }


class ConsoleApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        self.old_db_path = db.DB_PATH
        db.DB_PATH = self.home / "dashboard.db"
        db.init_db()
        self.addCleanup(self._restore_db)

        self.rivendell = self.home / "Code" / "Personal" / "rivendell"
        self.chimes = self.home / "Code" / "Chimes" / "ChimesERP"
        self.no_court = self.home / "Code" / "Personal" / "scratch"
        for folder in (self.rivendell / ".sk", self.chimes / ".sk", self.no_court):
            folder.mkdir(parents=True)
        (self.rivendell / ".sk" / "court.json").write_text(
            json.dumps(make_court("rivendell", "manibari/rivendell")),
            encoding="utf-8",
        )
        (self.chimes / ".sk" / "court.json").write_text(
            json.dumps(make_court("ChimesERP", "ChimesAI/ChimesERP")),
            encoding="utf-8",
        )

        self.gh_data = self.home / "issues.json"
        self.gh_release = self.home / "release.json"
        self.gh_counter = self.home / "gh_count.txt"
        self.gh_data.write_text(json.dumps([[
            make_issue(64, "RIV-064 CONSOLE-ORG: Read-only org model", "zh: 控制台組織圖", ["gate:passed"]),
            make_issue(65, "RIV-065 CONSOLE-UI: Needs decision", "zh: 需要決定", ["status:merge", "owner:decide"]),
            make_issue(66, "RIV-066 CONSOLE-STK: Stock open", "zh: 庫存票\nmodule: console\nversion: -", []),
            make_issue(67, "RIV-067 CONSOLE-NS: No session", "zh: 無本機工作\nmodule: console\nversion: -", ["status:in-progress"]),
        ]]), encoding="utf-8")
        self.gh_bin = self.home / "fake-gh"
        self.gh_bin.write_text(FAKE_GH, encoding="utf-8")
        self.gh_bin.chmod(self.gh_bin.stat().st_mode | stat.S_IXUSR)

        self.env = patch.dict(os.environ, {
            "RIVENDELL_JWT_SECRET": "test-only-secret-not-for-production",
            "HOME": str(self.home),
            "SK_CONSOLE_HOME": str(self.home),
            "SK_GH_BIN": str(self.gh_bin),
            "FAKE_GH_DATA": str(self.gh_data),
            "FAKE_GH_RELEASE": str(self.gh_release),
            "FAKE_GH_COUNTER": str(self.gh_counter),
        })
        self.env.start()
        self.addCleanup(self.env.stop)

        conn = db.get_conn()
        cursor = conn.execute(
            "INSERT INTO dashboard_users (email, password_hash, role) VALUES (?, ?, ?)",
            ("owner@example.test", auth.hash_password(secrets.token_urlsafe(12)), "owner"),
        )
        conn.commit()
        self.owner_headers = {"Authorization": f"Bearer {auth.create_token({'id': cursor.lastrowid, 'role': 'owner'})}"}
        conn.close()

        console_route._cache.clear()
        self.client = TestClient(server.app)
        self.addCleanup(self.client.close)

    def _restore_db(self) -> None:
        db.DB_PATH = self.old_db_path

    def _issue_call_count(self) -> int:
        if not self.gh_counter.exists():
            return 0
        return sum(1 for line in self.gh_counter.read_text(encoding="utf-8").splitlines() if "/issues?" in line and line.rstrip().endswith("&page=1"))

    def test_unauthenticated_requests_return_401(self) -> None:
        paths = (
            "/api/console/projects",
            "/api/console/overview",
            "/api/console/rivendell/org",
            "/api/console/rivendell/stock",
        )
        for path in paths:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.json(), {"detail": "請先登入"})

    def test_projects_lists_known_roots_without_paths(self) -> None:
        response = self.client.get("/api/console/projects", headers=self.owner_headers)
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(
            payload["projects"],
            [
                {"id": "rivendell", "name": "rivendell"},
                {"id": "ChimesERP", "name": "ChimesERP"},
            ],
        )
        for item in payload["projects"]:
            self.assertEqual(set(item), {"id", "name"})
        self.assertNotIn(str(self.home), response.text)

    def test_org_route_returns_model_and_caches_15_seconds(self) -> None:
        self.gh_release.write_text(json.dumps({
            "tag_name": "v1.2.0",
            "published_at": "2026-12-20T00:00:00Z",
            "html_url": "https://github.com/manibari/rivendell/releases/tag/v1.2.0",
        }), encoding="utf-8")
        clock = [100.0]
        with patch.object(console_route.time, "monotonic", side_effect=lambda: clock[0]):
            first = self.client.get("/api/console/rivendell/org", headers=self.owner_headers)
            self.assertEqual(first.status_code, 200)
            body = first.json()
            self.assertEqual(body["project"], "rivendell")
            self.assertEqual(body["repo"], "manibari/rivendell")
            self.assertEqual(body["version"]["tag"], "v1.2.0")
            self.assertNotIn("offices", body)
            self.assertNotIn("seats", body)
            self.assertEqual([team["id"] for team in body["teams"]], ["team-1"])
            self.assertEqual(body["teams"][0]["dev"]["cards"], [])
            self.assertTrue(body["sources"]["court"]["ok"])
            self.assertEqual([card["id"] for card in body["cards"]], ["RIV-064", "RIV-065"])
            self.assertEqual(body["stock"]["total"], 2)
            self.assertEqual(body["stock"]["no_session"], 1)
            self.assertEqual(body["conflicts"], [])
            self.assertEqual(body["needs_owner"], ["RIV-065"])
            self.assertNotIn(str(self.home), first.text)
            self.assertEqual(self._issue_call_count(), 1)

            clock[0] = 114.9
            second = self.client.get("/api/console/rivendell/org", headers=self.owner_headers)
            self.assertEqual(second.status_code, 200)
            self.assertEqual(self._issue_call_count(), 1)

            clock[0] = 115.0
            third = self.client.get("/api/console/rivendell/org", headers=self.owner_headers)
            self.assertEqual(third.status_code, 200)
            self.assertEqual(self._issue_call_count(), 2)

    def test_stock_route_pages_from_cache_and_caps_limit_at_100(self) -> None:
        stock_issues = [
            make_issue(
                idx,
                f"RIV-{idx:04d} STK: Stock {idx}",
                f"zh: 庫存 {idx}\nmodule: mod-{idx % 3}\nversion: -",
                ["status:in-progress"] if idx <= 2 else [],
            )
            for idx in range(1, 131)
        ]
        self.gh_data.write_text(json.dumps([stock_issues]), encoding="utf-8")
        clock = [200.0]
        with patch.object(console_route.time, "monotonic", side_effect=lambda: clock[0]):
            org_res = self.client.get("/api/console/rivendell/org", headers=self.owner_headers)
            self.assertEqual(org_res.status_code, 200)
            org_stock = org_res.json()["stock"]
            self.assertEqual(org_stock["total"], 130)
            self.assertEqual(org_stock["no_session"], 2)
            self.assertEqual(len(org_stock["items"]), 50)
            self.assertEqual(org_stock["next"], 50)

            page2 = self.client.get("/api/console/rivendell/stock?offset=50&limit=50", headers=self.owner_headers)
            self.assertEqual(page2.status_code, 200)
            body2 = page2.json()
            self.assertEqual(len(body2["items"]), 50)
            self.assertEqual(body2["items"][0]["id"], "RIV-0051")
            self.assertEqual(body2["next"], 100)

            page3 = self.client.get("/api/console/rivendell/stock?offset=100&limit=50", headers=self.owner_headers)
            self.assertEqual(page3.status_code, 200)
            body3 = page3.json()
            self.assertEqual(len(body3["items"]), 30)
            self.assertEqual(body3["items"][0]["id"], "RIV-0101")
            self.assertIsNone(body3["next"])

            capped = self.client.get("/api/console/rivendell/stock?offset=0&limit=500", headers=self.owner_headers)
            self.assertEqual(capped.status_code, 200)
            self.assertEqual(len(capped.json()["items"]), 100)
            self.assertEqual(capped.json()["next"], 100)
            self.assertEqual(self._issue_call_count(), 1)

    def test_overview_with_one_failing_project_keeps_both_and_returns_200(self) -> None:
        broken_dir = self.home / "Code" / "Personal" / "broken" / ".sk"
        broken_dir.mkdir(parents=True)
        (broken_dir / "court.json").write_text("{not valid json", encoding="utf-8")

        with patch.dict(os.environ, {"FAKE_GH_FAIL_REPO": "ChimesAI/ChimesERP"}):
            response = self.client.get("/api/console/overview", headers=self.owner_headers)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(str(self.home), response.text)
        items = {entry["id"]: entry for entry in response.json()["projects"]}
        self.assertEqual(set(items), {"broken", "rivendell", "ChimesERP"})

        rivendell = items["rivendell"]
        self.assertEqual(rivendell["name"], "rivendell")
        self.assertEqual(set(rivendell["counts"]), set(console_route.STATIONS))
        self.assertEqual(rivendell["counts"]["assign"], 1)
        self.assertEqual(rivendell["counts"]["merge"], 1)
        self.assertEqual(rivendell["needs_owner"], 1)
        self.assertEqual(rivendell["stock"], {"total": 2, "no_session": 1})
        self.assertTrue(all(src["ok"] for src in rivendell["sources"].values()))

        chimes = items["ChimesERP"]
        self.assertFalse(chimes["sources"]["issues"]["ok"])
        self.assertTrue(chimes["sources"]["issues"]["reason"])
        self.assertEqual(sum(chimes["counts"].values()), 0)
        self.assertEqual(chimes["needs_owner"], 0)
        self.assertEqual(chimes["stock"], {"total": 0, "no_session": 0})

        broken = items["broken"]
        self.assertFalse(broken["sources"]["court"]["ok"])
        self.assertTrue(broken["sources"]["court"]["reason"])
        self.assertEqual(broken["stock"], {"total": 0, "no_session": 0})

    def test_slow_project_does_not_block_other_project_cache_lock(self) -> None:
        slow_started = threading.Event()
        slow_release = threading.Event()
        slow_result: list[int] = []

        def fake_build(project_dir: Path, *, home: Path | None = None) -> dict:
            name = Path(project_dir).name
            if name == "rivendell":
                slow_started.set()
                slow_release.wait(timeout=5.0)
            return make_empty_org(name)

        with patch.object(console_route, "build_org", side_effect=fake_build):
            def run_slow() -> None:
                res = self.client.get("/api/console/rivendell/org", headers=self.owner_headers)
                slow_result.append(res.status_code)

            worker = threading.Thread(target=run_slow)
            worker.start()
            self.assertTrue(slow_started.wait(timeout=5.0))
            fast = self.client.get("/api/console/ChimesERP/org", headers=self.owner_headers)
            self.assertEqual(fast.status_code, 200)
            self.assertEqual(fast.json()["project"], "ChimesERP")
            slow_release.set()
            worker.join(timeout=5.0)
            self.assertFalse(worker.is_alive())
            self.assertEqual(slow_result, [200])

    def test_overview_reads_projects_in_parallel_at_most_four_at_a_time(self) -> None:
        for index in range(1, 5):
            proj_sk = self.home / "Code" / "Personal" / f"proj-{index}" / ".sk"
            proj_sk.mkdir(parents=True)
            (proj_sk / "court.json").write_text(
                json.dumps(make_court(f"proj-{index}", f"manibari/proj-{index}")),
                encoding="utf-8",
            )

        counter_lock = threading.Lock()
        active = 0
        peak = 0
        four_reached = threading.Event()

        def fake_build(project_dir: Path, *, home: Path | None = None) -> dict:
            nonlocal active, peak
            with counter_lock:
                active += 1
                peak = max(peak, active)
                if active >= 4:
                    four_reached.set()
            four_reached.wait(timeout=5.0)
            with counter_lock:
                active -= 1
            return make_empty_org(Path(project_dir).name)

        with patch.object(console_route, "build_org", side_effect=fake_build):
            response = self.client.get("/api/console/overview", headers=self.owner_headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["projects"]), 6)
        self.assertTrue(four_reached.is_set())
        self.assertGreaterEqual(peak, 2)
        self.assertLessEqual(peak, 4)

    def test_unknown_project_and_traversal_return_404(self) -> None:
        paths = (
            "/api/console/unknown/org",
            "/api/console/scratch/org",
            "/api/console/..etc/org",
            "/api/console/unknown/stock",
            "/api/console/..etc/stock",
        )
        for path in paths:
            response = self.client.get(path, headers=self.owner_headers)
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json(), {"detail": "找不到這個專案"})
        encoded = self.client.get("/api/console/..%2Fetc/org", headers=self.owner_headers)
        self.assertEqual(encoded.status_code, 404)
        with self.assertRaises(console_route.HTTPException) as ctx:
            console_route.api_console_org("../etc")
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertEqual(ctx.exception.detail, "找不到這個專案")
        with self.assertRaises(console_route.HTTPException) as stock_ctx:
            console_route.api_console_stock("../etc")
        self.assertEqual(stock_ctx.exception.status_code, 404)
        self.assertEqual(stock_ctx.exception.detail, "找不到這個專案")


if __name__ == "__main__":
    unittest.main()
