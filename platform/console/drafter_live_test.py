"""Real tmux, private socket directory, temporary home and fake Claude Code."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from console import drafter, talks, trust
from console.talk_store import Project

FAKE = """#!/bin/sh
base="$HOME/$DRAFTER_SESSION_ID"
pwd >> "$base.out"
printf '%s\\n' "$@" > "$base.args"
/usr/bin/env > "$base.env"
: > "$base.ready"
exec /bin/cat
"""


class LiveTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir="/private/tmp")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.folder = self.home / "project owner's folder"
        self.folder.mkdir()
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.fake = self.bin / "claude"
        self.fake.write_text(FAKE)
        self.fake.chmod(0o700)
        self.tmux = shutil.which("tmux")
        self.assertIsNotNone(self.tmux, "找不到 tmux")
        env = patch.dict(os.environ, HOME=str(self.home),
                         SERVER_ONLY="private", TMUX_TMPDIR=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        bins = patch.object(drafter, "BIN_DIRS", (str(self.bin), str(Path(self.tmux).parent)))
        bins.start()
        self.addCleanup(bins.stop)
        self.assertEqual(drafter.executable("claude"), str(self.fake))
        self.project = Project("local", "team/app", self.folder, "main")
        self.talk = talks._talk(self.project, 88)
        for args in (["init", "-q", "-b", "main"], ["remote", "add", "origin",
                                                       "https://github.com/team/app.git"]):
            subprocess.run(["git", *args], cwd=self.folder, check=True, capture_output=True)
        agent = ".claude/agents/drafter.md"
        (self.folder / agent).parent.mkdir(parents=True)
        shutil.copyfile(drafter.HERE.parents[1] / agent, self.folder / agent)

        def reader(name):
            return self.project

        trust.approve("local", trust.fingerprint(self.folder), "owner", read_project=reader)
        self.driver = drafter.Driver(self.private_run, wait=self.wait_for_pane, read_project=reader)
        self.addCleanup(self.driver.run, "kill-server")

    def wait_for_pane(self, _seconds):
        ready = self.home / (self.talk.session_id + ".ready")
        deadline = time.monotonic() + 15
        interval = threading.Event()
        while not ready.exists():
            if self.driver.status(self.talk) == "stopped":
                return
            if time.monotonic() >= deadline:
                self.fail("等待測試程序啟動或結束逾時")
            interval.wait(0.05)

    def private_run(self, cmd, **kwargs):
        self.assertEqual(cmd[:3], [self.tmux, "-L", "sk-drafter"])
        self.assertTrue(self.home.is_dir())
        kwargs["env"]["TMUX_TMPDIR"] = str(self.home)
        if "new-session" in cmd and "--agent" in cmd:
            (self.home / (self.talk.session_id + ".ready")).unlink(missing_ok=True)
            self.assertEqual(cmd[cmd.index("--agent") - 1], str(self.fake))
        result = subprocess.run(cmd, **kwargs)
        if "error creating " in result.stderr and "Operation not permitted" in result.stderr:
            self.fail("tmux 無法建立私有 socket (Operation not permitted)")
        return result

    def test_parallel_pane_stop_idle(self):
        server = self.driver.run("new-session", "-d", "-s", "existing", "--", "/bin/cat", "-u",
                                 env=dict(drafter.environment(), TMUX_ONLY="private"))
        self.assertEqual(server.returncode, 0)
        self.assertEqual(self.driver.run("show-environment", "-g", "TMUX_ONLY").returncode, 0)
        barrier = threading.Barrier(2)

        def start():
            barrier.wait(timeout=15)
            return self.driver.start(self.talk)

        with ThreadPoolExecutor(2) as pool:
            a, b = [pool.submit(start) for _ in range(2)]
            self.assertEqual(a.result(), b.result())
        name = self.talk.tmux_name
        self.assertEqual(self.driver.status(self.talk), "running")
        self.assertTrue((self.home / (self.talk.session_id + ".ready")).exists())
        record = self.home / (self.talk.session_id + ".out")
        lines = record.read_text().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0], str(self.folder))
        args = record.with_suffix(".args").read_text().splitlines()
        self.assertEqual(args[-2:], [self.talk.session_id,
                                           "請先讀 issue #88，用三句話說明你的理解，再問我問題。"])
        env = dict(line.split("=", 1) for line in record.with_suffix(".env").read_text().splitlines())
        self.assertNotIn("TMUX_ONLY", env)
        self.assertEqual(self.driver.run("kill-session", "-t", "=existing").returncode, 0)
        self.assertEqual(env["DRAFTER_FOLDER"], str(self.folder))
        self.assertEqual(env["DRAFTER_SESSION_ID"], self.talk.session_id)
        self.assertEqual(env["DRAFTER_REPO"], self.project.repo)
        self.assertEqual(env["HOME"], str(self.home))
        for key in ("GH_PAGER", "GIT_PAGER", "PAGER"):
            self.assertEqual(env[key], "cat")
        self.assertNotIn("SERVER_ONLY", env)
        self.assertLessEqual(set(env), set(drafter.environment()) | {
            "DRAFTER_FOLDER", "DRAFTER_SESSION_ID", "DRAFTER_REPO", "TMUX_TMPDIR",
            "TMUX", "TMUX_PANE", "TERM_PROGRAM", "TERM_PROGRAM_VERSION", "PWD",
            "SHLVL", "_", "LC_CTYPE", "__CF_USER_TEXT_ENCODING", "COLORFGBG", "COLORTERM"})
        self.assertEqual(self.driver.run("new-session", "-d", "-s", name + "long",
                                         "--", "/bin/cat", "-u").returncode, 0)
        self.assertTrue(self.driver.stop(self.talk))
        self.assertEqual(self.driver.status(self.talk), "stopped")
        self.assertFalse(self.driver.stop(self.talk))
        self.driver.start(self.talk)
        now = time.time()
        path = drafter.guard.state_dir() / (self.talk.session_id + ".json")
        drafter.guard.atomic_json(path, dict(state="idle", event="Stop", time=now))
        self.assertEqual(self.driver.end_idle(now + 1799), [])
        self.assertEqual(self.driver.end_idle(now + 1800), [name])
        self.assertEqual(self.driver.status(self.talk), "stopped")
        self.assertEqual(self.driver.run("list-sessions", "-F", "#{session_name}").stdout.strip(),
                         name + "long")

    def test_early_exit(self):
        self.fake.write_text("#!/bin/sh\nexit 1\n")
        with self.assertRaisesRegex(drafter.DrafterError, "claude"):
            self.driver.start(self.talk)
        self.assertEqual(self.driver.status(self.talk), "stopped")
