"""Offline checks for one pull request with several tickets."""

from contextlib import chdir
from pathlib import Path
import subprocess
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from scripts import pr_flow as flow, release, tickets

A, B = "RIV-070", "RIV-071"
BODY = f"Ticket: {A}, refs #94.\nTicket: {B}, refs #95.\n## Who wrote it\nclaude (m)\ncodex (m)"


def release_commits(test):
    root = Path(test.enterContext(tempfile.TemporaryDirectory()))
    test.enterContext(chdir(root))

    def git(*args):
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                                        "-c", "commit.gpgSign=false", *args], text=True).strip()

    def make(subject, *files):
        for name in files:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(subject)
        git("add", "--", *files)
        git("commit", "-qm", subject)
        return subject, git("rev-parse", "HEAD")

    git("init", "-q")
    make("base", "README.md")
    return [
        make("release: 1", *release.FILES),
        make("docs: ticket snapshot after 1", "TODOS.md"),
        make("release: x", "VERSION", "scripts/a.py"),
        make("docs: ticket snapshot after x", "scripts/a.py"),
        ("release: missing", "f" * 40),
    ]


def commit(key, writer, sha, day=1):
    return dict(sha=sha, commit=dict(message=f"{key} work\nWritten by: {writer} (m)",
                                    committer=dict(date=f"2026-12-0{day}T00:00:00Z")))


def review(key, executor, day=2):
    items = "".join(f"- [pass] {item} — x.py:1\n" for item in sorted(flow.REQUIRED))
    return dict(body=f"Reviewer: {executor} (m)\nTicket: {key}\n{items}Verdict: pass",
                created_at=f"2026-12-0{day}T00:00:00Z")


