"""Tests for the read-only development console org rules."""
from __future__ import annotations

from collections import Counter
from datetime import timedelta
import os
import unittest

from test_fixtures import (
    CARD_KEYS,
    DEFAULT_COURT,
    NOW,
    OrgFixtureTestCase,
    card_by_id,
    make_issue,
    stock_by_id,
    team_by_id,
)
from console import STATIONS


class BuildOrgRulesTest(OrgFixtureTestCase):
    def test_rule_owner_decide_or_gate_returned_without_status_goes_to_draft(self) -> None:
        self.write_issues([
            make_issue(1, "RIV-101", "RET", "Returned ticket", zh="退回票", labels=["gate:returned"]),
            make_issue(2, "RIV-141", "OWN", "Owner ticket", zh="等決定", labels=["owner:decide"]),
            make_issue(3, "RIV-142", "WITH-STATUS", "Status wins", labels=["gate:returned", "status:merge"]),
        ])
        self.add_live_run("20261225-115000-codex-ret", "RIV-101", "codex", 10)
        org = self.run_build()
        self.assertNotIn("offices", org)
        returned_card = card_by_id(org, "RIV-101")
        self.assertEqual((returned_card["station"], returned_card["state"]), ("draft", "returned"))
        self.assertIsNone(returned_card["team"])
        self.assertIsNone(returned_card["person"])
        self.assertEqual(returned_card["zh"], "退回票")
        self.assertFalse(returned_card["waits_for_owner"])

        owner_card = card_by_id(org, "RIV-141")
        self.assertEqual((owner_card["station"], owner_card["state"]), ("draft", "waiting-owner"))
        self.assertTrue(owner_card["waits_for_owner"])
        self.assertEqual(org["needs_owner"], ["RIV-141"])

        status_card = card_by_id(org, "RIV-142")
        self.assertEqual((status_card["station"], status_card["state"]), ("merge", "merging"))
        self.assertEqual(org["conflicts"], ["RIV-142"])

    def test_rule_in_progress_live_writer_run_goes_to_dev_working_and_counts_rounds(self) -> None:
        worktree = self.project / ".claude" / "worktrees" / "codex-102"
        worktree.mkdir(parents=True)
        self.write_issues([
            make_issue(2, "RIV-102", "DEV", "Active coding", labels=["status:in-progress"]),
            make_issue(3, "RIV-103", "FIX", "Fix round", labels=["status:in-progress"]),
        ])
        self.write_run("20261225-114730-codex-dev", {
            "pid": os.getpid(),
            "executor": "codex",
            "worktree": str(worktree),
            "ticket": "RIV-102",
            "session_id": "12345678-aaaa-4bbb-8ccc-123456789abc",
            "model": "gpt-5.3-codex",
            "started_at": (NOW - timedelta(minutes=12, seconds=30)).isoformat(),
        })
        self.add_finished_run("20261225-100000-gemini-103", "RIV-103", "gemini", 60)
        self.add_finished_run("20261225-103000-codex-103", "RIV-103", "codex", 30)
        self.add_live_run("20261225-115000-gemini-103", "RIV-103", "gemini", 10, model="gemini-2.5-pro")

        org = self.run_build()
        card102 = card_by_id(org, "RIV-102")
        self.assertEqual(card102["station"], "dev")
        self.assertEqual(card102["state"], "working")
        self.assertEqual(card102["team"], "team-1")
        self.assertEqual(card102["person"], "codex-1")
        self.assertEqual(card102["minutes"], 12)
        self.assertIsNone(card102["session_id"])
        self.assertEqual(card102["started_by"], "12345678-aaaa-4bbb-8ccc-123456789abc")
        self.assertEqual(card102["model"], "gpt-5.3-codex")
        self.assertEqual(card102["round"], 1)

        card103 = card_by_id(org, "RIV-103")
        self.assertEqual(card103["station"], "dev")
        self.assertEqual(card103["state"], "working")
        self.assertEqual(card103["team"], "team-2")
        self.assertEqual(card103["person"], "gemini-1")
        self.assertEqual(card103["round"], 2)

        team1_dev = team_by_id(org, "team-1")["dev"]
        team2_dev = team_by_id(org, "team-2")["dev"]
        self.assertEqual(team1_dev["cards"], ["RIV-102"])
        self.assertEqual(team1_dev["session"]["ticket"], "RIV-102")
        self.assertEqual(team2_dev["cards"], ["RIV-103"])
        self.assertEqual(team2_dev["session"]["ticket"], "RIV-103")

    def test_rule_status_merge_goes_to_merge(self) -> None:
        self.write_issues([
            make_issue(4, "RIV-104", "MRG", "Merge ticket", labels=["status:merge"]),
        ])
        self.add_finished_run("20261225-100000-codex-104", "RIV-104", "codex", 60)
        org = self.run_build()
        card = card_by_id(org, "RIV-104")
        self.assertEqual(card["station"], "merge")
        self.assertEqual(card["state"], "merging")
        self.assertIsNone(card["team"])
        self.assertIsNone(card["person"])
        self.assertEqual(card["round"], 1)

    def test_rule_status_release_goes_to_release(self) -> None:
        self.write_issues([
            make_issue(5, "RIV-105", "REL", "Release ticket", labels=["status:release", "status:review"]),
        ])
        org = self.run_build()
        card = card_by_id(org, "RIV-105")
        self.assertEqual(card["station"], "release")
        self.assertEqual(card["state"], "waiting-live")
        self.assertIsNone(card["team"])
        self.assertIsNone(card["person"])
        self.assertEqual(org["conflicts"], ["RIV-105"])

    def test_rule_status_review_picks_censor_who_is_not_writer_and_handles_no_censor(self) -> None:
        self.write_issues([
            make_issue(6, "RIV-106", "CEN-CODEX", "Written by codex", labels=["status:review"]),
            make_issue(7, "RIV-107", "CEN-GEM", "Written by gemini", labels=["status:review"]),
            make_issue(8, "RIV-108", "CEN-NONE", "No writer run", labels=["status:review"]),
        ])
        self.add_finished_run("20261225-100000-codex-106", "RIV-106", "codex", 60)
        self.add_finished_run("20261225-100000-gemini-107", "RIV-107", "gemini", 60)
        self.add_finished_run("20261225-102000-codex-107", "RIV-107", "codex", 40)

        org = self.run_build()
        card106 = card_by_id(org, "RIV-106")
        self.assertEqual(card106["station"], "censor")
        self.assertEqual(card106["state"], "waiting-acceptance")
        self.assertEqual(card106["person"], "gemini-2")
        self.assertIsNone(card106["team"])
        self.assertFalse(card106["waits_for_owner"])

        card107 = card_by_id(org, "RIV-107")
        self.assertEqual(card107["station"], "censor")
        self.assertEqual(card107["state"], "waiting-acceptance")
        self.assertEqual(card107["person"], "claude-2")

        card108 = card_by_id(org, "RIV-108")
        self.assertEqual(card108["station"], "censor")
        self.assertEqual(card108["state"], "waiting-acceptance")
        self.assertEqual(card108["person"], "gemini-2")

        self.write_court({
            **DEFAULT_COURT,
            "censors": [{"id": "gemini-2", "name": "Gemini 2", "executor": "gemini"}],
        })
        org_no_censor = self.run_build()
        card107_none = card_by_id(org_no_censor, "RIV-107")
        self.assertEqual(card107_none["station"], "censor")
        self.assertEqual(card107_none["state"], "no-censor")
        self.assertIsNone(card107_none["person"])
        self.assertTrue(card107_none["waits_for_owner"])
        self.assertEqual(org_no_censor["needs_owner"], ["RIV-107"])

    def test_rule_status_returned_and_qa_labels_go_to_qa(self) -> None:
        self.write_issues([
            make_issue(20, "RIV-120", "QARET", "QA returned", labels=["status:returned", "team:1"]),
            make_issue(21, "RIV-121", "QAREV", "QA label", labels=["status:qa", "team:2"]),
        ])
        self.add_live_run("20261225-115500-codex-121", "RIV-121", "codex", 5, session_id="qa-lbl-sess", model="gpt-5.3")
        org = self.run_build()

        returned_card = card_by_id(org, "RIV-120")
        self.assertEqual((returned_card["station"], returned_card["state"]), ("qa", "returned"))
        self.assertEqual((returned_card["team"], returned_card["person"]), ("team-1", "claude-1"))
        self.assertEqual(team_by_id(org, "team-1")["qa"]["cards"], ["RIV-120"])

        qa_card = card_by_id(org, "RIV-121")
        self.assertEqual((qa_card["station"], qa_card["state"]), ("qa", "in-review"))
        self.assertEqual((qa_card["team"], qa_card["person"]), ("team-2", "codex-2"))
        self.assertIsNone(qa_card["session_id"])
        self.assertEqual(qa_card["started_by"], "qa-lbl-sess")
        self.assertEqual(qa_card["minutes"], 5)
        self.assertEqual(team_by_id(org, "team-2")["qa"]["cards"], ["RIV-121"])

    def test_rule_in_progress_finished_writer_stays_at_dev_finished(self) -> None:
        self.write_issues([
            make_issue(9, "RIV-109", "QA-WAIT", "Waiting QA", labels=["status:in-progress"]),
            make_issue(10, "RIV-110", "QA-LIVE", "QA running", labels=["status:in-progress"]),
        ])
        self.add_finished_run("20261225-100000-codex-109", "RIV-109", "codex", 60)
        self.add_finished_run("20261225-103000-claude-109", "RIV-109", "claude", 30)
        self.add_finished_run("20261225-104000-codex-109-2", "RIV-109", "codex", 20)
        self.add_finished_run("20261225-100000-gemini-110", "RIV-110", "gemini", 60)
        self.add_live_run("20261225-115500-codex-110", "RIV-110", "codex", 5, session_id="qa-sess-2", model="gpt-5.3-codex")

        org = self.run_build()
        card109 = card_by_id(org, "RIV-109")
        self.assertEqual(card109["station"], "dev")
        self.assertEqual(card109["state"], "finished")
        self.assertEqual(card109["team"], "team-1")
        self.assertEqual(card109["person"], "codex-1")
        self.assertEqual(card109["round"], 2)
        self.assertEqual(team_by_id(org, "team-1")["dev"]["cards"], ["RIV-109"])
        self.assertEqual(team_by_id(org, "team-1")["qa"]["cards"], [])
        self.assertIsNone(team_by_id(org, "team-1")["qa"]["session"])

        card110 = card_by_id(org, "RIV-110")
        self.assertEqual(card110["station"], "dev")
        self.assertEqual(card110["state"], "finished")
        self.assertEqual(card110["team"], "team-2")
        self.assertEqual(card110["person"], "gemini-1")
        self.assertEqual(team_by_id(org, "team-2")["dev"]["cards"], ["RIV-110"])
        self.assertEqual(team_by_id(org, "team-2")["qa"]["cards"], [])
        self.assertIsNone(team_by_id(org, "team-2")["qa"]["session"])

    def test_rule_in_progress_dead_writer_without_summary_is_stalled(self) -> None:
        self.write_issues([
            make_issue(11, "RIV-111", "DEAD", "Stalled run", labels=["status:in-progress"]),
        ])
        self.add_dead_run(
            "20261225-114000-codex-dead",
            "RIV-111",
            "codex",
            20,
            session_id="dead-sess-1",
            model="gpt-5.3-codex",
        )
        org = self.run_build()
        card = card_by_id(org, "RIV-111")
        self.assertEqual(card["station"], "dev")
        self.assertEqual(card["state"], "stalled")
        self.assertEqual(card["team"], "team-1")
        self.assertEqual(card["person"], "codex-1")
        self.assertEqual(card["minutes"], 20)
        self.assertIsNone(card["session_id"])
        self.assertEqual(card["started_by"], "dead-sess-1")
        self.assertEqual(card["model"], "gpt-5.3-codex")
        self.assertEqual(card["round"], 1)
        self.assertTrue(card["waits_for_owner"])
        self.assertEqual(org["needs_owner"], ["RIV-111"])
        dev = team_by_id(org, "team-1")["dev"]
        self.assertEqual(dev["cards"], ["RIV-111"])
        self.assertIsNone(dev["session"])

    def test_rule_in_progress_runner_current_goes_to_dev_working_team_null(self) -> None:
        self.write_issues([
            make_issue(12, "RIV-112", "RUN", "Runner active", labels=["status:in-progress"]),
        ])
        self.write_runner({
            "current": {
                "repo": "manibari/rivendell",
                "ticket": "RIV-112",
                "session_id": "runner-sess-1",
                "session_state": "running",
                "session_pid": os.getpid(),
                "started_at": (NOW - timedelta(minutes=7)).isoformat(),
            },
        })
        org = self.run_build()
        card = card_by_id(org, "RIV-112")
        self.assertEqual(card["station"], "dev")
        self.assertEqual(card["state"], "working")
        self.assertIsNone(card["team"])
        self.assertIsNone(card["person"])
        self.assertEqual(card["minutes"], 7)
        self.assertEqual(card["session_id"], "runner-sess-1")
        self.assertEqual(card["round"], 1)
        for team in org["teams"]:
            self.assertEqual(team["dev"]["cards"], [])
            self.assertEqual(team["qa"]["cards"], [])

    def test_rule_in_progress_no_run_goes_to_stock_no_session(self) -> None:
        self.write_issues([make_issue(13, "RIV-113", "ASN", "Assigned only", labels=["status:in-progress"])])
        org = self.run_build()
        self.assertEqual(org["cards"], [])
        self.assertEqual(org["stock"]["total"], 1)
        self.assertEqual(org["stock"]["no_session"], 1)
        card = stock_by_id(org, "RIV-113")
        self.assertEqual(card["station"], "stock")
        self.assertEqual(card["state"], "no-session")
        self.assertIsNone(card["team"])
        self.assertIsNone(card["person"])

    def test_rule_status_queued_goes_to_dev_queued(self) -> None:
        self.write_issues([make_issue(14, "RIV-143", "QUE", "Queued ticket", labels=["status:queued", "team:1"])])
        org = self.run_build()
        card = card_by_id(org, "RIV-143")
        self.assertEqual(card["station"], "dev")
        self.assertEqual(card["state"], "queued")
        self.assertEqual(card["team"], "team-1")
        self.assertEqual(card["person"], "codex-1")
        self.assertEqual(team_by_id(org, "team-1")["dev"]["cards"], ["RIV-143"])

    def test_rule_gate_passed_goes_to_assign_waiting_team(self) -> None:
        self.write_issues([make_issue(14, "RIV-114", "PAS", "Passed ticket", labels=["gate:passed"])])
        org = self.run_build()
        card = card_by_id(org, "RIV-114")
        self.assertEqual(card["station"], "assign")
        self.assertEqual(card["state"], "waiting-team")

    def test_rule_else_goes_to_stock_open(self) -> None:
        self.write_issues([make_issue(15, "RIV-115", "NEW", "Unreviewed ticket", zh="待把關")])
        org = self.run_build()
        self.assertEqual(org["cards"], [])
        self.assertEqual(org["stock"]["total"], 1)
        self.assertEqual(org["stock"]["no_session"], 0)
        card = stock_by_id(org, "RIV-115")
        self.assertEqual(card["station"], "stock")
        self.assertEqual(card["state"], "open")
        self.assertEqual(card["zh"], "待把關")

    def test_rule_live_writer_never_moves_station_and_no_label_stays_in_stock(self) -> None:
        self.write_issues([
            make_issue(31, "RIV-131", "OPEN", "Live open", labels=[]),
            make_issue(32, "RIV-132", "PASS", "Live gate passed", labels=["gate:passed"]),
            make_issue(33, "RIV-133", "DRFT", "Live draft", labels=["owner:decide"]),
            make_issue(34, "RIV-134", "MRG", "Live merge", labels=["status:merge"]),
            make_issue(35, "RIV-135", "QUE", "Live queued", labels=["status:queued"]),
        ])
        for num in range(131, 136):
            self.add_live_run(f"20261225-115000-codex-{num}", f"RIV-{num}", "codex", 10)
        org = self.run_build()
        self.assertEqual(org["stock"]["total"], 1)
        self.assertEqual(org["stock"]["live_no_label"], 1)
        self.assertEqual((stock_by_id(org, "RIV-131")["station"], stock_by_id(org, "RIV-131")["state"]), ("stock", "working-no-label"))
        self.assertEqual((card_by_id(org, "RIV-132")["station"], card_by_id(org, "RIV-132")["state"]), ("assign", "waiting-team"))
        self.assertEqual((card_by_id(org, "RIV-133")["station"], card_by_id(org, "RIV-133")["state"]), ("draft", "waiting-owner"))
        self.assertEqual((card_by_id(org, "RIV-134")["station"], card_by_id(org, "RIV-134")["state"]), ("merge", "merging"))
        self.assertEqual((card_by_id(org, "RIV-135")["station"], card_by_id(org, "RIV-135")["state"]), ("dev", "queued"))

    def test_each_open_ticket_is_in_cards_exactly_once_and_needs_owner(self) -> None:
        self.write_issues([
            make_issue(1, "RIV-201", "A", "Draft", labels=["gate:returned", "owner:decide"]),
            make_issue(2, "RIV-202", "B", "Stock open"),
            make_issue(3, "RIV-203", "C", "Assign", labels=["gate:passed"]),
            make_issue(4, "RIV-204", "D", "Live dev", labels=["status:in-progress"]),
            make_issue(5, "RIV-205", "E", "Stalled dev", labels=["status:in-progress"]),
            make_issue(6, "RIV-206", "F", "Finished dev", labels=["status:in-progress"]),
            make_issue(7, "RIV-207", "G", "Merge", labels=["status:merge"]),
            make_issue(8, "RIV-208", "H", "Censor", labels=["status:review"]),
            make_issue(9, "RIV-209", "I", "Release", labels=["status:release", "owner:decide"]),
            make_issue(10, "RIV-210", "J", "Stock no session", labels=["status:in-progress"]),
            {"number": 99, "title": "RIV-999 PR: Ignore PR", "state": "open", "pull_request": {}, "labels": []},
            {"number": 100, "title": "Not a ticket", "state": "open", "labels": []},
        ])
        self.add_live_run("20261225-115000-gemini-204", "RIV-204", "gemini", 10)
        self.add_dead_run("20261225-113000-codex-205", "RIV-205", "codex", 30)
        self.add_finished_run("20261225-110000-codex-206", "RIV-206", "codex", 60)
        self.add_finished_run("20261225-110000-codex-208", "RIV-208", "codex", 60)

        org = self.run_build()
        self.assertEqual(
            set(org),
            {
                "project", "repo", "read_at", "version", "sources", "needs_owner",
                "conflicts", "duplicates", "plans", "daily_focus", "daily_focus_extra", "teams", "cards", "stock",
            },
        )
        card_ids = [card["id"] for card in org["cards"]]
        expected_flow = ["RIV-201", "RIV-203", "RIV-204", "RIV-205", "RIV-206", "RIV-207", "RIV-208", "RIV-209"]
        self.assertEqual(Counter(card_ids), Counter(expected_flow))
        for card in org["cards"]:
            self.assertEqual(set(card), CARD_KEYS)
            self.assertIn(card["station"], STATIONS)
            self.assertNotEqual(card["station"], "stock")
        # An issue with no ticket ID counts too: a dropped issue would look like no work.
        self.assertEqual(org["stock"]["total"], 3)
        self.assertEqual(org["stock"]["no_session"], 1)
        self.assertEqual([item["id"] for item in org["stock"]["items"]], ["RIV-202", "RIV-210", "#100"])
        self.assertEqual(org["needs_owner"], ["RIV-201", "RIV-205", "RIV-209"])
        for team in org["teams"]:
            for role in ("dev", "qa"):
                self.assertNotIn("tickets", team[role])
                self.assertTrue(all(isinstance(item, str) for item in team[role]["cards"]))
        self.assertTrue(all(src["ok"] for src in org["sources"].values()))


if __name__ == "__main__":
    unittest.main()
