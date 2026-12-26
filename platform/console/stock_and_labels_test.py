"""Tests for Chinese station maps, team labels, stock summaries, conflicts, and performance."""
from __future__ import annotations

import time
import unittest
from unittest.mock import patch

from test_fixtures import (
    DEFAULT_COURT,
    OrgFixtureTestCase,
    card_by_id,
    make_issue,
    stock_by_id,
    team_by_id,
)
from console import org as console_org


class ConsoleLabelsStockSpeedTest(OrgFixtureTestCase):
    def test_chinese_station_map_overrides_single_entries_and_keeps_defaults(self) -> None:
        self.write_court({
            **DEFAULT_COURT,
            "stations": {
                "queued": "狀態：排隊",
                "work": "狀態：進行中",
                "check": "狀態：審查",
                "returned": "狀態：退回",
            },
        })
        self.write_issues([
            make_issue(1, "RIV-501", "QUE", "Chinese queued", labels=["狀態：排隊", "team:1"]),
            make_issue(2, "RIV-502", "DEV", "Chinese live", labels=["狀態：進行中"]),
            make_issue(3, "RIV-503", "NOS", "Chinese no session", labels=["狀態：進行中"]),
            make_issue(4, "RIV-504", "QA", "Chinese qa", labels=["狀態：審查", "team:2"]),
            make_issue(5, "RIV-505", "RET", "Chinese returned", labels=["狀態：退回", "team:1"]),
            make_issue(6, "RIV-506", "MRG", "Default merge still works", labels=["status:merge"]),
            make_issue(7, "RIV-507", "OLD", "Old default ignored", labels=["status:queued"]),
        ])
        self.add_live_run("20261225-115000-codex-502", "RIV-502", "codex", 10)
        org = self.run_build()
        self.assertTrue(org["sources"]["court"]["ok"])
        self.assertEqual((card_by_id(org, "RIV-501")["station"], card_by_id(org, "RIV-501")["state"]), ("dev", "queued"))
        self.assertEqual((card_by_id(org, "RIV-502")["station"], card_by_id(org, "RIV-502")["state"]), ("dev", "working"))
        self.assertEqual((stock_by_id(org, "RIV-503")["station"], stock_by_id(org, "RIV-503")["state"]), ("stock", "no-session"))
        self.assertEqual((card_by_id(org, "RIV-504")["station"], card_by_id(org, "RIV-504")["state"]), ("qa", "in-review"))
        self.assertEqual((card_by_id(org, "RIV-505")["station"], card_by_id(org, "RIV-505")["state"]), ("qa", "returned"))
        self.assertEqual((card_by_id(org, "RIV-506")["station"], card_by_id(org, "RIV-506")["state"]), ("merge", "merging"))
        self.assertEqual((stock_by_id(org, "RIV-507")["station"], stock_by_id(org, "RIV-507")["state"]), ("stock", "open"))

    def test_team_label_numeric_and_id_take_precedence_over_writer_run(self) -> None:
        self.write_issues([
            make_issue(1, "RIV-601", "NUM", "Team by number", labels=["status:in-progress", "team:2"]),
            make_issue(2, "RIV-602", "ID", "Team by id", labels=["status:qa", "team:team-1"]),
            make_issue(3, "RIV-603", "RUN", "Fallback to writer run", labels=["status:in-progress"]),
        ])
        self.add_live_run("20261225-115000-codex-601", "RIV-601", "codex", 10)
        self.add_finished_run("20261225-110000-gemini-602", "RIV-602", "gemini", 60)
        self.add_live_run("20261225-115000-codex-603", "RIV-603", "codex", 10)
        org = self.run_build()

        card601 = card_by_id(org, "RIV-601")
        self.assertEqual((card601["team"], card601["person"]), ("team-2", "gemini-1"))
        self.assertEqual(team_by_id(org, "team-2")["dev"]["cards"], ["RIV-601"])

        card602 = card_by_id(org, "RIV-602")
        self.assertEqual((card602["team"], card602["person"]), ("team-1", "claude-1"))
        self.assertEqual(team_by_id(org, "team-1")["qa"]["cards"], ["RIV-602"])

        card603 = card_by_id(org, "RIV-603")
        self.assertEqual((card603["team"], card603["person"]), ("team-1", "codex-1"))
        self.assertEqual(team_by_id(org, "team-1")["dev"]["cards"], ["RIV-603"])

    def test_stock_summary_by_module_largest_first_and_first_50_with_next(self) -> None:
        issues: list[dict] = [
            make_issue(1, "RIV-700", "FLOW", "Flow card", labels=["gate:passed"]),
        ]
        issue_num = 2
        for mod_name, count in (("gamma", 10), ("alpha", 30), ("beta", 20)):
            for idx in range(count):
                labels = [f"module:{mod_name}"]
                if mod_name == "alpha" and idx < 4:
                    labels.append("status:in-progress")
                issues.append(make_issue(issue_num, f"RIV-{700 + issue_num}", "STK", f"Stock {issue_num}", labels=labels))
                issue_num += 1
        for _ in range(5):
            issues.append(make_issue(issue_num, f"RIV-{700 + issue_num}", "UNM", f"No module {issue_num}"))
            issue_num += 1
        self.write_issues(issues)

        org = self.run_build()
        self.assertEqual([card["id"] for card in org["cards"]], ["RIV-700"])
        stock = org["stock"]
        self.assertEqual(stock["total"], 65)
        self.assertEqual(stock["no_session"], 4)
        self.assertEqual(stock["live_no_label"], 0)
        self.assertEqual(stock["by_module"], [
            {"module": "alpha", "count": 30},
            {"module": "beta", "count": 20},
            {"module": "gamma", "count": 10},
            {"module": "未分類", "count": 5},
        ])
        self.assertEqual(len(stock["items"]), 50)
        self.assertEqual(stock["next"], 50)

        self.write_issues(issues[:21])
        org_small = self.run_build()
        self.assertEqual(org_small["stock"]["total"], 20)
        self.assertEqual(len(org_small["stock"]["items"]), 20)
        self.assertIsNone(org_small["stock"]["next"])

    def test_conflicts_uses_later_station_and_includes_gate_labels(self) -> None:
        self.write_issues([
            make_issue(1, "RIV-801", "C1", "Release and merge", labels=["status:merge", "status:release"]),
            make_issue(2, "RIV-802", "C2", "Review and merge", labels=["status:merge", "status:review"]),
            make_issue(3, "RIV-803", "C3", "Returned and qa", labels=["status:qa", "status:returned"]),
            make_issue(4, "RIV-804", "C4", "In progress and queued", labels=["status:in-progress", "status:queued"]),
            make_issue(5, "RIV-805", "C5", "Gate passed and queued", labels=["gate:passed", "status:queued"]),
        ])
        org = self.run_build()
        self.assertEqual(org["conflicts"], ["RIV-801", "RIV-802", "RIV-803", "RIV-804", "RIV-805"])
        self.assertEqual((card_by_id(org, "RIV-801")["station"], card_by_id(org, "RIV-801")["state"]), ("release", "waiting-live"))
        self.assertEqual((card_by_id(org, "RIV-802")["station"], card_by_id(org, "RIV-802")["state"]), ("censor", "waiting-acceptance"))
        self.assertEqual((card_by_id(org, "RIV-803")["station"], card_by_id(org, "RIV-803")["state"]), ("qa", "returned"))
        self.assertEqual((stock_by_id(org, "RIV-804")["station"], stock_by_id(org, "RIV-804")["state"]), ("stock", "no-session"))
        self.assertEqual((card_by_id(org, "RIV-805")["station"], card_by_id(org, "RIV-805")["state"]), ("dev", "queued"))

    def test_1000_issues_and_500_runs_builds_under_2_seconds_reading_once(self) -> None:
        issues: list[dict] = []
        for num in range(1, 1001):
            ticket_id = f"RIV-{num:04d}"
            mod = f"mod-{num % 10}"
            if num <= 50:
                labels = [f"module:{mod}", "status:in-progress"]
            elif num <= 100:
                labels = [f"module:{mod}", "status:queued", "team:1"]
            else:
                labels = [f"module:{mod}"]
            issues.append(make_issue(num, ticket_id, "PERF", f"Ticket {num}", labels=labels))
        self.write_issues(issues)
        for idx in range(500):
            ticket_num = (idx % 50) + 1
            self.add_finished_run(f"20261225-{idx:06d}-codex-{ticket_num}", f"RIV-{ticket_num:04d}", "codex", 60)

        gh_log = self.home / "gh.log"
        load_runs_calls = 0
        real_load_runs = console_org.load_code_runs

        def spy_load_runs(*args: object, **kwargs: object) -> tuple:
            nonlocal load_runs_calls
            load_runs_calls += 1
            return real_load_runs(*args, **kwargs)

        with patch.object(console_org, "load_code_runs", side_effect=spy_load_runs):
            started = time.perf_counter()
            org = self.run_build({"FAKE_GH_LOG": str(gh_log)})
            elapsed = time.perf_counter() - started

        self.assertLess(elapsed, 2.0, f"build_org took {elapsed:.3f}s")
        self.assertEqual(load_runs_calls, 1)
        gh_lines = gh_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(sum(1 for line in gh_lines if "/issues?" in line and line.endswith("&page=1")), 2)
        self.assertEqual(len(org["cards"]), 100)
        self.assertEqual(org["stock"]["total"], 900)
        self.assertEqual(len(org["stock"]["items"]), 50)
        self.assertEqual(org["stock"]["next"], 50)


if __name__ == "__main__":
    unittest.main()
