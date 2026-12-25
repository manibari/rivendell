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


def judge(data, session="main", works=False, agent=None, quiet=None):
    return sc.judge(data, "ERP", session, 30, NOW, works=lambda _pid: works, agent_time=lambda _sid: agent,
                    quiet=lambda _pid: quiet)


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

    def test_finished_run_counts_from_its_last_event(self):
        run = {"state": "done", "session_id": "184d2607", "last_event_at": at(5)}
        self.assertEqual(judge(board(runs=[run]))["state"], "active")

    def test_remote_or_queued_command_is_unknown(self):
        result = judge(board(), quiet="ssh")
        self.assertEqual((result["state"], result["waits_on"]), ("unknown", "ssh"))

    def test_full_session_id_matches(self):
        self.assertEqual(judge(board(), session="184d2607-aaaa-bbbb")["state"], "stalled")
        self.assertFalse(sc.same_id("", "184d2607"))

    def test_empty_id_does_not_read_all_subagents(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "p/other/subagents/a.jsonl"
            log.parent.mkdir(parents=True)
            log.write_text("{}")
            self.assertIsNone(sc.subagent_time("", Path(folder)))
            self.assertIsNotNone(sc.subagent_time("other", Path(folder)))

    def test_run_of_another_session_does_not_count(self):
        run = {"state": "running", "session_id": "6a463dda", "last_event_at": at(1)}
        self.assertEqual(judge(board(runs=[run]))["state"], "stalled")

    def test_no_match_or_no_time_is_unknown(self):
        self.assertEqual(judge(board(), session="gone")["state"], "unknown")
        self.assertEqual(judge(board(last_action_at=None))["state"], "unknown")
        old = {"state": "done", "session_id": "184d2607", "last_event_at": at(90)}
        no_time = board(last_action_at=None, runs=[old])
        self.assertEqual(judge(no_time)["state"], "unknown")
        self.assertEqual(judge(board(last_action_at=None), agent=NOW - 5400)["state"], "unknown")
        self.assertEqual(judge(no_time, works=True)["state"], "active")
        data = board()
        data["projects"][0]["sessions"][1]["name"] = "main"
        self.assertEqual(judge(data)["state"], "unknown")

    def test_quiet_command_names_the_real_process(self):
        lines = {"/usr/bin/ssh host": "ssh", "/usr/bin/python3 -S /opt/sdk/lib/gcloud.py compute ssh vm": "gcloud.py",
                 "python3 scripts/suite_lock.py run": "suite_lock.py", "node build.js": None}
        for command, name in lines.items():
            out = mock.Mock(stdout=f"  7 {command}\n  8 ssh other\n")
            with mock.patch.object(sc, "child_cpu", return_value={7: 0.0}), \
                    mock.patch.object(sc.subprocess, "run", return_value=out):
                self.assertEqual(sc.quiet_command(7), name)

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
            self.assertEqual(sorted(p.name for p in Path(folder).iterdir()), ["ERP.json", "ERP.lock"])

    def test_claim_is_refused_while_the_owner_deploys(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"SK_STALL_DIR": folder}):
            sc.claim("ERP", "a", "none", "start", NOW)
            script = str(Path(sc.__file__))
            take = [sys.executable, script, "claim", "--project", "ERP", "--session", "b", "--expect", "a", "--reason", "x"]
            check = f"import subprocess,sys; sys.exit(subprocess.run({take!r}, capture_output=True).returncode + 40)"
            self.assertEqual(sc.run_as_owner("ERP", "a", [sys.executable, "-c", check]), 41)
            self.assertEqual(sc.read_owner("ERP")["session"], "a")
            self.assertEqual(sc.claim("ERP", "b", "a", "stalled", NOW)["session"], "b")
            with self.assertRaises(SystemExit):
                sc.run_as_owner("ERP", "a", ["true"])

    def test_damaged_record_is_named(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"SK_STALL_DIR": folder}):
            (Path(folder) / "ERP.json").write_text("")
            with self.assertRaisesRegex(SystemExit, "damaged"):
                sc.read_owner("ERP")

    def test_bad_project_name(self):
        with self.assertRaises(SystemExit):
            sc.owner_path("../x")


if __name__ == "__main__":
    unittest.main()
