"""Tests for worktree_cleanup.py (the hook's worktree rule) and worktree_rm.py (sk worktree rm)."""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import worktree_cleanup as wc  # noqa: E402
import worktree_rm  # noqa: E402

GUARD = Path.home() / ".claude/skills/gstack/hosts/claude/hooks/destructive-guard-hook"
# A stand-in for the gstack check: it asks about the forms it asked about on 11-28.
ASKS = re.compile(r"worktree remove --force|reset (-q )?--hard|checkout (-q )?-- |rm -r|rm -rf|stash drop")


def fake_asks(_guard: str, command: str, _cwd: str) -> bool:
    return bool(ASKS.search(command))


class CleanupRootsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = os.path.join(os.path.realpath(self.tmp.name), "repo")
        self.lane = os.path.join(self.repo, ".worktrees", "lane-a")
        self.other = os.path.join(self.repo, ".claude", "worktrees", "lane-b")
        for d in (self.lane, self.other, os.path.join(self.repo, "src")):
            os.makedirs(d)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def roots(self, command: str, cwd: str | None = None, busy=()) -> list[str]:
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd or self.repo}
        return wc.cleanup_roots(payload, "guard", asks=fake_asks, busy=lambda: list(busy))

    def unknown(self, command: str, cwd: str | None = None, busy=()) -> str:
        with self.assertRaises(wc.Unknown) as ctx:
            self.roots(command, cwd, busy)
        return str(ctx.exception)

    def test_literal_and_variable_paths(self) -> None:
        cmd = (f"R={self.repo}; wt=$R/.worktrees/lane-a; rm -f $wt/backend/.venv; "
               f"git -C $R worktree remove --force $wt >/dev/null 2>&1 && git -C $R branch -D x; "
               f"git -C $R worktree list | awk '{{print $1, $3}}'")
        self.assertEqual(self.roots(cmd), [self.lane])

    def test_for_loop_over_literal_names(self) -> None:
        cmd = ("for wt in lane-b lane-c; do git worktree remove .claude/worktrees/$wt 2>/dev/null "
               "|| git worktree remove --force .claude/worktrees/$wt; done")
        self.assertEqual(self.roots(cmd), [self.other, os.path.join(self.repo, ".claude/worktrees/lane-c")])

    def test_discard_in_a_worktree(self) -> None:
        self.assertEqual(self.roots("git checkout -- . && git reset --hard HEAD", cwd=self.lane), [self.lane])
        self.assertEqual(self.roots(f"cd {self.lane} && git checkout -q -- docs/"), [self.lane])

    def test_discard_in_the_main_checkout_asks(self) -> None:
        self.assertIn("not inside a worktree", self.unknown("git reset --hard HEAD"))

    def test_path_from_a_substitution_asks(self) -> None:
        cmd = "wt=$(grep -h START lane.log | awk '{print $4}'); git worktree remove --force $wt"
        self.assertIn("not known", self.unknown(cmd))

    def test_paths_outside_or_all_worktrees_ask(self) -> None:
        self.unknown(f"rm -rf {self.lane}/node_modules {self.repo}/src")
        self.unknown(f"rm -rf {self.repo}/.worktrees/*")
        self.unknown(f"rm -rf {self.lane}/../../src")

    def test_heredoc_body_is_data_unless_an_interpreter_reads_it(self) -> None:
        cmd = f"git worktree remove --force {self.lane}; cat >> STATE.md <<'EOF'\nrm -rf /\nEOF"
        self.assertEqual(self.roots(cmd), [self.lane])
        self.assertIn("heredoc goes to", self.unknown(f"git worktree remove --force {self.lane}; "
                                                      "python3 - <<'EOF'\nimport shutil\nEOF"))

    def test_backticks_ask_only_outside_single_quotes(self) -> None:
        base = f"git worktree remove --force {self.lane}; "
        self.unknown(base + 'git commit -m "drop `x`"')
        self.assertEqual(self.roots(base + "git commit -m 'drop `x`'"), [self.lane])

    def test_a_process_in_the_worktree_asks(self) -> None:
        msg = self.unknown(f"git worktree remove --force {self.lane}", busy=[self.lane + "/web"])
        self.assertIn("another process", msg)

    def test_other_destructive_parts_ask(self) -> None:
        self.unknown(f"git worktree remove --force {self.lane}; git stash drop", cwd=self.repo)
        self.assertIn("whole command", self.unknown("echo done"))


