import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stall_check as sc  # noqa: E402

NOW = 1_800_000_000.0


def at(minutes_ago):
    return datetime.fromtimestamp(NOW - minutes_ago * 60, timezone.utc).isoformat().replace("+00:00", "Z")


def board(action=45, runs=(), **extra):
    session = {"name": "main", "session_id": "184d2607", "status": "busy", "pid": 1,
               "last_action_at": at(action), "running_tool": None, **extra}
    other = {"name": "main bug", "session_id": "6a463dda", "last_action_at": at(0)}
    return {"projects": [{"name": "ERP", "sessions": [session, other], "runs": list(runs)}]}


def judge(data, session="main", works=False, agent=None):
    return sc.judge(data, "ERP", session, 30, NOW, works=lambda _pid: works, agent_time=lambda _sid: agent)


class JudgeTest(unittest.TestCase):
    def test_recent_action_is_active(self):
        self.assertEqual(judge(board(5))["state"], "active")

    def test_hung_tool_is_stalled(self):
        result = judge(board(running_tool={"name": "Bash"}))
        self.assertEqual((result["state"], result["idle_minutes"], result["pending_tool"]), ("stalled", 45, "Bash"))

    def test_permission_prompt_is_named(self):
        self.assertIn("permission", judge(board(status="waiting"))["reason"])

    def test_working_command_subagent_and_run_are_active(self):
        self.assertEqual(judge(board(), works=True)["state"], "active")
        self.assertEqual(judge(board(), agent=NOW - 60)["state"], "active")
        run = {"state": "running", "session_id": "184d2607", "last_event_at": at(1)}
        self.assertEqual(judge(board(runs=[run]))["state"], "active")

    def test_run_of_another_session_does_not_count(self):
        run = {"state": "running", "session_id": "6a463dda", "last_event_at": at(1)}
        self.assertEqual(judge(board(runs=[run]))["state"], "stalled")

    def test_no_match_or_no_time_is_unknown(self):
        self.assertEqual(judge(board(), session="gone")["state"], "unknown")
        self.assertEqual(judge(board(last_action_at=None))["state"], "unknown")
        data = board()
        data["projects"][0]["sessions"][1]["name"] = "main"
        self.assertEqual(judge(data)["state"], "unknown")

    def test_cpu_time_formats(self):
        self.assertEqual(sc.cpu_seconds("1:02.50"), 62.5)
        self.assertEqual(sc.cpu_seconds("1-00:00:01"), 86401)


class WatchTest(unittest.TestCase):
    def run_watch(self, states):
        rows = iter(states)

        def read():
            state = next(rows)
            if state == "error":
                raise ValueError
            return {"project": "ERP", "session": "main", "state": state, "reason": ""}

        with mock.patch("builtins.print"):
            return sc.watch(read, 0, sleep=lambda _s: None)

    def test_ends_when_stalled(self):
        self.assertEqual(self.run_watch(["active", "unknown", "active", "error", "stalled"]), sc.EXIT_STALLED)

    def test_ends_at_second_unknown(self):
        self.assertEqual(self.run_watch(["active", "unknown", "error"]), sc.EXIT_UNKNOWN)


class ClaimTest(unittest.TestCase):
    def test_claim_replaces_only_the_expected_owner(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"SK_STALL_DIR": folder}):
            self.assertIsNone(sc.read_owner("ERP"))
            sc.claim("ERP", "b", "a", "stalled", NOW)
            self.assertEqual(sc.read_owner("ERP")["session"], "b")
            with self.assertRaises(SystemExit):
                sc.claim("ERP", "c", "a", "late", NOW)
            sc.claim("ERP", "a", "b", "back", NOW)
            self.assertEqual(json.loads((Path(folder) / "ERP.json").read_text())["session"], "a")
            self.assertEqual([p.name for p in Path(folder).iterdir()], ["ERP.json"])

    def test_bad_project_name(self):
        with self.assertRaises(SystemExit):
            sc.owner_path("../x")


if __name__ == "__main__":
    unittest.main()
