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
import fcntl, json, os, re, sys
from pathlib import Path

api_arg = sys.argv[2] if len(sys.argv) > 2 else ""
with open(os.environ["FAKE_GH_COUNTER"], "a", encoding="utf-8") as handle:
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    handle.write(api_arg + "\\n")
    handle.flush()
    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

fail_repo = os.environ.get("FAKE_GH_FAIL_REPO", "")
if fail_repo and (f"repos/{fail_repo}/" in api_arg or api_arg == f"repos/{fail_repo}"):
    print(f"secret failure at {os.environ.get('HOME', '')}", file=sys.stderr)
    sys.exit(1)
if api_arg.endswith("/releases/latest"):
    rel_path = os.environ.get("FAKE_GH_RELEASE", "")
    if rel_path and Path(rel_path).exists():
        print(Path(rel_path).read_text(encoding="utf-8"))
        sys.exit(0)
    print("gh: Not Found (HTTP 404)", file=sys.stderr)
    sys.exit(1)
data = json.loads(Path(os.environ["FAKE_GH_DATA"]).read_text(encoding="utf-8"))
flat = [item for entry in data for item in (entry if isinstance(entry, list) else [entry])] if isinstance(data, list) else []
if re.fullmatch(r"repos/[^/]+/[^/]+", api_arg):
    print(json.dumps({"open_issues_count": len(flat)}))
    sys.exit(0)
matched = re.search("[&]page=([0-9]+)$", api_arg)
if matched:
    page = int(matched.group(1))
    print(json.dumps(flat[(page - 1) * 100:page * 100] if isinstance(data, list) else data))
