"""Review coverage across branches and history changes."""

from contextlib import chdir, redirect_stderr
from io import StringIO
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import pr_flow as flow, pr_flow_branch as branch, release, tickets
from scripts.pr_flow_branch_test import A, B, BODY, commit, review


def stamped(key, reviewer, sha, day=2):
    comment = review(key, reviewer, day)
    comment["body"] = comment["body"].replace("- [", f"Commit: {sha}\n- [", 1)
    return comment


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(self.root))
        self.git("init", "-q", "-b", "work")
        self.a = self.make("first")
        self.entries = [self.entry(self.a)]
        self.comments = []
        self.pr = dict(body=f"Ticket: {A}", baseRefName="main", state="OPEN",
                       createdAt="2027-01-01T16:00:00Z")
        self.enterContext(patch.object(flow, "current_repo", return_value=flow.RIVENDELL))
        self.enterContext(patch.object(tickets, "gh_json", side_effect=self.read))
        self.enterContext(patch.object(release, "ROOT", self.root))
        self.enterContext(patch.object(release, "find_open_pr", return_value=("work", 7)))
        self.args = SimpleNamespace(ticket=[A], pr=7, dry_run=True)
        self.out = self.root / "form"

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
             "-c", "commit.gpgSign=false", *args], text=True).strip()

    def make(self, subject, path="code"):
        Path(path).write_text(subject)
        self.git("add", path)
        self.git("commit", "-qm", subject, "-m", "Written by: claude (m)")
        return self.git("rev-parse", "HEAD")

    def entry(self, sha):
        return dict(sha=sha, parents=[dict(sha=p) for p in self.git("show", "-s", "--format=%P", sha).split()],
                    commit=dict(message=self.git("show", "-s", "--format=%B", sha),
                                tree=dict(sha=self.git("rev-parse", sha + "^{tree}")),
                                committer=dict(date=self.git("show", "-s", "--format=%cI", sha))))

    def read(self, args):
        if args[0] == "pr":
            return dict(self.pr, headRefOid=self.entries[-1]["sha"])
        if args[0] == "repo":
            return dict(defaultBranchRef=dict(name="main"))
        return [self.entries if args[1].endswith("/commits") else self.comments]

    def run_review(self, change=lambda: None):
        def model(command, **kwargs):
            change()
            body = review(A, "codex")["body"].split("\n", 2)[2]
            Path(command[-2]).write_text(body)

        original = subprocess.run
        with patch.object(subprocess, "run", side_effect=lambda cmd, **kw:
                          original(cmd, **kw) if cmd[0] == "git" else model(cmd, **kw)):
            flow.review(SimpleNamespace(ticket=A, writer="claude (m)", focus_file=None,
                                        out=self.out, base=self.a))

    def test_local_before_comment(self):
        later = self.make("unread")
        self.git("checkout", "-q", "--detach", self.a)
        self.run_review()
        self.comments.append(dict(body=self.out.read_text(), created_at="2099-01-01T00:00:00Z"))
        self.git("checkout", "-q", "work")
        self.entries.append(self.entry(later))
        for action, args in ((flow.merge, self.args), (release.require_branch_reviews, [A])):
            with self.subTest(action=action.__name__), self.assertRaisesRegex(
                    ValueError, f"codex.*{self.a}.*{later} unread"):
                action(args)

    def test_changed_during_run(self):
        with self.assertRaises(ValueError):
            self.run_review(lambda: self.make("moved"))
        self.assertFalse(self.out.exists())
        with self.assertRaises(ValueError):
            self.run_review(lambda: Path("code").write_text("dirty"))
        self.assertFalse(self.out.exists())

    def test_force_push(self):
        self.comments = [stamped(A, "codex", self.a)]
        self.entries = [self.entry(self.make("replacement"))]
        with self.assertRaisesRegex(ValueError, "replacement"):
            flow.merge(self.args)

    def test_release_and_merges(self):
        self.comments = [stamped(A, "codex", self.a)]
        self.entries.append(self.entry(self.make("release: next", "VERSION")))
        self.git("checkout", "-qb", "side", self.a)
        side = self.entry(self.make("other branch", "side"))
        self.git("checkout", "-q", "work")
        self.git("merge", "-q", "--no-edit", "side")
        self.entries.append(self.entry("HEAD"))
        self.entries[-1]["sha"] = self.git("rev-parse", "HEAD")
        flow.merge(self.args)
        release.require_branch_reviews([A])
        self.entries.insert(-1, side)
        with self.assertRaisesRegex(ValueError, "other branch"):
            flow.merge(self.args)
        self.entries.pop(-2)
        self.git("checkout", "-qb", "conflict", self.a)
        self.make("conflict", "VERSION")
        self.git("checkout", "-q", "work")
        with self.assertRaises(subprocess.CalledProcessError):
            self.git("merge", "--no-edit", "conflict")
        self.entries.append(self.entry(self.make("manual resolution", "VERSION")))
        with self.assertRaisesRegex(ValueError, "manual resolution"):
            flow.merge(self.args)

    def test_two_tickets_two_reviewers(self):
        b, c = "b" * 40, "c" * 40
        self.pr["body"] = BODY
        self.args.ticket = [A, B]
        self.entries = [commit(A, "claude", self.a), dict(commit(B, "codex", b), parents=[dict(sha=self.a)]),
                        dict(commit(A, "codex", c), parents=[dict(sha=b)])]
        self.comments = [stamped(A, "gemini", c), stamped(A, "codex", self.a), stamped(B, "claude", b)]
        with self.assertRaisesRegex(ValueError, f"codex.*{c}"):
            flow.merge(self.args)
        self.comments.append(stamped(A, "codex", c, 3))
        flow.merge(self.args)

    def test_legacy_boundary(self):
        self.comments = [dict(review(A, "codex"), created_at="2099-01-01T00:00:00Z")]
        with self.assertRaisesRegex(ValueError, "sk pr form.*sk pr post"):
            flow.merge(self.args)
        self.pr["createdAt"] = "2027-01-01T15:59:59Z"
        with redirect_stderr(StringIO()) as warnings:
            flow.merge(self.args)
        self.assertIn("警告", warnings.getvalue())

    def test_hash_format(self):
        for sha in (self.a, "F" * 64):
            body = stamped(A, "codex", sha)["body"]
            self.assertTrue(flow.parse_form(body)[1])
            self.assertEqual(flow.form_commit(body), sha.lower())
            self.assertTrue(flow.parse_form(body.replace(f"Ticket: {A}\n", ""))[1])
            for bad in (sha[:-1], "z" * 40, sha + "\nCommit: " + sha):
                with self.assertRaises(ValueError):
                    flow.parse_form(body.replace(sha, bad))
            acceptance = body.replace("Reviewer:", "Acceptor:").replace("Verdict:", "Acceptance:")
            with self.assertRaises(ValueError):
                flow.parse_form(acceptance, acceptance=True)
