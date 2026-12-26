"""Restart, crash settlement, intent recovery, and duplicate-start tests for sk runner."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import signal
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ticket_runner_test_helpers import RIV, TicketRunnerTestBase, riv_issue


def make_previous_state(
    *,
    current: dict | None,
    status: str = "interrupted",
    stop_reason: str | None = "signal",
    consecutive_failures: int = 0,
) -> dict:
    return {
        "version": 1,
        "status": status,
        "pid": 12345,
        "started_at": "2026-12-25T10:00:00.000000Z",
        "updated_at": "2026-12-25T10:01:00.000000Z",
        "repos": [RIV],
        "max_tickets": 3,
        "completed_tickets": 0,
        "consecutive_failures": consecutive_failures,
        "stop_requested": False,
        "stop_reason": stop_reason,
        "current": current,
    }


class TicketRunnerRecoveryTests(TicketRunnerTestBase):
    def test_resume_live_session_after_restart_without_starting_second(self) -> None:
        existing_id = "beef1234"
        self.write_runner_state(
            make_previous_state(
                current={
                    "repo": RIV,
                    "ticket": "RIV-060",
                    "issue": 60,
                    "title": "RIV-060 TEST: Resumed ticket",
                    "kind": "feature",
                    "session_id": existing_id,
                    "session_name": "runner RIV-060",
                    "session_state": "working",
                    "session_pid": os.getpid(),
                    "started_at": "2026-12-25T10:00:00.000000Z",
                    "blocked_since": None,
                    "lost_polls": 0,
                    "read_failures": 0,
                }
            )
        )
        self.write_gh_state(issues={RIV: [riv_issue(60, labels=["runner:feature", "gate:passed"])]})
        self.write_claude_state(
            sessions={
                existing_id: {
                    "id": existing_id,
                    "name": "runner RIV-060",
                    "cwd": str(self.repo_dir.resolve()),
                    "plan": [
                        {"state": "working", "alive": True},
                        {
                            "state": "done",
                            "alive": True,
                            "gh_action": {"repo": RIV, "issue": 60, "add_label": "status:review"},
                        },
                    ],
                    "poll_index": 0,
                    "stopped": False,
                }
            }
        )

        proc = self.run_cli("start", "--max", "3")
        self.assertEqual(proc.returncode, 0, proc.stderr)

        claude_state = self.read_claude_state()
        self.assertEqual(claude_state["started"], [])
        self.assertEqual(claude_state["stopped"], [existing_id])
        self.assertNotIn("deadbeef", claude_state["stopped"])

        history = self.read_history()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["session_id"], existing_id)
        self.assertEqual(history[0]["result"], "finished")

    def test_restart_read_failure_preserves_current_and_resumes_next_start(self) -> None:
        existing_id = "beef5678"
        self.write_runner_state(
            make_previous_state(
                current={
                    "repo": RIV,
                    "ticket": "RIV-061",
                    "issue": 61,
                    "title": "RIV-061 TEST: Preserved across read errors",
                    "kind": "fix",
                    "session_id": existing_id,
                    "session_name": "runner RIV-061",
                    "session_state": "working",
                    "session_pid": os.getpid(),
                    "started_at": "2026-12-25T10:00:00.000000Z",
                    "blocked_since": None,
                    "lost_polls": 0,
                    "read_failures": 0,
                }
            )
        )
        self.write_gh_state(issues={RIV: [riv_issue(61, labels=["runner:fix", "gate:passed"])]})
        self.write_claude_state(
            fail_agents=3,
            sessions={
                existing_id: {
                    "id": existing_id,
                    "name": "runner RIV-061",
                    "cwd": str(self.repo_dir.resolve()),
                    "plan": [
                        {"state": "working", "alive": True},
                        {
                            "state": "done",
                            "alive": True,
                            "gh_action": {"repo": RIV, "issue": 61, "add_label": "status:review"},
                        },
                    ],
                    "poll_index": 0,
                    "stopped": False,
                }
            },
        )

        first = self.run_cli("start", "--max", "3", poll="0.005")
        self.assertEqual(first.returncode, 2)
        self.assertIn(f"claude attach {existing_id}", first.stderr)
        state_after_error = self.read_runner_state()
        self.assertEqual(state_after_error["status"], "error")
        self.assertEqual(state_after_error["stop_reason"], "read_error")
        self.assertIsNotNone(state_after_error["current"])
        self.assertEqual(state_after_error["current"]["session_id"], existing_id)
        self.assertEqual(self.read_claude_state()["started"], [])

        second = self.run_cli("start", "--max", "3", poll="0.005")
        self.assertEqual(second.returncode, 0, second.stderr)
        claude_state = self.read_claude_state()
        self.assertEqual(claude_state["started"], [])
        self.assertEqual(claude_state["stopped"], [existing_id])
        history = self.read_history()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["session_id"], existing_id)
        self.assertEqual(history[0]["result"], "finished")

    def test_crash_missing_session_settles_lost_and_counts_for_two_in_a_row(self) -> None:
        crashed_id = "dead0001"
        self.write_runner_state(
            make_previous_state(
                status="running",
                stop_reason=None,
                current={
                    "repo": RIV,
                    "ticket": "RIV-062",
                    "issue": 62,
                    "title": "RIV-062 TEST: Crashed session",
                    "kind": "fix",
                    "session_id": crashed_id,
                    "session_name": "runner RIV-062",
                    "session_state": "working",
                    "session_pid": 999999,
                    "started_at": "2026-12-25T10:00:00.000000Z",
                    "blocked_since": None,
                    "lost_polls": 0,
                    "read_failures": 0,
                },
            )
        )
        self.write_gh_state(
            issues={
                RIV: [
                    riv_issue(62, labels=["runner:fix", "gate:passed"]),
                    riv_issue(63, labels=["runner:fix", "gate:passed"]),
                    riv_issue(64, labels=["runner:fix", "gate:passed"]),
                ]
            },
            labels={RIV: ["status:review"]},
        )
        self.write_claude_state(default_plan=[{"state": "done", "alive": True}])

        proc = self.run_cli("start", "--max", "3", poll="0.005")
        self.assertEqual(proc.returncode, 1)

        claude_state = self.read_claude_state()
        self.assertEqual([item["name"] for item in claude_state["started"]], ["runner RIV-063"])

        gh_state = self.read_gh_state()
        self.assertEqual(
            gh_state["added_labels"][0],
            {"repo": RIV, "issue": 62, "labels": ["runner:hold"]},
        )
        self.assertIn("lost", gh_state["comments"][0]["body"])
        self.assertIn(f"claude attach {crashed_id}", gh_state["comments"][0]["body"])

        tg_log = self.read_telegram_log()
        self.assertEqual(len(tg_log), 2)
        self.assertIn("lost", tg_log[0]["text"])
        self.assertIn(f"claude attach {crashed_id}", tg_log[0]["text"])

        history = self.read_history()
        self.assertEqual(
            [(item["ticket"], item["result"], item["session_id"]) for item in history],
            [
                ("RIV-062", "lost", crashed_id),
                ("RIV-063", "unfinished", claude_state["started"][0]["id"]),
            ],
        )
        self.assertEqual(self.read_runner_state()["stop_reason"], "two_failures")

    def test_crash_dead_or_missing_session_settles_finished_when_issue_done(self) -> None:
        dead_id = "dead0002"
        self.write_runner_state(
            make_previous_state(
                status="running",
                stop_reason=None,
                current={
                    "repo": RIV,
                    "ticket": "RIV-065",
                    "issue": 65,
                    "title": "RIV-065 TEST: Finished before crash",
                    "kind": "feature",
                    "session_id": dead_id,
                    "session_name": "runner RIV-065",
                    "session_state": "working",
                    "session_pid": 999998,
                    "started_at": "2026-12-25T10:00:00.000000Z",
                    "blocked_since": None,
                    "lost_polls": 0,
                    "read_failures": 0,
                },
            )
        )
        self.write_gh_state(
            issues={RIV: [riv_issue(65, labels=["runner:feature", "status:review"])]},
            labels={RIV: ["status:review"]},
        )
        self.write_claude_state(
            sessions={
                dead_id: {
                    "id": dead_id,
                    "name": "runner RIV-065",
                    "cwd": str(self.repo_dir.resolve()),
                    "plan": [{"state": "working", "alive": False, "dead_pid": 999998}],
                    "poll_index": 0,
                    "stopped": False,
                }
            }
        )

        proc = self.run_cli("start", "--max", "3", poll="0.005")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read_claude_state()["started"], [])
        self.assertEqual(self.read_gh_state()["added_labels"], [])
        self.assertEqual(self.read_gh_state()["comments"], [])
        self.assertEqual(self.read_telegram_log(), [])
        history = self.read_history()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["session_id"], dead_id)
        self.assertEqual(history[0]["result"], "finished")

        closed_id = "dead0003"
        self.write_runner_state(
            make_previous_state(
                status="running",
                stop_reason=None,
                current={
                    "repo": RIV,
                    "ticket": "RIV-066",
                    "issue": 66,
                    "title": "RIV-066 TEST: Closed before crash",
                    "kind": "fix",
                    "session_id": closed_id,
                    "session_name": "runner RIV-066",
                    "session_state": "working",
                    "session_pid": 999997,
                    "started_at": "2026-12-25T10:00:00.000000Z",
                    "blocked_since": None,
                    "lost_polls": 0,
                    "read_failures": 0,
                },
            )
        )
        self.write_gh_state(
            issues={RIV: [riv_issue(66, labels=["runner:fix", "gate:passed"], state="closed")]},
            labels={RIV: ["status:review"]},
        )
        self.write_claude_state()

        proc2 = self.run_cli("start", "--max", "3", poll="0.005")
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(self.read_claude_state()["started"], [])
        self.assertEqual(self.read_gh_state()["comments"], [])
        self.assertEqual(self.read_telegram_log(), [])
        history2 = self.read_history()
        self.assertEqual(history2[-1]["session_id"], closed_id)
        self.assertEqual(history2[-1]["result"], "finished")

    def test_signal_during_bg_start_writes_intent_and_holds_until_id_saved(self) -> None:
        self.write_gh_state(issues={RIV: [riv_issue(93, labels=["runner:fix", "gate:passed"])]})
        self.write_claude_state(
            signal_on_bg=signal.SIGTERM,
            plans_by_name={"runner RIV-093": [{"state": "working", "alive": True}]},
        )

        proc = self.run_cli("start", "--max", "1", poll="0.005")
        self.assertEqual(proc.returncode, 128 + signal.SIGTERM)

        claude_state = self.read_claude_state()
        self.assertEqual(len(claude_state["started"]), 1)
        started = claude_state["started"][0]
        session_id = started["id"]

        intent = started["intent_at_start"]
        self.assertIsInstance(intent, dict)
        self.assertEqual(intent["ticket"], "RIV-093")
        self.assertEqual(intent["issue"], 93)
        self.assertEqual(intent["session_name"], "runner RIV-093")
        self.assertIsNone(intent["session_id"])

        self.assertEqual(claude_state["stopped"], [])
        self.assertIn(f"claude attach {session_id}", proc.stderr)
        state = self.read_runner_state()
        self.assertEqual(state["status"], "interrupted")
        self.assertEqual(state["stop_reason"], "signal")
        self.assertEqual(state["current"]["session_id"], session_id)

    def test_intent_without_id_recovers_matching_live_session_and_drops_when_none(self) -> None:
        recovered_id = "cafe0094"
        self.write_runner_state(
            make_previous_state(
                status="running",
                stop_reason=None,
                current={
                    "repo": RIV,
                    "ticket": "RIV-094",
                    "issue": 94,
                    "title": "RIV-094 TEST: Intent recovery",
                    "kind": "fix",
                    "session_id": None,
                    "session_name": "runner RIV-094",
                    "session_state": "starting",
                    "session_pid": None,
                    "started_at": "2026-12-25T10:00:00.000000Z",
                    "blocked_since": None,
                    "lost_polls": 0,
                    "read_failures": 0,
                },
            )
        )
        self.write_gh_state(issues={RIV: [riv_issue(94, labels=["runner:fix", "gate:passed"])]})
        self.write_claude_state(
            other_sessions=[
                {
                    "id": "wrong001",
                    "name": "runner RIV-094",
                    "kind": "background",
                    "cwd": str(self.erp_dir.resolve()),
                    "state": "working",
                    "pid": "LIVE",
                    "status": "running",
                },
                {
                    "id": "wrong002",
                    "name": "runner RIV-094",
                    "kind": "foreground",
                    "cwd": str(self.repo_dir.resolve()),
                    "state": "working",
                    "pid": "LIVE",
                    "status": "running",
                },
            ],
            sessions={
                recovered_id: {
                    "id": recovered_id,
                    "name": "runner RIV-094",
                    "kind": "background",
                    "cwd": str(self.repo_dir.resolve()),
                    "plan": [
                        {"state": "working", "alive": True},
                        {
                            "state": "done",
                            "alive": True,
                            "gh_action": {"repo": RIV, "issue": 94, "add_label": "status:review"},
                        },
                    ],
                    "poll_index": 0,
                    "stopped": False,
                }
            },
        )

        proc = self.run_cli("start", "--max", "2", poll="0.005")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        claude_state = self.read_claude_state()
        self.assertEqual(claude_state["started"], [])
        self.assertEqual(claude_state["stopped"], [recovered_id])
        history = self.read_history()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["session_id"], recovered_id)
        self.assertEqual(history[0]["result"], "finished")

        self.write_runner_state(
            make_previous_state(
                status="running",
                stop_reason=None,
                current={
                    "repo": RIV,
                    "ticket": "RIV-095",
                    "issue": 95,
                    "title": "RIV-095 TEST: Dropped intent",
                    "kind": "fix",
                    "session_id": None,
                    "session_name": "runner RIV-095",
                    "session_state": "starting",
                    "session_pid": None,
                    "started_at": "2026-12-25T10:00:00.000000Z",
                    "blocked_since": None,
                    "lost_polls": 0,
                    "read_failures": 0,
                },
            )
        )
        self.write_gh_state(issues={RIV: []})
        self.write_claude_state(
            other_sessions=[
                {
                    "id": "wrong003",
                    "name": "runner RIV-095",
                    "kind": "background",
                    "cwd": str(self.erp_dir.resolve()),
                    "state": "working",
                    "pid": "LIVE",
                    "status": "running",
                }
            ]
        )

        proc2 = self.run_cli("start", "--max", "2", poll="0.005")
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertIsNone(self.read_runner_state()["current"])
        self.assertEqual(self.read_gh_state()["added_labels"], [])
        self.assertEqual(self.read_gh_state()["comments"], [])
        self.assertEqual(self.read_telegram_log(), [])
        self.assertEqual(len(self.read_history()), 1)

    def test_pre_start_guard_skips_ticket_when_live_session_exists_in_repo(self) -> None:
        self.write_gh_state(
            issues={
                RIV: [
                    riv_issue(96, labels=["runner:fix", "gate:passed"]),
                    riv_issue(97, labels=["runner:fix", "gate:passed"]),
                ]
            }
        )
        self.write_claude_state(
            other_sessions=[
                {
                    "id": "live0096",
                    "name": "runner RIV-096",
                    "kind": "background",
                    "cwd": str(self.repo_dir.resolve()),
                    "state": "working",
                    "pid": "LIVE",
                    "status": "running",
                },
                {
                    "id": "other097",
                    "name": "runner RIV-097",
                    "kind": "background",
                    "cwd": str(self.erp_dir.resolve()),
                    "state": "working",
                    "pid": "LIVE",
                    "status": "running",
                },
            ],
            plans_by_name={
                "runner RIV-097": [
                    {
                        "state": "done",
                        "alive": True,
                        "gh_action": {"repo": RIV, "issue": 97, "add_label": "status:review"},
                    }
                ]
            },
        )

        proc = self.run_cli("start", "--max", "2", poll="0.005")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("RIV-096", proc.stdout)
        self.assertIn("runner RIV-096", proc.stdout)

        claude_state = self.read_claude_state()
        self.assertEqual([item["name"] for item in claude_state["started"]], ["runner RIV-097"])
        self.assertNotIn("live0096", claude_state["stopped"])
        self.assertEqual(self.read_gh_state()["added_labels"], [])
        self.assertEqual(self.read_telegram_log(), [])
        history = self.read_history()
        self.assertEqual([(item["ticket"], item["result"]) for item in history], [("RIV-097", "finished")])

    def test_restart_continues_active_seconds_and_old_state_starts_from_zero(self) -> None:
        self.write_config(max_minutes=1, blocked_minutes=10)
        fifteen_min_ago = (
            datetime.now(timezone.utc) - timedelta(minutes=15)
        ).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        resumed_id = "cafe1001"
        self.write_runner_state(
            make_previous_state(
                current={
                    "repo": RIV,
                    "ticket": "RIV-098",
                    "issue": 98,
                    "title": "RIV-098 TEST: Resume active seconds",
                    "kind": "fix",
                    "session_id": resumed_id,
                    "session_name": "runner RIV-098",
                    "session_state": "working",
                    "session_pid": os.getpid(),
                    "started_at": fifteen_min_ago,
                    "blocked_since": None,
                    "active_seconds": 59.99,
                    "blocked_seconds": 0.0,
                    "lost_polls": 0,
                    "read_failures": 0,
                }
            )
        )
        self.write_gh_state(issues={RIV: [riv_issue(98, labels=["runner:fix", "gate:passed"])]})
        self.write_claude_state(
            sessions={
                resumed_id: {
                    "id": resumed_id,
                    "name": "runner RIV-098",
                    "cwd": str(self.repo_dir.resolve()),
                    "plan": [{"state": "working", "alive": True}],
                    "poll_index": 0,
                    "stopped": False,
                }
            }
        )

        proc = self.run_cli("start", "--max", "1", poll="0.005")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        history = self.read_history()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["result"], "timeout")
        self.assertGreaterEqual(history[0]["minutes"], 14.0)

        five_hours_ago = (
            datetime.now(timezone.utc) - timedelta(hours=5)
        ).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        legacy_id = "cafe1002"
        self.write_runner_state(
            make_previous_state(
                current={
                    "repo": RIV,
                    "ticket": "RIV-099",
                    "issue": 99,
                    "title": "RIV-099 TEST: Old state without awake fields",
                    "kind": "feature",
                    "session_id": legacy_id,
                    "session_name": "runner RIV-099",
                    "session_state": "working",
                    "session_pid": os.getpid(),
                    "started_at": five_hours_ago,
                    "blocked_since": None,
                    "lost_polls": 0,
                    "read_failures": 0,
                }
            )
        )
        self.write_gh_state(issues={RIV: [riv_issue(99, labels=["runner:feature", "gate:passed"])]})
        self.write_claude_state(
            sessions={
                legacy_id: {
                    "id": legacy_id,
                    "name": "runner RIV-099",
                    "cwd": str(self.repo_dir.resolve()),
                    "plan": [
                        {"state": "working", "alive": True},
                        {
                            "state": "done",
                            "alive": True,
                            "gh_action": {"repo": RIV, "issue": 99, "add_label": "status:review"},
                        },
                    ],
                    "poll_index": 0,
                    "stopped": False,
                }
            }
        )

        proc2 = self.run_cli("start", "--max", "1", poll="0.005")
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        history2 = self.read_history()
        self.assertEqual(history2[-1]["ticket"], "RIV-099")
        self.assertEqual(history2[-1]["result"], "finished")
        self.assertGreaterEqual(history2[-1]["minutes"], 299.0)


if __name__ == "__main__":
    unittest.main()
