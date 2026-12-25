"""Exercise the executable hook against local refs."""

import json
import os
from pathlib import Path
import shutil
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

    def invoke(self, command, cwd=None, hook=HOOK, **env):
        payload = json.dumps(dict(cwd=str(cwd or self.repo), tool_input=dict(command=command)))
        return subprocess.run([hook], input=payload if command else "{", text=True, check=True,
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

    def test_itemized_gates(self):
        self.git("remote", "set-url", "origin", "https://github.com/manibari/rivendell.git")
        for expected, commands in {
            "sk pr merge": ["gh pr merge 8", "bash -c 'gh pr merge 8 --merge'",
                            "true && env X=1 /bin/gh -R manibari/rivendell pr merge 8",
                            "eval 'gh pr merge'", "timeout 5 gh pr merge 8",
                            "gh api -X PUT repos/manibari/rivendell/pulls/8/merge"],
            "sk pr post": ["gh pr review 8 --approve", "gh pr review -a"],
            "sk tickets accept": ["gh issue close 8", "gh issue close 8 --reason completed",
                                  "gh api repos/manibari/rivendell/issues/8 -f state=closed",
                                  "gh api repos/manibari/rivendell/issues/8 -F state=closed",
                                  "gh api repos/manibari/rivendell/issues/8 -f state_reason=completed"],
        }.items():
            for command in commands:
                with self.subTest(command=command):
                    result = json.loads(self.invoke(command))["hookSpecificOutput"]
                    self.assertEqual(result["permissionDecision"], "deny")
                    self.assertIn(expected, result["permissionDecisionReason"])

    def test_allowed_gh(self):
        self.git("remote", "set-url", "origin", "git@github.com:manibari/rivendell.git")
        for command in ("gh pr view", "gh pr list", "gh issue comment 8",
                        'gh issue close 8 --reason "not planned"', "echo gh pr merge",
                        "grep 'gh issue close' log", "cat <<EOF\ngh pr merge\nEOF",
                        "gh api repos/manibari/rivendell/issues/8 -f state=open", "gh pr review --comment"):
            with self.subTest(command=command):
                self.assertEqual(self.invoke(command), "")

    def gated(self, command, repo="manibari/rivendell", cwd=None):
        result = json.loads(self.invoke(command, cwd))["hookSpecificOutput"]
        self.assertEqual(result["permissionDecision"], "deny")
        self.assertIn(repo, result["permissionDecisionReason"])

    def test_repo_selection(self):
        merge = "gh pr merge 5 --merge"
        for origin in ("https://github.com/manibari/rivendell.git",
                       "ssh://git@github.com/manibari/rivendell",
                       "git@github.com:manibari/rivendell.git"):
            with self.subTest(origin=origin):
                self.git("remote", "set-url", "origin", origin)
                self.gated(merge)
        self.gated("cd 'test repo' && " + merge, cwd=self.root)
        self.assertEqual(self.invoke("cd .. && " + merge), "")
        for command in ("gh -R other/project pr merge 5", "gh pr merge 5 --repo=other/project",
                        "gh api repos/other/project/pulls/5/merge -X PUT"):
            self.assertEqual(self.invoke(command), "")
        self.gated("gh api repos/manibari/rivendell/pulls/5/merge -X PUT")
        self.gated("gh api repos/{owner}/{repo}/pulls/5/merge -X PUT")
        self.git("remote", "set-url", "origin", "git@github.com:other/project.git")
        for command in (merge, "gh issue close 8", "gh pr review --approve",
                        "gh api repos/{owner}/{repo}/issues/8 -f state=closed",
                        "gh api --method PATCH repos/o/r/issues/8 --input close.json"):
            self.assertEqual(self.invoke(command), "")
        self.gated("gh -R manibari/rivendell pr merge 5")
        self.gated("gh pr merge 5 --repo manibari/rivendell")
        self.gated("gh api repos/manibari/rivendell/pulls/5/merge -X PUT")
        self.gated("cd missing && bash -c 'gh pr merge 5'", "unknown repo")

    def test_shell_commands(self):
        for wrapper in ("cat <<EOF && {}\nbody\nEOF", "bash --norc -c '{}'",
                        "sh -e -c '{}'", "bash --noprofile --posix --login -ec '{}'"):
            with self.subTest(wrapper=wrapper):
                self.git("remote", "set-url", "origin", "git@github.com:other/project.git")
                self.deny(wrapper.format("git push origin main"))
                self.assertEqual(self.invoke(wrapper.format("gh pr merge 5")), "")
                self.git("remote", "set-url", "origin", "https://github.com/manibari/rivendell.git")
                self.deny(wrapper.format("git push origin main"))
                self.gated(wrapper.format("gh pr merge 5"))

    def test_issue_input(self):
        for method in ("--method PATCH", "-X PATCH"):
            with self.subTest(method=method):
                command = f"gh api {method} repos/manibari/rivendell/issues/8 --input close.json"
                self.gated(command)
                self.gated(command.replace("--input ", "--input="))
                self.assertEqual(self.invoke(command.replace("manibari/rivendell", "o/r")), "")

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

    def test_gate_actions_and_legacy_list(self):
        hook_dir = self.root / "hook-copy"
        hook_dir.mkdir()
        hook_copy = hook_dir / "pr_rule_hook.py"
        shutil.copy2(HOOK, hook_copy)
        gate_file = hook_dir / "gate-repos.json"
        gate_file.write_text(json.dumps({
            "manibari/rivendell": {"ticket": r"RIV-\d+", "actions": ["merge", "close", "approve"]},
            "Chimes-AI-Projects/Chimes-ERP": {"ticket": r"ERP-\d+", "actions": ["merge"]},
            "other/closed": {"ticket": r"OTH-\d+", "actions": ["close", "approve"]},
        }), encoding="utf-8")

        self.git("remote", "set-url", "origin", "https://github.com/Chimes-AI-Projects/Chimes-ERP.git")
        for command in ("gh pr merge 5", "gh api repos/Chimes-AI-Projects/Chimes-ERP/pulls/5/merge -X PUT"):
            result = json.loads(self.invoke(command, hook=hook_copy))["hookSpecificOutput"]
            self.assertEqual(result["permissionDecision"], "deny")
            self.assertIn("sk pr merge", result["permissionDecisionReason"])
            self.assertIn("chimes-ai-projects/chimes-erp", result["permissionDecisionReason"])
        for command in ("gh issue close 8",
                        "gh api repos/Chimes-AI-Projects/Chimes-ERP/issues/8 -f state=closed",
                        "gh pr review 5 --approve"):
            self.assertEqual(self.invoke(command, hook=hook_copy), "")

        self.git("remote", "set-url", "origin", "https://github.com/other/closed.git")
        close_result = json.loads(self.invoke("gh issue close 8", hook=hook_copy))["hookSpecificOutput"]
        self.assertEqual(close_result["permissionDecision"], "deny")
        self.assertIn("acceptance tool", close_result["permissionDecisionReason"])
        self.assertNotIn("sk tickets accept", close_result["permissionDecisionReason"])
        approve_result = json.loads(self.invoke("gh pr review 5 --approve", hook=hook_copy))["hookSpecificOutput"]
        self.assertEqual(approve_result["permissionDecision"], "deny")
        self.assertIn("sk pr post", approve_result["permissionDecisionReason"])
        self.assertEqual(self.invoke("gh pr merge 5", hook=hook_copy), "")

        gate_file.write_text(json.dumps(["manibari/rivendell"]), encoding="utf-8")
        self.git("remote", "set-url", "origin", "https://github.com/manibari/rivendell.git")
        for expected, command in (("sk pr merge", "gh pr merge 8"),
                                  ("sk pr post", "gh pr review 8 --approve"),
                                  ("sk tickets accept", "gh issue close 8")):
            result = json.loads(self.invoke(command, hook=hook_copy))["hookSpecificOutput"]
            self.assertEqual(result["permissionDecision"], "deny")
            self.assertIn(expected, result["permissionDecisionReason"])

    def test_sk_gate_repos_ignored(self):
        empty_gate = self.root / "empty-gates.json"
        empty_gate.write_text("{}", encoding="utf-8")
        self.git("remote", "set-url", "origin", "https://github.com/manibari/rivendell.git")
        result = json.loads(self.invoke("gh pr merge 5", SK_GATE_REPOS=str(empty_gate)))["hookSpecificOutput"]
        self.assertEqual(result["permissionDecision"], "deny")
        self.assertIn("sk pr merge", result["permissionDecisionReason"])
        self.assertIn("manibari/rivendell", result["permissionDecisionReason"])

    def test_gh_repo_env(self):
        self.git("remote", "set-url", "origin", "git@github.com:other/project.git")
        for command in (
            "GH_REPO=manibari/rivendell gh pr merge 5",
            "env GH_REPO=manibari/rivendell gh pr merge 5",
            "env -u FOO GH_REPO=manibari/rivendell gh pr merge 5",
            "export GH_REPO=manibari/rivendell; gh pr merge 5",
            "export GH_REPO=manibari/rivendell && gh pr merge 5",
            "GH_REPO=manibari/rivendell; export GH_REPO; gh pr merge 5",
            "GH_REPO=manibari/rivendell bash -c 'gh pr merge 5'",
            "export GH_REPO=manibari/rivendell; bash -c 'gh pr merge 5'",
            "GH_REPO=manibari/rivendell gh api repos/{owner}/{repo}/pulls/5/merge -X PUT",
        ):
            with self.subTest(denied_in_other=command):
                self.gated(command)
        for command in (
            "GH_REPO=manibari/rivendell gh -R other/project pr merge 5",
            "GH_REPO=manibari/rivendell gh api repos/other/project/pulls/5/merge -X PUT",
            "(export GH_REPO=manibari/rivendell && true); gh pr merge 5",
            "export GH_REPO=manibari/rivendell; unset GH_REPO; gh pr merge 5",
            "export GH_REPO=manibari/rivendell; env -u GH_REPO gh pr merge 5",
            "GH_REPO=manibari/rivendell true && gh pr merge 5",
        ):
            with self.subTest(allowed_in_other=command):
                self.assertEqual(self.invoke(command), "")

        self.git("remote", "set-url", "origin", "https://github.com/manibari/rivendell.git")
        for command in (
            "GH_REPO=other/project gh pr merge 5",
            "env GH_REPO=other/project gh pr merge 5",
            "export GH_REPO=other/project; gh pr merge 5",
            "GH_REPO=other/project gh api repos/{owner}/{repo}/pulls/5/merge -X PUT",
        ):
            with self.subTest(allowed_in_rivendell=command):
                self.assertEqual(self.invoke(command), "")
        for command in (
            "GH_REPO=other/project gh -R manibari/rivendell pr merge 5",
            "GH_REPO=other/project gh api repos/manibari/rivendell/pulls/5/merge -X PUT",
            "GH_REPO=$TARGET gh pr merge 5",
            "export GH_REPO=other/project; GH_REPO= gh pr merge 5",
        ):
            with self.subTest(denied_in_rivendell=command):
                self.gated(command)