"""


def make_court(project: str, repo: str) -> dict:
    return {
        "version": 1, "project": project, "repo": repo,
        "teams": [{"id": "team-1", "name": "第一組",
                   "dev": {"id": "codex-1", "name": "Codex 1", "executor": "codex"},
                   "qa": {"id": "claude-1", "name": "Claude 1", "executor": "claude"}}],
        "censors": [{"id": "gemini-2", "name": "Gemini 2", "executor": "gemini"},
                    {"id": "claude-2", "name": "Claude 2", "executor": "claude"}],
    }


def make_empty_org(name: str, read_at: str = "2026-12-25T12:00:00+00:00") -> dict:
    return {
        "project": name, "repo": f"org/{name}", "read_at": read_at, "version": None,
        "sources": {key: {"ok": True, "reason": ""} for key in ("court", "issues", "release", "code_runs", "runner")},
        "needs_owner": [], "conflicts": [], "duplicates": [], "plans": [], "daily_focus": None,
        "teams": [], "cards": [],
        "stock": {"total": 0, "no_session": 0, "live_no_label": 0, "by_module": [], "items": [], "next": None},
    }


def make_issue(number: int, title: str, body: str, labels: list[str]) -> dict:
    return {
        "number": number, "title": title, "body": body, "state": "open",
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
        (self.rivendell / ".sk" / "court.json").write_text(json.dumps(make_court("rivendell", "manibari/rivendell")), encoding="utf-8")
        (self.chimes / ".sk" / "court.json").write_text(json.dumps(make_court("ChimesERP", "ChimesAI/ChimesERP")), encoding="utf-8")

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
            "HOME": str(self.home), "SK_CONSOLE_HOME": str(self.home),
            "SK_GH_BIN": str(self.gh_bin), "FAKE_GH_DATA": str(self.gh_data),
            "FAKE_GH_RELEASE": str(self.gh_release), "FAKE_GH_COUNTER": str(self.gh_counter),
        })
        self.env.start()
        self.addCleanup(self.env.stop)

        conn = db.get_conn()
        tokens: dict[str, dict[str, str]] = {}
        for role in ("owner", "viewer"):
            cur = conn.execute(
                "INSERT INTO dashboard_users (email, password_hash, role) VALUES (?, ?, ?)",
                (f"{role}@example.test", auth.hash_password(secrets.token_urlsafe(12)), role),
            )
            tokens[role] = {"Authorization": f"Bearer {auth.create_token({'id': cur.lastrowid, 'role': role})}"}
        conn.commit()
        conn.close()
        self.owner_headers, self.viewer_headers = tokens["owner"], tokens["viewer"]

        console_route._cache.clear()
        self.client = TestClient(server.app)
        self.addCleanup(self.client.close)

    def _restore_db(self) -> None:
        db.DB_PATH = self.old_db_path

    def _issue_call_count(self) -> int:
        if not self.gh_counter.exists():
            return 0
        return sum(1 for line in self.gh_counter.read_text(encoding="utf-8").splitlines() if "/issues?" in line and line.rstrip().endswith("&page=1"))

    def test_auth_requires_login_401_non_owner_403_and_owner_200_on_all_four_routes(self) -> None:
        paths = ("/api/console/projects", "/api/console/overview", "/api/console/rivendell/org", "/api/console/rivendell/stock")
        for path in paths:
            unauth = self.client.get(path)
            self.assertEqual((unauth.status_code, unauth.json()), (401, {"detail": "請先登入"}))
            non_owner = self.client.get(path, headers=self.viewer_headers)
            self.assertEqual((non_owner.status_code, non_owner.json()), (403, {"detail": auth.FORBIDDEN}))
            self.assertEqual(self.client.get(path, headers=self.owner_headers).status_code, 200)

    def test_projects_lists_known_roots_without_paths(self) -> None:
        response = self.client.get("/api/console/projects", headers=self.owner_headers)
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["projects"], [{"id": "rivendell", "name": "rivendell"}, {"id": "ChimesERP", "name": "ChimesERP"}])
        self.assertEqual(payload["problems"], [])
        self.assertTrue(all(set(item) == {"id", "name"} for item in payload["projects"]))
        self.assertNotIn(str(self.home), response.text)

    def test_org_route_returns_model_and_caches_15_seconds(self) -> None:
        self.gh_release.write_text(json.dumps({
            "tag_name": "v1.2.0", "published_at": "2026-12-20T00:00:00Z",
            "html_url": "https://github.com/manibari/rivendell/releases/tag/v1.2.0",
        }), encoding="utf-8")
        clock = [100.0]
        with patch.object(console_route.time, "monotonic", side_effect=lambda: clock[0]):
            first = self.client.get("/api/console/rivendell/org", headers=self.owner_headers)
            self.assertEqual(first.status_code, 200)
            body = first.json()
            self.assertEqual((body["project"], body["repo"], body["version"]["tag"]), ("rivendell", "manibari/rivendell", "v1.2.0"))
            self.assertNotIn("offices", body)
            self.assertNotIn("seats", body)
            self.assertEqual(([team["id"] for team in body["teams"]], body["teams"][0]["dev"]["cards"]), (["team-1"], []))
            self.assertTrue(body["sources"]["court"]["ok"])
            self.assertEqual([card["id"] for card in body["cards"]], ["RIV-064", "RIV-065"])
            self.assertEqual((body["stock"]["total"], body["stock"]["no_session"], body["conflicts"], body["needs_owner"]), (2, 1, [], ["RIV-065"]))
            self.assertNotIn(str(self.home), first.text)
            self.assertEqual(self._issue_call_count(), 1)

            clock[0] = 114.9
            self.assertEqual(self.client.get("/api/console/rivendell/org", headers=self.owner_headers).status_code, 200)
            self.assertEqual(self._issue_call_count(), 1)

            clock[0] = 115.0
            self.assertEqual(self.client.get("/api/console/rivendell/org", headers=self.owner_headers).status_code, 200)
            self.assertEqual(self._issue_call_count(), 2)

    def test_stock_page_keeps_gate_fields_when_graphql_fails(self) -> None:
        issues = [{"number": i, "title": f"ABC-{i} Task", "labels": []} for i in range(1, 53)]
        self.gh_data.write_text(json.dumps([issues]), encoding="utf-8")
        org = self.client.get("/api/console/rivendell/org", headers=self.owner_headers).json()
        page = self.client.get("/api/console/rivendell/stock?offset=50", headers=self.owner_headers).json()
        self.assertEqual(page["read_at"], org["read_at"])
        self.assertFalse(page["sources"]["cards"]["ok"])
        self.assertEqual(len(page["items"]), 2)
        for card in page["items"]:
            self.assertEqual((card["gate"], card["state19"]), (3, "排隊"))
            self.assertIn("沒有紀錄", card["why"])
            self.assertEqual(card["history"], [])
            self.assertIsNone(card["time"]["open_minutes"])

    def test_stock_route_pages_from_cache_caps_limit_and_exposes_read_at_and_sources(self) -> None:
        stock_issues = [
            make_issue(idx, f"RIV-{idx:04d} STK: Stock {idx}", f"zh: 庫存 {idx}\nmodule: mod-{idx % 3}\nversion: -", ["status:in-progress"] if idx <= 2 else [])
            for idx in range(1, 131)
        ]
        self.gh_data.write_text(json.dumps([stock_issues]), encoding="utf-8")
        clock = [200.0]
        with patch.object(console_route.time, "monotonic", side_effect=lambda: clock[0]):
            org_body = self.client.get("/api/console/rivendell/org", headers=self.owner_headers).json()
            self.assertEqual((org_body["stock"]["total"], org_body["stock"]["no_session"], len(org_body["stock"]["items"]), org_body["stock"]["next"]), (130, 2, 50, 50))

            page2 = self.client.get("/api/console/rivendell/stock?offset=50&limit=50", headers=self.owner_headers).json()
            self.assertEqual((len(page2["items"]), page2["items"][0]["id"], page2["next"], page2["read_at"]), (50, "RIV-0051", 100, org_body["read_at"]))
            self.assertTrue(page2["sources"]["issues"]["ok"])

            page3 = self.client.get("/api/console/rivendell/stock?offset=100&limit=50", headers=self.owner_headers).json()
            self.assertEqual((len(page3["items"]), page3["items"][0]["id"], page3["next"], page3["read_at"]), (30, "RIV-0101", None, page2["read_at"]))

            capped = self.client.get("/api/console/rivendell/stock?offset=0&limit=500", headers=self.owner_headers).json()
            self.assertEqual((len(capped["items"]), capped["next"], self._issue_call_count()), (100, 100, 2))

            clock[0] = 220.0
            refreshed = self.client.get("/api/console/rivendell/stock?offset=0&limit=10", headers=self.owner_headers).json()
            self.assertEqual(self._issue_call_count(), 4)
            self.assertTrue(refreshed["read_at"])

    def test_overview_with_one_failing_project_uses_null_counts_and_stock(self) -> None:
        broken_dir = self.home / "Code" / "Personal" / "broken" / ".sk"
        broken_dir.mkdir(parents=True)
        (broken_dir / "court.json").write_text("{not valid json", encoding="utf-8")

        with patch.dict(os.environ, {"FAKE_GH_FAIL_REPO": "ChimesAI/ChimesERP"}):
            response = self.client.get("/api/console/overview", headers=self.owner_headers)
            stock_fail = self.client.get("/api/console/ChimesERP/stock", headers=self.owner_headers)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(str(self.home), response.text)
        self.assertEqual(response.json()["problems"], [])
        items = {entry["id"]: entry for entry in response.json()["projects"]}
        self.assertEqual(set(items), {"broken", "rivendell", "ChimesERP"})

        rivendell = items["rivendell"]
        self.assertEqual((rivendell["name"], rivendell["counts"]["assign"], rivendell["counts"]["merge"], rivendell["needs_owner"]), ("rivendell", 1, 1, 1))
        self.assertEqual(set(rivendell["counts"]), set(console_route.STATIONS))
        self.assertEqual(rivendell["stock"], {"total": 2, "no_session": 1, "live_no_label": 0})
        self.assertTrue(all(src["ok"] for src in rivendell["sources"].values()))

        chimes, broken = items["ChimesERP"], items["broken"]
        self.assertFalse(chimes["sources"]["issues"]["ok"])
        self.assertTrue(chimes["sources"]["issues"]["reason"])
        self.assertEqual((chimes["counts"], chimes["needs_owner"], chimes["stock"]), (None, 0, None))
        self.assertFalse(broken["sources"]["court"]["ok"])
        self.assertTrue(broken["sources"]["court"]["reason"])
        self.assertEqual((broken["counts"], broken["stock"]), (None, None))

        stock_body = stock_fail.json()
        self.assertEqual((stock_fail.status_code, stock_body["items"]), (200, []))
        self.assertFalse(stock_body["sources"]["issues"]["ok"])
        self.assertTrue(stock_body["read_at"])

    def test_unreadable_folder_reports_problems_in_projects_and_overview(self) -> None:
        locked = self.home / "Code" / "Personal" / "locked-proj"
        locked.mkdir(parents=True)
        os.chmod(locked, 0o000)
        self.addCleanup(lambda: os.chmod(locked, 0o755))

        for path in ("/api/console/projects", "/api/console/overview"):
            res = self.client.get(path, headers=self.owner_headers)
            self.assertEqual(res.status_code, 200)
            self.assertNotIn(str(self.home), res.text)
            problems = res.json()["problems"]
            self.assertEqual(len(problems), 1)
            self.assertEqual(problems[0]["path"], "~/Code/Personal/locked-proj")
            self.assertTrue(problems[0]["reason"])

    def test_cache_ttl_starts_after_read_ends_and_two_threads_read_once(self) -> None:
        clock, calls = [100.0], [0]

        def slow_clock_build(project_dir: Path, *, home: Path | None = None) -> dict:
            calls[0] += 1
            clock[0] += 10.0
            return make_empty_org(Path(project_dir).name, read_at=f"t-{calls[0]}")

        with (
            patch.object(console_route, "build_org", side_effect=slow_clock_build),
            patch.object(console_route.time, "monotonic", side_effect=lambda: clock[0]),
        ):
            self.assertEqual(self.client.get("/api/console/rivendell/org", headers=self.owner_headers).status_code, 200)
            clock[0] = 124.9
            self.assertEqual(self.client.get("/api/console/rivendell/org", headers=self.owner_headers).status_code, 200)
            self.assertEqual(calls[0], 1)
            clock[0] = 125.0
            self.assertEqual(self.client.get("/api/console/rivendell/org", headers=self.owner_headers).status_code, 200)
            self.assertEqual(calls[0], 2)

        console_route._cache.clear()
        started, second_waiting, release = threading.Event(), threading.Event(), threading.Event()
        concurrent_calls, lock_entries, statuses = [0], [0], []
        real_lock_for = console_route._lock_for

        def spy_lock_for(project: str) -> threading.Lock:
            lock = real_lock_for(project)
            lock_entries[0] += 1
            if lock_entries[0] == 2:
                second_waiting.set()
            return lock

        def blocking_build(project_dir: Path, *, home: Path | None = None) -> dict:
            concurrent_calls[0] += 1
            started.set()
            release.wait(timeout=5.0)
            return make_empty_org(Path(project_dir).name)

        with (
            patch.object(console_route, "build_org", side_effect=blocking_build),
            patch.object(console_route, "_lock_for", side_effect=spy_lock_for),
        ):
            def hit() -> None:
                statuses.append(self.client.get("/api/console/rivendell/org", headers=self.owner_headers).status_code)

            first_thread, second_thread = threading.Thread(target=hit), threading.Thread(target=hit)
            first_thread.start()
            self.assertTrue(started.wait(timeout=5.0))
            second_thread.start()
            self.assertTrue(second_waiting.wait(timeout=5.0))
            release.set()
            first_thread.join(timeout=5.0)
            second_thread.join(timeout=5.0)
        self.assertEqual((statuses, concurrent_calls[0]), ([200, 200], 1))

    def test_slow_project_does_not_block_other_project_cache_lock(self) -> None:
        slow_started, slow_release, slow_result = threading.Event(), threading.Event(), []

        def fake_build(project_dir: Path, *, home: Path | None = None) -> dict:
            name = Path(project_dir).name
            if name == "rivendell":
                slow_started.set()
                slow_release.wait(timeout=5.0)
            return make_empty_org(name)

        with patch.object(console_route, "build_org", side_effect=fake_build):
            worker = threading.Thread(target=lambda: slow_result.append(self.client.get("/api/console/rivendell/org", headers=self.owner_headers).status_code))
            worker.start()
            self.assertTrue(slow_started.wait(timeout=5.0))
            fast = self.client.get("/api/console/ChimesERP/org", headers=self.owner_headers)
            self.assertEqual((fast.status_code, fast.json()["project"]), (200, "ChimesERP"))
            slow_release.set()
            worker.join(timeout=5.0)
            self.assertEqual((worker.is_alive(), slow_result), (False, [200]))

    def test_overview_reads_projects_in_parallel_at_most_four_at_a_time(self) -> None:
        for index in range(1, 5):
            proj_sk = self.home / "Code" / "Personal" / f"proj-{index}" / ".sk"
            proj_sk.mkdir(parents=True)
            (proj_sk / "court.json").write_text(json.dumps(make_court(f"proj-{index}", f"manibari/proj-{index}")), encoding="utf-8")

        counter_lock, four_reached = threading.Lock(), threading.Event()
        active, peak = 0, 0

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
        self.assertEqual((response.status_code, len(response.json()["projects"])), (200, 6))
        self.assertTrue(four_reached.is_set() and 2 <= peak <= 4)

    def test_unknown_project_and_traversal_return_404(self) -> None:
        paths = ("/api/console/unknown/org", "/api/console/scratch/org", "/api/console/..etc/org", "/api/console/unknown/stock", "/api/console/..etc/stock")
        for path in paths:
            res = self.client.get(path, headers=self.owner_headers)
            self.assertEqual((res.status_code, res.json()), (404, {"detail": "找不到這個專案"}))
        self.assertEqual(self.client.get("/api/console/..%2Fetc/org", headers=self.owner_headers).status_code, 404)
        for handler in (console_route.api_console_org, console_route.api_console_stock):
            with self.assertRaises(console_route.HTTPException) as ctx:
                handler("../etc")
            self.assertEqual((ctx.exception.status_code, ctx.exception.detail), (404, "找不到這個專案"))

    def test_known_project_missing_or_unreadable_court_returns_200_and_masks_court_name(self) -> None:
        root = self.home / "Code" / "Personal"
        miss, lock, sec = root / "known-missing", root / "known-locked", root / "masked-proj" / ".sk"
        for folder in (miss, lock / ".sk", sec, self.home / ".claude"):
            folder.mkdir(parents=True, exist_ok=True)
        (sec / "court.json").write_text(json.dumps(make_court("token=fakeRoute987", "manibari/masked")), encoding="utf-8")
        (self.home / ".claude" / "projects.json").write_text(json.dumps({"known-missing": {"repo": str(miss)}, "known-locked": {"repo": str(lock)}}), encoding="utf-8")
        os.chmod(lock / ".sk", 0o000)
        self.addCleanup(lambda: os.chmod(lock / ".sk", 0o755))
        for path, reason in (("/api/console/known-missing/org", "找不到 .sk/court.json"), ("/api/console/known-missing/stock", "找不到 .sk/court.json"), ("/api/console/known-locked/org", "無法讀取 .sk/court.json")):
            self.assertEqual((self.client.get(path, headers=self.owner_headers).status_code, self.client.get(path, headers=self.owner_headers).json()["sources"]["court"]), (200, {"ok": False, "reason": reason}))
        self.assertEqual(self.client.get("/api/console/unknown/org", headers=self.owner_headers).status_code, 404)
        for path in ("/api/console/projects", "/api/console/overview"):
            self.assertNotIn("fakeRoute987", self.client.get(path, headers=self.owner_headers).text)

    def test_court_file_that_is_not_utf8_does_not_break_the_pages(self) -> None:
        folder = self.home / "Code" / "Personal" / "bad-bytes" / ".sk"
        folder.mkdir(parents=True)
        (folder / "court.json").write_bytes(b"\xff\xfe{}")
        for path in ("/api/console/projects", "/api/console/overview", "/api/console/bad-bytes/stock"):
            self.assertEqual(self.client.get(path, headers=self.owner_headers).status_code, 200, path)
        res = self.client.get("/api/console/bad-bytes/org", headers=self.owner_headers)
        self.assertEqual(res.json()["sources"]["court"], {"ok": False, "reason": "court.json 格式錯誤"})


    def test_hold_in_list_detail_and_overview(self):
        court = self.rivendell / ".sk" / "court.json"
        hold = json.loads((Path(__file__).resolve().parents[3] / ".sk/court.json").read_text())["hold_label"]
        court.write_text(json.dumps(dict(json.loads(court.read_text()), hold_label=hold)))
        labels = ["status:queued", "owner:decide", hold]
        self.gh_data.write_text(json.dumps([[make_issue(64, "RIV-064 Task", "", labels)]]))
        path = "/api/console/rivendell/cards"
        board = self.client.get(path, headers=self.owner_headers).json()
        detail = self.client.get(path + "/64", headers=self.owner_headers).json()
        for card in (board["cards"][0], detail):
            self.assertEqual((card["gate"], card["state19"]), (6, "暫緩"))
            self.assertFalse(card["waits_for_owner"])
            self.assertIn("老闆", card["why"])
            self.assertIn("移除", card["why"])
        overview = self.client.get("/api/console/overview", headers=self.owner_headers).json()
        project = next(p for p in overview["projects"] if p["id"] == "rivendell")
        self.assertEqual((project["needs_owner"], project["counts"]["dev"]), (0, 0))

    def test_runner_stopped_in_list_and_detail(self):
        from scripts.ticket_runner_io import HOLD_LABEL

        labels = ["status:queued", "owner:decide", HOLD_LABEL]
        self.gh_data.write_text(json.dumps([[make_issue(65, "RIV-065 Task", "", labels)]]))
        path = "/api/console/rivendell/cards"
        board = self.client.get(path, headers=self.owner_headers).json()
        detail = self.client.get(path + "/65", headers=self.owner_headers).json()
        for card in (board["cards"][0], detail):
            self.assertEqual((card["gate"], card["state19"]), (6, "卡住"))
            self.assertEqual(card["why"], "自動派工中止，原因在票的留言")
            self.assertFalse(card["waits_for_owner"])

    def test_cards_use_owner_and_share_cache(self):
        path = "/api/console/rivendell/cards"
        for url in (path, path + "/66"):
            self.assertEqual(self.client.get(url).status_code, 401)
            self.assertEqual(self.client.get(url, headers=self.viewer_headers).status_code, 403)
        board = self.client.get(path, headers=self.owner_headers).json()
        self.assertEqual({c["number"] for c in board["cards"]}, {64, 65, 66, 67})
        for card in board["cards"]:
            self.assertNotIn("history", card)
            self.assertIn("gate", card)
            self.assertIn("pr", card)
            self.assertIn("branch", card)
        detail = self.client.get(path + "/66", headers=self.owner_headers).json()
        self.assertEqual(detail["read_at"], board["read_at"])
        self.assertIn("history", detail)
        self.assertIsNone(board["closed"])
        self.assertFalse(board["sources"]["closed"]["ok"])
        self.assertIsNone(board["done_7d"])
        self.assertFalse(board["sources"]["weekly"]["ok"])
        self.assertEqual(self.client.get(path + "/900", headers=self.owner_headers).status_code, 404)
        self.assertEqual(self.client.get("/api/console/unknown/cards", headers=self.owner_headers).status_code, 404)


    def test_closed_cards_share_owner_cache_and_keep_history_out_of_list(self):
        path = "/api/console/rivendell/cards"
        summary = dict(number=88, id="ABC-88", title="測試", url="https://github.com/example/demo/issues/88",
                       closed_at="2026-12-26T16:00:00Z")
        detail = dict(summary, created_at="2026-12-25T01:00:00Z", gate=19, history=[])
        for url in (path, path + "/88"):
            self.assertEqual(self.client.get(url).status_code, 401)
            self.assertEqual(self.client.get(url, headers=self.viewer_headers).status_code, 403)
        with patch("console.org.read_closed", return_value=([detail], {"ok": True})) as read:
            board = self.client.get(path, headers=self.owner_headers).json()
            card = self.client.get(path + "/88", headers=self.owner_headers).json()
        read.assert_called_once()
        self.assertEqual(board["closed"], [summary])
        self.assertNotIn(88, [c["number"] for c in board["cards"]])
        self.assertEqual(card["read_at"], board["read_at"])
        self.assertEqual(card["open_minutes"], 39 * 60)
        self.assertEqual((card["gate"], card["closed_at"], card["history"]), (19, summary["closed_at"], []))


if __name__ == "__main__":
    unittest.main()