class TempRootTest(unittest.TestCase):
    """Owner 2026-12-07: a delete of temp outputs does not ask (12-05: a scan folder waited 38.5 h)."""
    HOME = os.path.expanduser("~")
    SESSION = "39b64e51-f016-4a32-a679-8d24ed05eecd"
    SCRATCH = f"/private/tmp/claude-501/-Users-x-Code-repo/{SESSION}"

    def roots(self, command: str) -> list[str]:
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": "/private/tmp",
                   "session_id": self.SESSION}
        return wc.cleanup_roots(payload, "guard", asks=fake_asks, busy=lambda: [])

    def test_folders_that_count(self) -> None:
        state = os.path.join(self.HOME, ".local/state")
        self.assertEqual(wc.temp_root(f"{state}/chimeserp-qa/qa24/scan-2001r2"), f"{state}/chimeserp-qa/qa24")
        self.assertEqual(wc.temp_root(f"{self.SCRATCH}/scratchpad/shots", self.SESSION), f"{self.SCRATCH}/scratchpad")
        self.assertEqual(wc.temp_root("/private/tmp/build-123/out"), "/private/tmp/build-123")
        self.assertEqual(wc.temp_root("/tmp/build-123"), "/tmp/build-123")

    def test_folders_that_do_not_count(self) -> None:
        state = os.path.join(self.HOME, ".local/state")
        for path in (state, f"{state}/chimeserp-qa", f"{state}/sk/code-runs/x", "/private/tmp", "/tmp",
                     "/private/tmp/claude-501", f"{self.SCRATCH}/scratchpad", f"{self.HOME}/Code/repo/out"):
            self.assertIsNone(wc.temp_root(path, ""), path)
        other = "/private/tmp/claude-501/-Users-x-Code-repo/another-session/scratchpad/x"
        self.assertIsNone(wc.temp_root(other, self.SESSION))

    def test_command_with_variables_and_a_glob(self) -> None:
        self.assertEqual(self.roots("Q=~/.local/state/app/qa24; rm -rf $Q/scan-* $Q/walk-1205"),
                         [os.path.join(self.HOME, ".local/state/app/qa24")])
        with self.assertRaises(wc.Unknown):
            self.roots("rm -rf ~/.local/state/app/*")
        with self.assertRaises(wc.Unknown):
            self.roots("rm -rf ~/.local/state/app/qa24/../../sk")

    def test_git_in_a_temp_folder_still_asks(self) -> None:
        with self.assertRaises(wc.Unknown):
            self.roots(f"cd {self.SCRATCH}/scratchpad/clone && git reset --hard")


class HookTest(unittest.TestCase):
    """The hook with gstack's real check: someone at the Mac, a worktree cleanup."""

    @unittest.skipUnless(GUARD.exists(), "gstack destructive guard not installed")
    def test_worktree_cleanup_does_not_ask(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(os.path.realpath(tmp), "repo")
            os.makedirs(os.path.join(repo, ".worktrees", "lane"))
            log = os.path.join(tmp, "away.log")
            env = {k: v for k, v in os.environ.items() if not k.startswith(("GSTACK_", "SK_AWAY"))}
            env.update(CLAUDE_CODE_ENTRYPOINT="cli", SK_AWAY_GUARD_LOG=log, SK_AWAY_GUARD_TEST_IDLE_SECONDS="30")
            for cmd, asks in ((f"git -C {repo} worktree remove --force {repo}/.worktrees/lane", False),
                              (f"git -C {repo} worktree remove --force {repo}/src", True)):
                payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": repo})
                out = subprocess.run([str(HERE / "away-guard-hook.sh")], input=payload, capture_output=True,
                                     text=True, env=env, timeout=60).stdout
                data = json.loads(out)
                decision = (data.get("hookSpecificOutput") or {}).get("permissionDecision", "")
                self.assertEqual(decision, "ask" if asks else "", out)
            lines = Path(log).read_text().splitlines()
            self.assertEqual(len(lines), 1)
            self.assertIn("\tcleanup\t", lines[0])


class WorktreeRmTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = os.path.join(os.path.realpath(self.tmp.name), "repo")
        os.makedirs(self.repo)
        self.git("init", "-q", "-b", "main")
        Path(self.repo, "a.txt").write_text("a\n")
        self.git("add", "a.txt")
        self.git("commit", "-q", "-m", "a")
        self.lane = os.path.join(self.repo, ".worktrees", "lane")
        self.git("worktree", "add", "-q", "-b", "lane", self.lane)
        os.makedirs(os.path.join(self.lane, "backend"))
        os.symlink(self.repo, os.path.join(self.lane, "backend", ".venv"))
        Path(self.lane, "build.log").write_text("untracked output\n")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def git(self, *args: str, cwd: str | None = None) -> str:
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
        return subprocess.run(["git", "-C", cwd or self.repo, *args], capture_output=True, text=True,
                              env=env, check=True).stdout

    def test_removes_a_merged_worktree_and_its_branch(self) -> None:
        done, msg = worktree_rm.remove(self.lane, True, False, busy=[])
        self.assertTrue(done, msg)
        self.assertFalse(os.path.exists(self.lane))
        self.assertTrue(os.path.exists(self.repo), "the .venv link target stays")
        self.assertNotIn("lane", self.git("branch"))

    def test_keeps_an_unmerged_branch(self) -> None:
        Path(self.lane, "b.txt").write_text("b\n")
        self.git("add", "b.txt", cwd=self.lane)
        self.git("commit", "-q", "-m", "b", cwd=self.lane)
        done, msg = worktree_rm.remove(self.lane, True, False, busy=[])
        self.assertTrue(done)
        self.assertIn("kept", msg)
        self.assertIn("lane", self.git("branch"))

    def test_keeps_tracked_changes_unless_discard(self) -> None:
        Path(self.lane, "a.txt").write_text("changed\n")
        done, msg = worktree_rm.remove(self.lane, False, False, busy=[])
        self.assertFalse(done)
        self.assertIn("uncommitted", msg)
        done, _ = worktree_rm.remove(self.lane, False, True, busy=[])
        self.assertTrue(done)

    def test_refuses_the_main_checkout_and_a_busy_worktree(self) -> None:
        self.assertFalse(worktree_rm.remove(self.repo, False, False, busy=[])[0])
        self.assertFalse(worktree_rm.remove(self.lane, False, False, busy=[self.lane])[0])
        self.assertTrue(os.path.exists(self.lane))

    @unittest.skipUnless(GUARD.exists(), "gstack destructive guard not installed")
    def test_gstack_does_not_ask_about_the_command(self) -> None:
        cmd = "~/.claude/skills/session-away-guard/scripts/worktree_rm.py --branch --discard $wt"
        self.assertFalse(wc.gstack_asks(str(GUARD), cmd, self.repo))


if __name__ == "__main__":
    unittest.main()
