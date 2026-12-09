"""Tests for unattended_policy.py: the commands that get a deny when nobody watches the session."""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import unattended_policy as up  # noqa: E402

# gstack's reason text for each family (check-careful.sh, 2026-12-07).
REASONS = [
    (r"git push\b.*(--force|-f\b)", "[careful] Destructive: git force-push rewrites remote history."),
    (r"git push\b.*--delete", "[careful] Destructive: git push --delete removes a branch or tag on the remote."),
    (r"git reset --hard", "[careful] Destructive: git reset --hard discards all uncommitted changes."),
    (r"git (checkout|restore)\b.*--? ", "[careful] Destructive: discards uncommitted changes in the working tree."),
    (r"git clean -f", "[careful] Destructive: git clean -f permanently deletes untracked files."),
    (r"git worktree remove --force", "[careful] Destructive: git worktree remove --force deletes a worktree "
                                     "and its uncommitted changes."),
    (r"rm -r", "[careful] Destructive: recursive delete (rm -r). This permanently removes files."),
    (r"DROP", "[careful] Destructive: SQL DROP detected. This permanently deletes database objects."),
    (r"terraform destroy", "[careful] Destructive: deletes cloud or cluster resources (terraform/pulumi destroy)."),
]


def fake_reason(_guard: str, command: str, _cwd: str) -> str:
    return next((reason for rx, reason in REASONS if re.search(rx, command)), "")


def git(*args: str, cwd: str) -> None:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, env=env, check=True)


class PolicyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = os.path.realpath(self.tmp.name)
        self.repo = os.path.join(root, "repo")
        os.makedirs(self.repo)
        git("init", "-q", "-b", "main", cwd=self.repo)
        Path(self.repo, "a.txt").write_text("a\n")
        git("add", "a.txt", cwd=self.repo)
        git("commit", "-q", "-m", "a", cwd=self.repo)
        self.lane = os.path.join(self.repo, ".worktrees", "lane")
        git("worktree", "add", "-q", "-b", "lane", self.lane, cwd=self.repo)
        self.side = os.path.join(root, "side-lane")  # a linked worktree outside the two folders
        git("worktree", "add", "-q", "-b", "side", self.side, cwd=self.repo)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def decide(self, command: str, cwd: str | None = None) -> tuple[str, str] | None:
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd or self.repo}
        return up.decide(payload, "guard", fake_reason("", command, ""), reason_of=fake_reason)

    def test_kind_of_each_reason(self) -> None:
        kinds = [up.kind(reason) for _, reason in REASONS]
        self.assertEqual(kinds, ["force-push", "push-delete", "discard", "discard", "discard", "", "", "",
                                 "cloud"])

    def test_force_push_and_cloud_delete_get_a_deny(self) -> None:
        self.assertEqual(self.decide("git push --force origin lane")[0], "force-push")
        self.assertEqual(self.decide("cd infra && terraform destroy -auto-approve")[0], "cloud")

    def test_force_push_behind_an_rm_is_found(self) -> None:
        # gstack names one family for the whole command; here it is the rm.
        command = "rm -rf build-old; git push -f origin lane"
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": self.repo}
        found = up.decide(payload, "guard", fake_reason("", "rm -rf build-old", ""), reason_of=fake_reason)
        self.assertEqual(found, ("force-push", "git push -f origin lane"))

    def test_heredoc_to_a_shell_is_read_as_commands(self) -> None:
        command = "bash <<'EOF'\nrm -rf build-old\ngit push -f origin lane\nEOF"
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": self.repo}
        found = up.decide(payload, "guard", fake_reason("", "rm -rf build-old", ""), reason_of=fake_reason)
        self.assertEqual(found, ("force-push", "git push -f origin lane"))
        # A body that goes to python is data for the shell.
        command = "python3 - <<'PY'\nprint('git push -f origin lane')\nPY"
        payload["tool_input"]["command"] = command
        self.assertIsNone(up.decide(payload, "guard", fake_reason("", "rm -rf x", ""), reason_of=fake_reason))

    def test_discard_in_the_main_checkout_gets_a_deny(self) -> None:
        self.assertEqual(self.decide("git checkout -- a.txt"), ("discard", self.repo))
        self.assertEqual(self.decide(f"cd {self.lane} && git reset --hard && cd {self.repo} && git clean -fd")[0],
                         "discard")

    def test_discard_in_a_linked_worktree_runs(self) -> None:
        self.assertIsNone(self.decide("git checkout -- a.txt", cwd=self.lane))
        self.assertIsNone(self.decide(f"git -C {self.side} reset --hard"))
        self.assertIsNone(self.decide(f"W={self.lane}; cd $W && git reset --hard && git clean -fd"))

    def test_discard_in_an_unknown_folder_gets_a_deny(self) -> None:
        found = self.decide("cd $(git worktree list | tail -1 | cut -d' ' -f1) && git reset --hard")
        self.assertEqual(found[0], "discard")

    def test_other_asks_run_with_a_warning(self) -> None:
        self.assertIsNone(self.decide("rm -rf build-old"))
        self.assertIsNone(self.decide("psql -c 'DROP DATABASE rt1362s_0101'"))
        self.assertIsNone(self.decide(f"git -C {self.repo} worktree remove --force {self.lane}"))

    def test_deny_json_names_the_reason(self) -> None:
        out = up.deny_json("discard", self.repo, "no message from the owner in this session for 45 min")
        self.assertIn('"permissionDecision": "deny"', out)
        self.assertIn("45 min", out)
        self.assertIn("main checkout", out)


if __name__ == "__main__":
    unittest.main()
