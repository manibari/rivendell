"""Tests for gate/passed stations, owner flag on work, plans, daily_focus, and duplicates."""
from __future__ import annotations

from datetime import timedelta
import json
import unittest

from test_fixtures import NOW, OrgFixtureTestCase, card_by_id, make_issue, stock_by_id, team_by_id


class OrgEdgeRulesTest(OrgFixtureTestCase):
    def test_gate_waiting_passed_and_owner_decide_with_work_label(self) -> None:
        self.write_issues([
            make_issue(1, "RIV-401", "GATE", "Waiting gate", labels=["gate:waiting"]),
            make_issue(2, "RIV-402", "PASS", "Passed QA", labels=["status:passed", "team:1"]),
            make_issue(3, "RIV-403", "OWNW", "Work waiting owner", labels=["status:in-progress", "owner:decide", "team:2"]),
            make_issue(4, "RIV-404", "CONG", "Two gate labels", labels=["gate:waiting", "gate:returned"]),
        ])
        org = self.run_build()
        self.assertEqual(org["stock"]["total"], 0)
        self.assertEqual(org["stock"]["no_session"], 0)
        self.assertEqual((card_by_id(org, "RIV-401")["station"], card_by_id(org, "RIV-401")["state"]), ("gate", "waiting-gate"))
        self.assertEqual((card_by_id(org, "RIV-402")["station"], card_by_id(org, "RIV-402")["state"]), ("qa", "passed"))
        self.assertEqual(card_by_id(org, "RIV-402")["person"], "claude-1")

        card403 = card_by_id(org, "RIV-403")
        self.assertEqual((card403["station"], card403["state"]), ("dev", "waiting-owner"))
        self.assertTrue(card403["waits_for_owner"])
        self.assertEqual(card403["team"], "team-2")
        self.assertEqual(org["needs_owner"], ["RIV-403"])

        card404 = card_by_id(org, "RIV-404")
        self.assertEqual((card404["station"], card404["state"]), ("draft", "returned"))
        self.assertEqual(org["conflicts"], ["RIV-404"])

    def test_plans_and_daily_focus_excluded_from_flow_and_stock(self) -> None:
        self.write_issues([
            make_issue(
                10, "RIV-062", "PLAN", "Console plan", zh="控制台大計畫",
                labels=["status:in-progress", "owner:decide"],
                sub_issues_summary={"total": 5, "completed": 2, "percent_completed": 40},
            ),
            make_issue(11, "", "", "", raw_title="每日重點", labels=["gate:waiting"]),
            make_issue(12, "RIV-412", "REAL", "Real card", labels=["gate:passed"]),
            make_issue(13, "RIV-413", "STK", "Stock card", labels=[]),
        ])
        org = self.run_build()
        self.assertEqual([card["id"] for card in org["cards"]], ["RIV-412"])
        self.assertEqual([item["id"] for item in org["stock"]["items"]], ["RIV-413"])
        self.assertEqual(org["needs_owner"], [])
        self.assertEqual(org["plans"], [{
            "id": "RIV-062",
            "number": 10,
            "title": "Console plan",
            "zh": "控制台大計畫",
            "url": "https://github.com/manibari/rivendell/issues/10",
            "done": 2,
            "total": 5,
        }])
        self.assertEqual(org["daily_focus"], {
            "number": 11,
            "url": "https://github.com/manibari/rivendell/issues/11",
        })

        self.write_issues([make_issue(12, "RIV-412", "REAL", "Real card", labels=["gate:passed"])])
        org_none = self.run_build()
        self.assertEqual(org_none["plans"], [])
        self.assertIsNone(org_none["daily_focus"])

    def test_duplicate_ticket_ids_stay_in_list_and_attach_no_runs_or_runner(self) -> None:
        self.write_issues([
            make_issue(50, "RIV-450", "DUP", "First duplicate", labels=["status:in-progress"]),
            make_issue(51, "RIV-450", "DUP", "Second duplicate", labels=["status:merge"]),
            make_issue(52, "RIV-452", "OK", "Normal card", labels=["status:in-progress"]),
        ])
        self.add_live_run("20261225-115000-codex-450", "RIV-450", "codex", 10, session_id="launcher-dup")
        self.write_events(
            "20261225-115000-codex-450",
            [json.dumps({"type": "thread.started", "thread_id": "exec-dup"})],
        )
        self.write_runner({
            "current": {
                "repo": "manibari/rivendell",
                "ticket": "RIV-450",
                "session_id": "runner-dup",
                "session_state": "running",
                "started_at": (NOW - timedelta(minutes=3)).isoformat(),
            },
        })
        self.add_live_run("20261225-115200-gemini-452", "RIV-452", "gemini", 8, session_id="launcher-ok")
        self.write_events(
            "20261225-115200-gemini-452",
            [json.dumps({"type": "thread.started", "thread_id": "exec-ok"})],
        )

        org = self.run_build()
        self.assertEqual(org["duplicates"], [
            {"id": "RIV-450", "number": 50},
            {"id": "RIV-450", "number": 51},
        ])
        dup_stock = stock_by_id(org, "RIV-450")
        self.assertEqual((dup_stock["number"], dup_stock["station"], dup_stock["state"]), (50, "stock", "no-session"))
        self.assertIsNone(dup_stock["session_id"])
        self.assertIsNone(dup_stock["started_by"])

        dup_merge = card_by_id(org, "RIV-450")
        self.assertEqual((dup_merge["number"], dup_merge["station"], dup_merge["state"]), (51, "merge", "merging"))
        self.assertIsNone(dup_merge["session_id"])
        self.assertIsNone(dup_merge["started_by"])

        self.assertIsNone(team_by_id(org, "team-1")["dev"]["session"])
        ok_card = card_by_id(org, "RIV-452")
        self.assertEqual((ok_card["session_id"], ok_card["started_by"]), ("exec-ok", "launcher-ok"))


if __name__ == "__main__":
    unittest.main()
