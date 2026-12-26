"""Tests for gate/passed stations, owner flag on work, plans, daily_focus, and duplicates."""
from __future__ import annotations

from datetime import timedelta
import json
import os
import unittest

from test_fixtures import DEFAULT_COURT, NOW, OrgFixtureTestCase, card_by_id, make_issue, stock_by_id, team_by_id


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
                "session_pid": os.getpid(),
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

    def test_duplicate_ticket_ids_count_plans_and_cards_together_and_ignore_daily_focus(self) -> None:
        self.write_issues([
            make_issue(
                60, "RIV-460", "PLAN", "Plan with dup id",
                sub_issues_summary={"total": 2, "completed": 1},
            ),
            make_issue(61, "RIV-460", "CARD", "Card with dup id", labels=["status:in-progress"]),
            make_issue(62, "", "", "", raw_title="每日重點"),
            make_issue(63, "", "", "", raw_title="每日重點"),
            make_issue(64, "RIV-464", "OK", "Unique card", labels=["gate:passed"]),
        ])
        self.add_live_run("20261225-115000-codex-460", "RIV-460", "codex", 5)
        org = self.run_build()
        self.assertEqual(org["duplicates"], [
            {"id": "RIV-460", "number": 60},
            {"id": "RIV-460", "number": 61},
        ])
        self.assertEqual(len(org["plans"]), 1)
        dup_card = stock_by_id(org, "RIV-460")
        self.assertEqual((dup_card["station"], dup_card["state"]), ("stock", "no-session"))

    def test_multiple_daily_focus_keeps_newest_by_number_and_lists_others_in_extra(self) -> None:
        self.write_issues([
            make_issue(11, "", "", "", raw_title="每日重點"),
            make_issue(25, "", "", "", raw_title="每日重點"),
            make_issue(18, "", "", "", raw_title="每日重點"),
            make_issue(30, "RIV-470", "OK", "Normal card", labels=["gate:passed"]),
        ])
        org = self.run_build()
        self.assertEqual(org["daily_focus"], {
            "number": 25,
            "url": "https://github.com/manibari/rivendell/issues/25",
        })
        self.assertEqual(org["daily_focus_extra"], [
            {"number": 18, "url": "https://github.com/manibari/rivendell/issues/18"},
            {"number": 11, "url": "https://github.com/manibari/rivendell/issues/11"},
        ])
        self.assertEqual([card["id"] for card in org["cards"]], ["RIV-470"])

    def test_odd_values_do_not_break_the_project(self) -> None:
        odd = make_issue(73, "RIV-483", "ODD", "Circled number", labels=["status:queued", "team:①", "team:²"])
        no_labels = {**make_issue(74, "RIV-484", "ODD", "Labels are a number"), "labels": 5}
        self.write_issues([odd, no_labels])
        self.write_runner({"pid": 1, "current": {
            "repo": "manibari/rivendell", "ticket": "RIV-483", "session_id": "s", "session_pid": 10**30,
        }})
        org = self.run_build()
        card = card_by_id(org, "RIV-483")
        self.assertEqual((card["state"], card["team"]), ("queued", None))
        self.assertEqual(stock_by_id(org, "RIV-484")["state"], "open")

    def test_a_lost_session_is_not_working_while_the_runner_lives(self) -> None:
        self.write_issues([make_issue(72, "RIV-482", "WORK", "In progress", labels=["status:in-progress"])])
        for state, pid in (("missing", None), ("working", 99999999)):
            self.write_runner({
                "pid": os.getpid(),
                "current": {
                    "repo": "manibari/rivendell",
                    "ticket": "RIV-482",
                    "session_id": "runner-lost-1",
                    "session_state": state,
                    "session_pid": pid,
                    "started_at": (NOW - timedelta(minutes=2)).isoformat(),
                },
            })
            card = stock_by_id(self.run_build(), "RIV-482")
            self.assertEqual((card["station"], card["state"]), ("stock", "no-session"), state)

    def test_runner_without_session_id_or_dead_pid_does_not_mark_working(self) -> None:
        self.write_issues([
            make_issue(70, "RIV-480", "WORK", "In progress", labels=["status:in-progress"]),
            make_issue(71, "RIV-481", "OPEN", "Unlabeled", labels=[]),
        ])
        self.write_runner({
            "pid": os.getpid(),
            "current": {
                "repo": "manibari/rivendell",
                "ticket": "RIV-480",
                "session_id": None,
                "session_state": "starting",
                "session_pid": os.getpid(),
                "started_at": (NOW - timedelta(minutes=2)).isoformat(),
            },
        })
        org_no_sess = self.run_build()
        card_no_sess = stock_by_id(org_no_sess, "RIV-480")
        self.assertEqual((card_no_sess["station"], card_no_sess["state"]), ("stock", "no-session"))

        self.write_runner({
            "pid": os.getpid(),
            "current": {
                "repo": "manibari/rivendell",
                "ticket": "RIV-480",
                "session_id": "runner-dead-1",
                "session_state": "working",
                "session_pid": 99999999,
                "started_at": (NOW - timedelta(minutes=2)).isoformat(),
            },
        })
        org_dead_sess = self.run_build()
        card_dead_sess = stock_by_id(org_dead_sess, "RIV-480")
        self.assertEqual((card_dead_sess["station"], card_dead_sess["state"]), ("stock", "no-session"))

        self.write_runner({
            "pid": 99999999,
            "current": {
                "repo": "manibari/rivendell",
                "ticket": "RIV-481",
                "session_id": "runner-dead-2",
                "session_state": "working",
                "started_at": (NOW - timedelta(minutes=2)).isoformat(),
            },
        })
        org_dead_open = self.run_build()
        card_dead_open = stock_by_id(org_dead_open, "RIV-481")
        self.assertEqual((card_dead_open["station"], card_dead_open["state"]), ("stock", "open"))

    def test_long_labels_with_the_same_masked_text_stay_apart(self) -> None:
        gate, release = "station_gate_" + "a" * 30, "station_deploying_" + "b" * 30
        team = "team:" + "c" * 40
        self.write_court({**DEFAULT_COURT, "stations": {"gate": gate, "release": release}})
        self.write_issues([
            make_issue(90, "RIV-490", "GAT", "At the gate only", labels=[gate, team]),
            make_issue(91, "RIV-491", "REL", "At release only", labels=[release]),
        ])
        org = self.run_build()
        self.assertEqual(card_by_id(org, "RIV-490")["station"], "gate")
        self.assertEqual(card_by_id(org, "RIV-491")["station"], "release")
        self.assertEqual(org["conflicts"], [])
        for name in (gate, release, team):
            self.assertNotIn(name, json.dumps(org, ensure_ascii=False))

    def test_a_run_of_another_executor_is_not_the_work_of_the_labeled_team(self) -> None:
        self.write_issues([
            make_issue(92, "RIV-492", "QAX", "Label of team 1, QA run of team 2", labels=["status:qa", "team:1"]),
            make_issue(93, "RIV-493", "DVX", "Label of team 1, gemini writes", labels=["status:in-progress", "team:1"]),
        ])
        self.add_finished_run("20261225-110000-gemini-492", "RIV-492", "gemini", 40)
        self.add_live_run("20261225-115000-codex-492", "RIV-492", "codex", 10)
        self.add_live_run("20261225-115500-gemini-493", "RIV-493", "gemini", 5)
        org = self.run_build()
        qa_card, dev_card, team = card_by_id(org, "RIV-492"), card_by_id(org, "RIV-493"), team_by_id(org, "team-1")
        self.assertEqual((qa_card["person"], qa_card["session_id"], qa_card["minutes"]), ("claude-1", None, None))
        self.assertIsNone(team["qa"]["session"])
        self.assertEqual((dev_card["team"], dev_card["state"], dev_card["minutes"]), ("team-1", "working", 5))
        self.assertIsNone(team["dev"]["session"])


if __name__ == "__main__":
    unittest.main()