class BranchTests(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(pr=7, ticket=[A, B], dry_run=False)
        self.pr = dict(state="OPEN", headRefOid="bbbbbbb", baseRefName="trunk", body=BODY)
        self.entries = [commit(A, "claude", "aaaaaaa"), commit(B, "codex", "bbbbbbb")]
        self.comments = [review(A, "codex"), review(B, "claude", 4)]
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.root / "form"
        self.enterContext(patch.object(flow, "current_repo", return_value=flow.RIVENDELL))
        self.enterContext(patch.object(tickets, "gh_json", side_effect=self.read))
        self.write = self.enterContext(patch.object(flow, "gh", return_value=SimpleNamespace(
            returncode=0, stdout="created")))
        self.output = self.enterContext(patch("builtins.print"))

    def read(self, args):
        if args == ["repo", "view", "--json", "defaultBranchRef"]:
            return {"defaultBranchRef": {"name": "trunk"}}
        if args[-1] == "mergeCommit":
            return dict(mergeCommit=dict(oid="merged"))
        if args[0] == "pr":
            return dict(self.pr)
        return [self.entries if args[1].endswith("/commits") else self.comments]

    def refused(self, text):
        with self.assertRaisesRegex(ValueError, text):
            flow.merge(self.args)
        self.write.assert_not_called()

    def test_work_branch_base_blocks_merge_and_release(self):
        self.pr["baseRefName"] = "feature/other"
        self.refused("feature/other")
        with patch.object(release, "find_open_pr", return_value=("work", 7)), \
                patch.object(release, "git", side_effect=["work", "bbbbbbb"]), \
                self.assertRaisesRegex(ValueError, "feature/other"):
            release.require_branch_reviews([A, B])

    def test_missing_base_blocks_merge(self):
        del self.pr["baseRefName"]
        self.refused("目標分支")

    def test_cross_review_and_head(self):
        flow.merge(self.args)
        self.write.assert_called_once_with("pr", "merge", "7", "--merge", "--match-head-commit", "bbbbbbb")

    def test_missing_and_self(self):
        self.comments.pop()
        self.refused(B)
        self.comments.append(review(B, "codex"))
        self.refused("independent")
        self.comments[-1]["body"] = review(B, "claude")["body"].replace(f"Ticket: {B}\n", "")
        self.refused("without Ticket:")

    def test_latest_per_ticket(self):
        self.comments.append(review(A, "codex", 3))
        self.comments[-1]["body"] = self.comments[-1]["body"].replace("Verdict: pass", "Verdict: changes needed")
        self.refused("requests changes")
        self.comments.append(review(A, "codex", 4))
        flow.merge(self.args)

    def test_dates(self):
        self.args.dry_run = True
        self.entries[1] = commit(B, "codex", "bbbbbbb", 3)
        flow.merge(self.args)
        self.assertIn(A, str(self.output.call_args_list))
        self.assertIn(B, str(self.output.call_args_list))
        self.entries[0] = commit(A, "claude", "aaaaaaa", 3)
        self.refused(A + " .*predates")

    def test_exact_set(self):
        self.args.ticket = [A]
        self.refused(B)
        self.args.ticket = [A, "RIV-072"]
        self.refused(B + ".*RIV-072")
        self.args.ticket = [A, A, B]
        self.refused("Duplicate")

    def test_untagged_and_prefix(self):
        self.entries.insert(0, commit(A + "0", "claude", "123456789"))
        self.entries.insert(0, commit("other", "claude", "987654321"))
        self.refused("(?s)9876543 other work.*1234567 RIV-0700 work")

    def test_missing_writer_or_ticket(self):
        self.entries[0]["commit"]["message"] = A
        self.refused("aaaaaaa")
        self.entries[0] = commit(B, "codex", "aaaaaaa")
        self.refused(A + " .*No commits")

    def test_shared_commit(self):
        self.entries[0]["commit"]["message"] += "\n" + B
        self.refused(B)
        self.comments.append(review(B, "gemini"))
        flow.merge(self.args)

    def test_merge_tree(self):
        entry = commit("merge", "claude", "abcdefg")
        entry["parents"] = [dict(sha="left"), dict(sha="right")]
        entry["commit"]["tree"] = dict(sha="clean")
        self.entries.insert(0, entry)
        with patch("subprocess.run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = "different"
            self.refused("abcdefg")
            self.assertEqual(run.call_args.args[0], ["git", "merge-tree", "--write-tree", "left", "right"])
            run.return_value.stdout = "clean"
            run.return_value.returncode = 1
            self.refused("abcdefg")
            run.return_value.returncode = 0
            flow.merge(self.args)

    def test_accept_other_ticket(self):
        self.args.file = self.file
        row = dict(id=A, number=94, status="review", version="1", note="")
        with patch.object(tickets, "write_issue") as write:
            for name in ("claude", "codex"):
                self.file.write_text(f"Acceptor: {name} (m)\nTicket: {A}\n- [pass] a — x.py:4\nAcceptance: pass")
                if name == "claude":
                    with self.assertRaisesRegex(ValueError, "Writer"):
                        tickets.accept(row, self.args)
                    write.assert_not_called()
                else:
                    tickets.accept(row, self.args)
                    self.assertEqual(write.call_count, 2)

    def test_post(self):
        self.entries[1]["sha"] = self.pr["headRefOid"] = "b" * 40
        for comment in self.comments:
            comment["body"] = comment["body"].replace("- [pass]", "Commit: " + "b" * 40 + "\n- [pass]", 1)
        self.args.ticket = B
        self.args.file = self.file
        for text in (self.comments[0]["body"], self.comments[1]["body"].replace(f"Ticket: {B}\n", "")):
            self.file.write_text(text)
            with self.assertRaisesRegex(ValueError, B):
                flow.post(self.args)
            self.write.assert_not_called()
        self.file.write_text(self.comments[1]["body"])
        with patch.object(tickets, "read_tickets", return_value=[dict(id=B, number=95)]), \
                patch.object(flow, "posted", return_value=False), patch("time.sleep"):
            flow.post(self.args)
        self.assertEqual([c.args[2] for c in self.write.call_args_list], ["7", "95"])

    def test_open(self):
        ids = [f"RIV-07{i}" for i in range(6)]
        self.file.write_text("Summary")
        args = SimpleNamespace(ticket=ids, summary_file=self.file, footer_file=None,
                               writer="claude (m)", tests="passed")
        rows = [dict(id=key, number=i + 94) for i, key in enumerate(ids)]
        with patch.object(flow, "git", side_effect=["topic", "main", "", "work", ""]), \
                patch.object(tickets, "read_tickets", return_value=rows):
            flow.open_pr(args)
        self.assertEqual(flow.declared_tickets(self.write.call_args.args[-1]), set(ids))
        self.assertIn("Warning", str(self.output.call_args_list))
        args.ticket = [A, A]
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            flow.open_pr(args)

    def test_review(self):
        args = SimpleNamespace(ticket=A, writer="claude (m)", base="origin/main",
                               focus_file=None, out=self.file)

        def run(command, **kwargs):
            if command[:2] == ["git", "status"]:
                return SimpleNamespace(stdout="")
            if command[:2] == ["git", "rev-parse"]:
                return SimpleNamespace(stdout="a" * 40)
            if command[0] == "git":
                return SimpleNamespace(stdout=f"abc {A}\0def {B}\0")
            self.assertIn("Ticket commits: abc.", kwargs["input"])
            Path(command[-2]).write_text("Verdict: pass")

        with patch("subprocess.run", side_effect=run):
            flow.review(args)
        self.assertEqual(flow.form_ticket(self.file.read_text()), A)

    def test_body_only_writer_has_no_narrower_scope(self):
        self.pr["body"] += "\ngemini (m)"
        self.refused("independent")
        self.comments.extend([review(A, "qwen"), review(B, "qwen", 4)])
        flow.merge(self.args)

    def test_release_exemptions_do_not_cover_manual_merges(self):
        entry = commit("other", "claude", "release", 5)
        self.entries.insert(0, entry)
        entry["commit"]["message"] = "release: 1"
        entry["parents"] = [dict(sha="left"), dict(sha="right")]
        with patch("subprocess.run", side_effect=OSError):
            self.refused("Missing ticket")
        entry.pop("parents")
        commits = release_commits(self)
        for message, sha in commits[2:]:
            entry["sha"] = sha
            entry["commit"]["message"] = message
            self.refused("Missing ticket")
        for message, sha in commits[:2]:
            entry["sha"] = sha
            entry["commit"]["message"] = message
            flow.merge(self.args)

    def test_malformed_or_duplicate_declarations(self):
        self.pr["body"] += "\nTicket: RIV-072, refs #96"
        self.refused("malformed")
        self.pr["body"] = BODY + "\nTicket: RIV-070"
        self.refused("Duplicate")

    def test_require_reviews_shared_checks(self):
        from scripts import pr_flow_branch

        self.assertEqual(pr_flow_branch.require_reviews(flow, 7, [A, B]), "bbbbbbb")

        self.entries[0] = commit(A, "gemini", "aaaaaaa")
        self.entries[0]["commit"]["message"] += "\nChanged in review by: codex (m)"
        with self.assertRaises(ValueError) as ctx:
            pr_flow_branch.require_reviews(flow, 7, [A, B])
        self.assertIn(A, str(ctx.exception))
        self.assertIn("已有：codex", str(ctx.exception))
        self.assertIn("gemini", str(ctx.exception))

        self.comments.append(review(A, "gemini", 3))
        self.comments[-1]["body"] = self.comments[-1]["body"].replace("Verdict: pass", "Verdict: changes needed")
        with self.assertRaisesRegex(ValueError, f"{A}.*gemini"):
            pr_flow_branch.require_reviews(flow, 7, [A, B])

        self.comments = [{"body": 123, "created_at": "bad"}]
        with self.assertRaises(tickets.TicketsUnreadable):
            pr_flow_branch.require_reviews(flow, 7, [A, B])
