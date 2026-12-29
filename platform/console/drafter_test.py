from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from console import drafter, talks, trust
from console.talk_store import Project

OK = subprocess.CompletedProcess([], 0, "", "")
ABSENT = subprocess.CompletedProcess([], 1, "", "can't find session")
TIMEOUT = subprocess.TimeoutExpired([], 3)


def output(text):
    return subprocess.CompletedProcess([], 0, text, "")


class DriverTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.folder = self.home / "a 'project"
        self.project = Project("local", "team/app", self.folder)
        self.talk = talks._talk(self.project, 88)
        self.runner = Mock()
        self.wait = Mock()
        self.pause = Mock()
        self.driver = drafter.Driver(self.runner, self.wait, lambda _: self.project, pause=self.pause)
        self.env = self.use(patch.dict(os.environ, HOME=temp.name, EXTRA_VALUE="unwanted"))
        self.which = self.use(patch.object(drafter.shutil, "which", side_effect=lambda x, path: "/bin/" + x))
        self.may = self.use(patch.object(trust, "may_start", return_value=(True, "")))
        self.start_folder = self.use(patch.object(trust, "start_folder", return_value=self.folder))
        self.state = drafter.guard.state_dir() / (self.talk.session_id + ".json")

    def use(self, context):
        self.addCleanup(context.stop)
        return context.start()

    def test_fixed_search(self):
        with patch.object(drafter, "BIN_DIRS", ("~/.local/bin", "/usr/bin")):
            for name in ("claude", "tmux"):
                drafter.executable(name)
                self.which.assert_called_with(name, path=f"{self.home}/.local/bin:/usr/bin")

    def test_agent_review(self):
        name = ".claude/agents/drafter.md"
        path = self.folder / name
        path.parent.mkdir(parents=True)
        path.write_bytes((drafter.HERE.parents[1] / name).read_bytes())
        review = trust.inspect(self.folder)
        self.assertEqual(review["unresolved"], [])
        self.assertIn(name, review["files"])

    def test_refusals(self):
        self.may.return_value = False, "未核准"
        with self.assertRaisesRegex(trust.Refused, "未核准"):
            self.driver.start(self.talk)
        self.start_folder.assert_not_called()
        self.may.return_value = True, ""
        self.start_folder.side_effect = trust.Refused("分支錯誤")
        with self.assertRaisesRegex(trust.Refused, "分支錯誤"):
            self.driver.start(self.talk)
        self.start_folder.side_effect = None
        with self.assertRaises(drafter.DrafterError):
            self.driver.start(replace(self.talk, key="88;"))
        self.runner.assert_not_called()

    def launch(self, talk):
        self.runner.reset_mock()
        self.runner.side_effect = [ABSENT, OK, OK]
        self.assertEqual(self.driver.start(talk), self.driver.attach_command(talk))
        call = self.runner.call_args_list[1]
        self.assertEqual(call.kwargs["timeout"], 3)
        self.assertNotIn("EXTRA_VALUE", call.kwargs["env"])
        return call.args[0]

    def test_launch_and_resume(self):
        self.state.parent.mkdir(parents=True)
        self.state.touch()
        cmd = self.launch(self.talk)
        self.assertFalse(self.state.exists())
        self.wait.assert_called_once_with(2)
        self.assertEqual(cmd[1:6], ["-L", "sk-drafter", "-f", str(drafter.HERE / "tmux.conf"),
                                    "new-session"])
        self.assertEqual(cmd[cmd.index("-c") + 1], str(self.folder))
        self.assertIn("DRAFTER_REPO=team/app", cmd)
        pane = cmd[cmd.index("--") + 1:]
        self.assertEqual(pane[:2], ["/usr/bin/env", "-i"])
        args = pane[pane.index("--agent") - 1:]
        self.assertEqual(args[:6], ["/bin/claude", "--agent", "drafter", "--permission-mode",
                                    "manual", "--settings"])
        hooks = json.loads(Path(args[6]).read_text())["hooks"]
        self.assertEqual(set(hooks), set(drafter.guard.EVENTS))
        for group in hooks.values():
            self.assertIn("drafter_guard.py", group[0]["hooks"][0]["command"])
        self.assertEqual(args[7:], ["--name", self.talk.tmux_name, "--session-id",
                                    self.talk.session_id, "請先讀 issue #88，用三句話說明你的理解，再問我問題。"])
        path = self.home / ".claude/projects/test" / (self.talk.session_id + ".jsonl")
        path.parent.mkdir(parents=True)
        path.touch()
        resumed = self.launch(self.talk)
        self.assertEqual(resumed[resumed.index("--name") + 2:], ["--resume", self.talk.session_id])
        self.runner.side_effect = [OK]
        self.assertTrue(self.driver.stop(self.talk))
        self.assertTrue(path.exists())
        need = talks._talk(self.project, str(uuid.uuid4()))
        self.assertEqual(self.launch(need)[-2:], ["--session-id", need.session_id])

    def test_running_attach_stop(self):
        self.runner.side_effect = [OK, OK]
        cmd, env = self.driver.start(self.talk)
        self.assertEqual(cmd[5:], ["attach-session", "-E", "-t", "=" + self.talk.tmux_name])
        self.assertNotIn("EXTRA_VALUE", env)
        self.assertEqual(self.runner.call_count, 1)
        self.wait.assert_not_called()
        self.driver.stop(self.talk)
        self.assertEqual(self.runner.call_args.args[0][5:],
                         ["kill-session", "-t", "=" + self.talk.tmux_name])

    def test_disappearing_server(self):
        for message in ("server exited", "server exited unexpectedly", "lost server",
                        "error connecting to /tmp/socket (Connection refused)"):
            with self.subTest(message=message):
                failure = subprocess.CompletedProcess([], 1, "", message)
                self.pause.reset_mock()
                self.runner.side_effect = [failure, ABSENT]
                self.assertEqual(self.driver.status(self.talk), "stopped")
                self.pause.assert_called_once_with(0.05)
                self.runner.side_effect = [failure, OK]
                self.assertEqual(self.driver.status(self.talk), "running")
                self.runner.side_effect = [failure, failure]
                self.assertEqual(self.driver.status(self.talk), "stopped")
                self.runner.side_effect = [failure, subprocess.CompletedProcess([], 1, "", "unexpected")]
                with self.assertRaises(drafter.DrafterError):
                    self.driver.status(self.talk)
                self.wait.assert_not_called()

    def test_status_and_failure(self):
        self.runner.side_effect = [OK, ABSENT, subprocess.CompletedProcess(
            [], 1, "", "no server running on socket"), TIMEOUT]
        for state in ("running", "stopped", "stopped", "unknown"):
            self.assertEqual(self.driver.status(self.talk), state)
            self.assertEqual(self.runner.call_args.kwargs["timeout"], 3)
        for results in ([TIMEOUT], [ABSENT, ABSENT], [ABSENT, OK, ABSENT], [ABSENT, OK, TIMEOUT]):
            self.runner.side_effect = results
            with self.assertRaisesRegex(drafter.DrafterError, "[一-龥]"):
                self.driver.start(self.talk)

    def test_missing(self):
        for name in ("tmux", "claude"):
            self.which.side_effect = lambda x, path: None if x == name else "/bin/" + x
            self.runner.side_effect = [ABSENT]
            with self.assertRaisesRegex(drafter.DrafterError, name):
                self.driver.start(self.talk)

    def test_idle_safety(self):
        name = self.talk.tmux_name
        listing = output(f"other\n{name}x\n{name}\n")
        self.state.parent.mkdir(parents=True)
        for raw in [None, "{", "[]", "{}", '{"state":"idle","time":1}']:
            if raw is not None:
                self.state.write_text(raw)
            self.runner.side_effect = [listing]
            self.assertEqual(self.driver.end_idle(2000), [])
        for state, stamp in [("asking", 1), ("working", 1), ("ended", 1), ("idle", 3000),
                             ("idle", 201), ("idle", True), ("idle", -1), ("idle", float("nan"))]:
            self.state.write_text(json.dumps(dict(event="Stop", state=state, time=stamp)))
            self.runner.side_effect = [listing]
            self.assertEqual(self.driver.end_idle(2000), [])
        self.state.write_text(json.dumps(dict(event="Stop", state="idle", time=200)))
        for clients in [TIMEOUT, ABSENT, output("100\n201\n"), output("bad\n")]:
            self.runner.side_effect = [listing, clients]
            self.assertEqual(self.driver.end_idle(2000), [])
        self.runner.side_effect = [listing, output("100\n200\n"), OK]
        self.assertEqual(self.driver.end_idle(2000), [name])
        self.assertEqual(self.runner.call_args.args[0][-1], "=" + name)
