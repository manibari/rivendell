"""Exercise the executable hook against local refs."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


HOOK = Path(__file__).resolve().with_name("pr_rule_hook.py")


class HookTests(unittest.TestCase):
    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=Tests", "-c", "user.email=test@example.invalid",
                        "-c", "commit.gpgSign=false", *args], cwd=self.repo,
                       capture_output=True, check=True)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "test repo"
        self.repo.mkdir()
        self.log = self.root / "pr-rule.log"
        self.git("init", "-b", "main")
        self.git("remote", "add", "origin", str(self.root))
        for subject in ("base", "one", "two"):
            self.git("commit", "--allow-empty", "-m", subject)
        self.git("update-ref", "refs/remotes/origin/main", "HEAD~2")

    def invoke(self, command, cwd=None, **env):
        payload = json.dumps(dict(cwd=str(cwd or self.repo), tool_input=dict(command=command)))
        return subprocess.run([HOOK], input=payload if command else "{", text=True, check=True,
                              capture_output=True, env={**os.environ, "SK_STATE_DIR": str(self.root),
                                                        **env}).stdout

    def deny(self, command, cwd=None):
        before = self.log.read_text().splitlines() if self.log.exists() else []
        output = json.loads(self.invoke(command, cwd))["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PreToolUse")
        self.assertEqual(output["permissionDecision"], "deny")
        self.assertIn("2", output["permissionDecisionReason"])
        self.assertIn("sk pr open", output["permissionDecisionReason"])
        self.assertEqual(len(self.log.read_text().splitlines()), len(before) + 1)

    def test_forms(self):
        for command in (
            "git push origin main", "git push", "git push origin", "git push origin HEAD:main",
            "git push origin x:main", "git push origin master", "git push --force origin main",
            "git push origin +main", "git push origin refs/heads/main",
            "git push origin HEAD:refs/heads/main", "git push other main",
            "git push --all", "git push origin --mirror", "command git push origin main",
            "/usr/bin/git push origin main", "true && git push origin main",
            "true;git push origin main", "true|git push origin main",
            "git push origin topic && git push origin main", "git push origin 'main",
            'bash -c "git push origin main"', "sh -c 'git push origin main'",
            'zsh -c "git push origin main"', "true\ngit push origin main",
            "true # comment\ngit push origin main", "git push origin ${DEST:-main}",
            'eval "git push origin main"', "echo main | xargs git push origin",
            "xargs git push origin main", "B=main; git push origin $B", "git push origin HEAD:$B",
            "caffeinate -i git push origin main",
            "timeout 30 git push origin main", "timeout -s TERM 30 git push origin main",
            "timeout -k 5 30 git push origin main", "caffeinate -t 60 git push origin main",
            "/usr/bin/time --output timing.log git push origin main", "time -f %e git push origin main",
            "cat <<'END DOC'\ntext\nEND DOC\ngit push origin main", "nohup git push origin main", "time git push origin main",
            "git push origin `echo main`", "cat <<'END-DOC'\ntext\nEND-DOC\ngit push origin main",
        ):
            with self.subTest(command=command):
                self.deny(command)
        self.deny('git -C "test repo" push origin main', self.root)
        # The form that passed the first live trial: cd, then the push.
        for command in ('cd "test repo" && git push origin main', 'cd "test repo"; git push',
                        'cd "test repo" && git checkout -q main && git push origin main',
                        'pushd "test repo" && git push origin HEAD:main',
                        f"cd '{self.root / 'test repo'}' && git push origin main",
                        'cd / && cd - ; cd "test repo" && git push origin main',
                        '(cd "test repo" && git push origin main)',
                        '(cd /tmp && ls); cd "test repo" && git push',
                        'pushd /tmp && pushd / && popd && popd && cd "test repo" && git push',
                        'cd "test repo/.." && git -C "test repo" push origin main',
                        'cd "test repo" && pushd /tmp && pushd && git push origin main',
                        ):
            with self.subTest(command=command):
                self.deny(command, self.root)
        # A directory that is not there yet: the repo is unknown, so a push that can
        # reach the default branch is denied, and a push of a named branch is not.
        for command in ('cd "test repo"; cd missing-dir; git push origin main',
                        "git clone URL new-repo && cd new-repo && git commit -m x && git push origin main",
                        "git clone URL new-repo && cd new-repo && git push",
                        "git clone URL new-repo && cd new-repo && time git push origin main",
                        'git clone URL new-repo && cd new-repo && bash -c "git push origin main"',
                        'cd new-repo; eval "git push origin main"', "cd new-repo; xargs git push origin main"):
            with self.subTest(command=command):
                out = json.loads(self.invoke(command, self.root))["hookSpecificOutput"]
                self.assertEqual(out["permissionDecision"], "deny")
                self.assertIn("sk pr open", out["permissionDecisionReason"])
        for command in ("git clone URL new-repo && cd new-repo && git push -u origin topic",
                        "(cd missing-dir && git push origin main); ls",):
            with self.subTest(command=command):
                self.assertEqual(self.invoke(command, self.root).strip() == "", command.startswith("git clone"))
        # The directory of a subshell ends with it: these pushes run where there is no repo.
        for command in ('(cd "test repo" && git status) && git push origin main',
                        'pushd "test repo" && popd && git push origin main',
                        'cd "test repo" && cd - && git push'):
            with self.subTest(command=command):
                self.assertEqual(self.invoke(command, self.root), "")

    def test_ignore(self):
        self.git("tag", "v1")
        for command in (
            "git push origin topic", "git push -u origin topic", "git push origin main:topic",
            "git push --tags", "git push origin v1", "git push origin tag main",
            "git push origin refs/tags/main", "git push origin --delete main",
            "git push origin :main", "git push --dry-run origin main", "git push -n origin main",
            'echo "git push origin main"',
            "cat <<'END-DOC'\ngit push origin main\nEND-DOC", "cat <<'END DOC'\ngit push origin main\nEND DOC",
            'cat <<"END DOC"\ngit push origin main\nEND DOC', 'git push origin "$SHA:refs/heads/main-fix"',
            "timeout -s TERM 30 echo git push origin main", "time --output t.log echo git push origin main", "time echo git push origin main",
            "timeout 5 echo git push origin main", "nohup echo git push origin main",
            "caffeinate -i echo git push origin main", 'git push origin "$SHA:refs/heads/topic"',
            "cat > note.md <<'EOF'\nrun this later:\ngit push origin main\nEOF",
            "cat <<-EOF > note.md\n\tgit push origin main\n\tEOF\necho done", 'grep "git push origin main" file', "git status",
            "true # ignored; git push origin main", "git branch push",
        ):
            with self.subTest(command=command):
                self.assertEqual(self.invoke(command), "")
        self.git("checkout", "-b", "topic")
        self.assertEqual(self.invoke("git push"), "")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertEqual(self.invoke("git push origin main"), "")
        self.git("remote", "remove", "origin")
        self.assertEqual(self.invoke("git push origin main"), "")
        self.assertFalse(self.log.exists())

    def test_custom_default(self):
        self.git("branch", "-m", "stable")
        self.git("update-ref", "refs/remotes/origin/stable", "HEAD~2")
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/stable")
        self.deny("git push")
        self.deny("git push origin HEAD:stable")
        self.git("checkout", "-b", "other", "HEAD~2")
        self.deny("git push --all")
        self.deny("git push --mirror")

    def test_mask(self):
        self.deny("git push https://user:pass@example.invalid/r main && echo ghp_abc sk-123 'Bearer xyz'")
        for secret in ("user:pass", "ghp_abc", "sk-123", "xyz"):
            self.assertNotIn(secret, self.log.read_text())

    def test_error(self):
        self.assertEqual(self.invoke(None), "")
        (self.root / "python3").symlink_to(sys.executable)
        self.assertEqual(self.invoke("git push origin main", PATH=str(self.root)), "")
        lines = self.log.read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(line.startswith("error") for line in lines))
