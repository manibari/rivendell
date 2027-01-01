"""Offline tests for the ticket PR commands."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from scripts import pr_flow
from scripts.pr_flow_branch_test import release_commits
from scripts.tickets_test import install_fake, issue


FAKE = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
if args[:2] == ["issue", "list"]:
    os.execv("./fake-gh", ["./fake-gh", *args])
db = Path("fake.json")
data = json.loads(db.read_text())
if args[:2] == ["pr", "create"]:
    data["create"] = args
    print("https://example.invalid/pull/71")
elif args[:2] == ["pr", "view"]:
    print(json.dumps(dict(body="Ticket: RIV-051", headRefOid=data["entries"][-1]["sha"])))
elif args[0] == "api" and args[1].endswith("/commits"):
    print(json.dumps([data["entries"]]))
elif args[0] == "api":
    number = args[1].split("/")[-2]
    if number == os.getenv("UNREADABLE"):
        sys.exit(1)
    print(json.dumps([[c for c in data["comments"] if c["number"] == number]]))
elif args[:2] == ["issue", "comment"]:
    number = args[2]
    data["writes"].append(number)
    db.write_text(json.dumps(data))
    if number == os.getenv("FAIL"):
        sys.exit(1)
    if len(data["writes"]) <= int(os.getenv("THROTTLE", 0)):
        sys.exit("was submitted too quickly")
    data["comments"].append(dict(number=number, body=Path(args[4]).read_text()))
else:
    raise AssertionError(args)
db.write_text(json.dumps(data))
"""

CODEX = """#!/usr/bin/env python3
from pathlib import Path
import os, sys
args = sys.argv[1:]
assert args[:6] == ["exec", "-s", "read-only", "-C", os.getcwd(), "-o"]
assert args[-1] == "-"
Path("question").write_text(sys.stdin.read())
print("model: m-1", file=sys.stderr)
print("reasoning effort: high", file=sys.stderr)
Path(args[6]).write_text("Reviewer: guessed\\nCommit: guessed\\n Ticket: guessed\\nReviewer: guessed\\nFindings\\n" + os.getenv("VERDICT", "Verdict: pass"))
"""


class OpenFormTest(unittest.TestCase):
    def parse(self, status, verdict="open"):
        return pr_flow.parse_form(
            f"Acceptor: codex (m)\n- [{status}] a — test.py:4\nAcceptance: {verdict}",
            acceptance=True)

    def test_reasons(self):
        words = ["production", "test-env", "full-tests", "not-built", "owner"]
        for word in words:
            self.assertEqual(self.parse("open: " + word), ("codex", None, 1))
        for status in ("open", "open: ", "open: other"):
            with self.assertRaises(ValueError) as caught:
                self.parse(status)
            for word in words:
                self.assertIn(word, str(caught.exception))

    def test_verdict(self):
        for status, verdict in (("open: production", "pass"), ("fail", "open"), ("pass", "open")):
            with self.assertRaises(ValueError):
                self.parse(status, verdict)
        mixed = "Acceptor: codex (m)\n- [open: owner] a — a.py:1\n- [fail] b — b.py:2\n"
        with self.assertRaises(ValueError):
            pr_flow.parse_form(mixed + "Acceptance: open", acceptance=True)
        self.assertFalse(pr_flow.parse_form(mixed + "Acceptance: fail", acceptance=True)[1])

    def test_review_rejects_open(self):
        items = "".join(f"- [pass] {key} — x.py:1\n" for key in pr_flow.REQUIRED)
        with self.assertRaises(ValueError):
            pr_flow.parse_form("Reviewer: codex (m)\n" + items +
                               "- [open: owner] extra — x.py:2\nVerdict: changes needed")


class FlowTests(unittest.TestCase):
    def program(self, name, source):
        path = self.root / name
        path.write_text(source)
        path.chmod(0o755)
        return str(path)

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=Tests", "-c", "user.email=test@example.invalid",
                        "-c", "commit.gpgSign=false", *args], cwd=self.root, check=True,
                       capture_output=True)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        _, self.db = install_fake(self.root, [issue(61, "RIV-051 TEST: PR")])
        self.env = dict(os.environ, SK_GH_BIN=self.program("pr-gh", FAKE),
                        SK_CODEX_BIN=self.program("fake-codex", CODEX), SK_PR_PAUSE="0",
                        PATH=str(self.root) + os.pathsep + os.environ["PATH"])
        self.program("git", f"""#!/bin/sh
if [ "$1" = push ]; then
    echo "$@" > pushed
    exit 0
fi
exec "{shutil.which('git')}" "$@"
""")
        self.git("init", "-b", "main")
        self.summary = self.root / "summary"
        self.summary.write_text("Summary")
        self.git("add", "summary")
        self.git("commit", "-m", "base")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.writer = "claude (claude-fable-5-2)"
        self.open_args = ("--writer", self.writer, "--summary-file", "summary", "--tests", "passed")
        self.out = self.root / "review"
        self.head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.root, text=True).strip()
        data = self.data()
        data["entries"] = [dict(sha=self.head, commit=dict(message="base"))]
        self.db.write_text(json.dumps(data))
        self.post_args = ("--pr", "71", "--file", "review")

    def command(self, name, *args, code=0, **env):
        result = subprocess.run([sys.executable, pr_flow.__file__, name, "--ticket", "RIV-051", *args],
                                cwd=self.root, env={**self.env, **env}, capture_output=True, text=True)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stdout + result.stderr

    def data(self):
        return json.loads(self.db.read_text())

    def test_open(self):
        self.command("open", *self.open_args, code=1)
        self.git("checkout", "-b", "topic")
        for subject in ("first", "last"):
            self.git("commit", "--allow-empty", "-m", subject)
        self.summary.write_text("changed")
        self.command("open", *self.open_args, code=1)
        self.summary.write_text("Summary")
        footer = self.root / "footer"
        footer.write_text("Fixes #61")
        self.command("open", *self.open_args, "--footer-file", "footer", code=1)
        self.assertFalse((self.root / "pushed").exists())
        footer.write_text("Footer")
        self.assertIn("pull/71", self.command("open", *self.open_args, "--footer-file", "footer"))
        self.assertEqual((self.root / "pushed").read_text().strip(), "push -u origin topic")
        args = self.data()["create"]
        self.assertEqual(args[args.index("--title") + 1], "first")
        body = args[args.index("--body") + 1]
        self.assertIn("Ticket: RIV-051, refs #61", body)
        self.assertIn(self.writer, body)
        self.assertTrue(body.endswith("Footer"))
        self.assertNotRegex(body, r"(?i)(closes|fixes|resolves)\s+#")

    def test_review(self):
        args = ("--out", "review", "--focus-file", "summary", "--writer")
        self.command("review", *args, "codex (m-1)", code=1)
        self.assertFalse((self.root / "question").exists())
        self.command("review", *args, self.writer)
        self.assertEqual(self.out.read_text().splitlines(),
                         ["Reviewer: codex (m-1, reasoning high; from the run log)",
                          "Ticket: RIV-051", f"Commit: {self.head}", "Findings", "Verdict: pass"])
        question = (self.root / "question").read_text()
        for part in ("git diff origin/main...HEAD", self.writer, "Summary", "git log"):
            self.assertIn(part, question)
        self.assertIn("path:line, text in backticks, or a filename with an extension", question)
        self.assertIn("model: m-1", (self.root / "review.log").read_text())
        self.command("review", *args, self.writer, VERDICT="", code=1)
        self.assertNotIn("Verdict:", self.out.read_text())
        self.assertEqual(pr_flow.run_model("user\nmodel: guessed"), ("model unknown", "model unknown"))

    def test_manual_form(self):
        args = ("--reviewer", "claude (m)", "--out", "review")
        self.command("form", *args)
        body = self.out.read_text()
        self.assertEqual(body.splitlines()[:3], ["Reviewer: claude (m)", "Ticket: RIV-051",
                                                f"Commit: {self.head}"])
        self.assertNotIn("Verdict:", body)
        with self.assertRaises(ValueError):
            pr_flow.parse_form(body)
        self.out.write_text("keep")
        self.command("form", *args, code=1)
        self.assertEqual(self.out.read_text(), "keep")
        self.out.unlink()
        self.summary.write_text("dirty")
        for staged in (False, True):
            if staged:
                self.git("add", "summary")
            self.command("form", *args, code=1)
            self.command("review", "--writer", self.writer, "--out", "review", code=1)
            self.assertFalse(self.out.exists())
            self.assertFalse((self.root / "question").exists())

    def test_post_after_push(self):
        self.command("form", "--reviewer", "claude (m)", "--out", "review")
        body = self.out.read_text().replace("[ ]", "[pass]").replace("— ", "— x.py:1") + "Verdict: pass"
        data = self.data()
        later = "b" * 40
        data["entries"].append(dict(sha=later, parents=[dict(sha=self.head)], commit=dict(message="later")))
        self.db.write_text(json.dumps(data))
        for sha in (self.head, "c" * 40):
            self.out.write_text(body.replace(self.head, sha))
            self.assertIn(later + " later", self.command("post", *self.post_args, code=1))
        self.out.write_text(body.replace(f"Commit: {self.head}\n", ""))
        self.assertIn("sk pr form", self.command("post", *self.post_args, code=1))
        self.assertEqual(self.data()["writes"], [])

    def test_post(self):
        for bad in ("Reviewer: x", "Verdict: pass"):
            self.out.write_text(bad)
            self.command("post", *self.post_args, code=1)
        self.out.write_text(f"Reviewer: x\nCommit: {self.head}\nVerdict: pass")
        self.command("post", *self.post_args, THROTTLE="2")
        self.command("post", *self.post_args)
        self.assertEqual(self.data()["writes"], ["71", "71", "71", "61"])
        self.assertEqual(len(self.data()["comments"]), 2)

    def test_post_mixed_issues(self):
        data = self.data()
        data["issues"].extend([dict(issue(126, "RIV-089 TEST: Bad"), body="bad"),
                               issue(87, "RIV-086 TEST: Good")])
        self.db.write_text(json.dumps(data))
        self.out.write_text(f"Reviewer: x\nCommit: {self.head}\nVerdict: pass")
        self.assertIn("#126 RIV-089", self.command("post", *self.post_args))
        self.assertEqual(self.data()["writes"], ["71", "61"])
        data["issues"][0]["body"], data["issues"][1]["body"] = (
            data["issues"][1]["body"], data["issues"][0]["body"])
        self.db.write_text(json.dumps(data))
        error = self.command("post", *self.post_args, code=1)
        self.assertIn("#61 RIV-051", error)
        self.assertNotIn("無法讀取 GitHub", error)
        error = self.command("post", *self.post_args, code=2, SK_GH_BIN="missing-program")
        self.assertIn("無法讀取 GitHub", error)
        self.assertIn("missing-program", error)

    def test_partial(self):
        self.out.write_text(f"Reviewer: x\nCommit: {self.head}\nVerdict: changes needed")
        self.command("post", *self.post_args, SK_GH_BIN="missing-program", code=2)
        self.assertIn("#61", self.command("post", *self.post_args, FAIL="61", code=1))
        self.command("post", *self.post_args)
        self.assertEqual(self.data()["writes"], ["71", "61", "61"])

    def test_retry_limit_and_unreadable_issue(self):
        self.out.write_text(f"Reviewer: x\nCommit: {self.head}\nVerdict: pass")
        self.command("post", *self.post_args, THROTTLE="9", code=1)
        self.assertEqual(self.data()["writes"], ["71"] * 5)
        self.assertIn("#61", self.command("post", *self.post_args, UNREADABLE="61", code=2))
        self.command("post", *self.post_args)
        self.assertEqual([c["number"] for c in self.data()["comments"]], ["71", "61"])


class MergeTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        from types import SimpleNamespace

        self.args = SimpleNamespace(ticket="RIV-055", pr=71, dry_run=False)
        self.pr = dict(state="OPEN", body="Ticket: RIV-055, refs #68.", headRefOid="abc", baseRefName="trunk")
        self.commit = dict(message="work\nWritten by: claude (m)",
                           committer=dict(date="2026-12-23T00:00:00Z"))
        self.form = "Reviewer: codex (m)\n" + "".join(
            f"- [pass] {key} — x.py:1\n" for key in sorted(pr_flow.REQUIRED)) + "Verdict: pass"
        self.comments = [dict(body=self.form, created_at="2026-12-24T00:00:00Z")]

        def read(args):
            if args[-1] == "mergeCommit":
                return dict(mergeCommit=dict(oid="merged"))
            if args[:2] == ["repo", "view"]:
                return {"defaultBranchRef": {"name": "trunk"}}
            if args[:2] == ["pr", "view"]:
                return self.pr
            if args[1].endswith("/commits"):
                return [[dict(sha=self.pr["headRefOid"], commit=self.commit)]]
            self.assertTrue(args[1].endswith("/71/comments"))
            return [self.comments]

        self.enterContext(patch.object(pr_flow.tickets, "gh_json", side_effect=read))
        self.merge = self.enterContext(patch.object(pr_flow, "gh", return_value=SimpleNamespace(returncode=0)))
        self.output = self.enterContext(patch("builtins.print"))

    def refused(self, reason):
        with self.assertRaisesRegex(ValueError, reason):
            pr_flow.merge(self.args)
        self.merge.assert_not_called()

    def test_pr(self):
        for body in ("RIV-055", "depends on RIV-055", "Ticket: RIV-0550",
                     "Ticket: RIV-055\nFixes #68", "Ticket: RIV-055\nresolves a/b#68"):
            self.pr["body"] = body
            self.refused("PR")
        self.pr.update(body="Ticket: RIV-055, refs #68.", state="CLOSED")
        self.refused("PR")

    def test_writer_lines(self):
        cases = [
            ("Written by: claude (claude-fable-5-2). Finding by: codex "
             "(gpt-6.3-astra, reasoning medium), round 3.", {"claude"}),
            ("Changed in review by: claude (claude-fable-5-2): a count by kind "
             "and --limit in the text output.", {"claude"}),
            ("Written by: codex (model unknown in the run record; config "
             "gpt-6.3-astra, reasoning medium).", {"codex"}),
            ("Written by: claude / codex", {"claude", "codex"}),
            ("Written by: claude (m) and codex (m)", {"claude", "codex"}),
        ]
        for line, expected in cases:
            with self.subTest(line=line):
                self.assertEqual(pr_flow.writer_names(line), expected)
                self.commit["message"] = line
                self.assertEqual(pr_flow.writers(71, self.pr)[0], expected)
        for value in ("the team", "claude / the team"):
            with self.assertRaisesRegex(ValueError, "Unknown writer"):
                pr_flow.writer_names("Written by: " + value)

    def test_review_evidence(self):
        for evidence in ("src/tool:42", "`check passed`", "screen.png"):
            with self.subTest(evidence=evidence):
                self.assertTrue(pr_flow.parse_form(self.form.replace("x.py:1", evidence))[1])
        self.comments[0]["body"] = self.form.replace("scope — x.py:1", "scope — whatever")
        self.refused("evidence.*scope")

    def test_duplicate_review_item(self):
        self.comments[0]["body"] = self.form.replace("Verdict:", "- [pass] scope — y.py:3\nVerdict:")
        self.refused("Duplicate item scope")

    def test_dry_run_exit(self):
        from unittest.mock import patch

        with patch.object(sys, "argv", ["sk pr", "merge", "--ticket", "RIV-055",
                                       "--pr", "71", "--dry-run"]), patch.object(pr_flow.tickets, "ROOT"):
            self.pr["body"] = "Ticket: RIV-055"
            self.assertEqual(pr_flow.main(), 0)
            self.comments.clear()
            self.assertEqual(pr_flow.main(), 1)
        self.merge.assert_not_called()

    def test_unknown_writer(self):
        self.commit["message"] = "work"
        self.refused("writers")

    def test_self_review(self):
        self.comments[0]["body"] = self.form.replace("codex", "claude")
        self.refused("independent")

    def test_two_writers(self):
        self.commit["message"] += "\nChanged in review by: codex (m)"
        self.refused("independent")
        self.comments.append(dict(self.comments[0], body=self.form.replace("codex", "claude")))
        pr_flow.merge(self.args)
        self.merge.assert_called_once()

    def test_shared_writer_line(self):
        self.pr["body"] += "\n## Who wrote it\nclaude (m, high), codex (m)\n## Tests\nok"
        self.refused("independent")

    def test_two_writers_one_outside_reviewer(self):
        self.commit["message"] += "\nChanged in review by: gemini (m)"
        self.refused("independent")

    def test_latest_review(self):
        for bad in (self.form.replace("Verdict: pass", "Verdict: changes needed"),
                    self.form.replace("[pass]", "[fail]", 1), self.form.replace("x.py:1", ""),
                    self.form.replace("scope", "other"), "Reviewer: codex (m)\nVerdict: pass"):
            with self.subTest(bad=bad):
                self.comments.insert(0, dict(body=bad, created_at="2026-12-25T00:00:00Z"))
                self.refused("Review|item|evidence")
                self.comments.pop(0)

    def test_stale(self):
        self.commit["committer"]["date"] = self.comments[0]["created_at"]
        self.refused("latest commit")
        self.pr["body"] += "\n## Who wrote it\nclaude (m)"
        commits = release_commits(self)
        for self.commit["message"], self.pr["headRefOid"] in commits[2:]:
            self.refused("latest commit")
        self.args.dry_run = True
        for self.commit["message"], self.pr["headRefOid"] in commits[:2]:
            pr_flow.merge(self.args)
        self.merge.assert_not_called()
        self.assertEqual(self.output.call_count, 10)

    def test_clean_merge(self):
        self.comments.append(dict(body=self.form.replace("Verdict: pass", "Verdict: changes needed"),
                                  created_at="2026-12-23T12:00:00Z"))
        pr_flow.merge(self.args)
        self.merge.assert_called_once_with("pr", "merge", "71", "--merge", "--match-head-commit", "abc")
        self.output.assert_called_once_with("合併提交 / Merge commit", "merged")


ANY_REPO_GH = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
if args[:2] == ["issue", "list"]:
    os.execv("./fake-gh", ["./fake-gh", *args])
db = Path("repo.json")
data = json.loads(db.read_text())
if args[:2] == ["repo", "view"]:
    print(json.dumps({"defaultBranchRef": {"name": "trunk"}}))
elif args[:2] == ["pr", "view"]:
    if args[-1] == "mergeCommit":
        print(json.dumps({"mergeCommit": {"oid": "merged-oid"}}))
    else:
        print(json.dumps(data["pr"]))
elif args[0] == "api" and args[1].endswith("/commits"):
    print(json.dumps([data["commits"]]))
elif args[0] == "api" and args[1].endswith("/comments"):
    number = args[1].split("/")[-2]
    print(json.dumps([[item for item in data["comments"] if str(item["number"]) == number]]))
elif args[:2] == ["pr", "merge"]:
    data["merged"].append(args)
    db.write_text(json.dumps(data))
elif args[:2] == ["issue", "comment"]:
    number = args[2]
    data["posted"].append(number)
    data["comments"].append({"number": number, "body": Path(args[4]).read_text(),
                             "created_at": "2026-12-24T00:00:00Z"})
    db.write_text(json.dumps(data))
else:
    raise AssertionError(args)
"""


class AnyRepoTests(unittest.TestCase):
    def program(self, name, source):
        path = self.root / name
        path.write_text(source)
        path.chmod(0o755)
        return str(path)

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=Tests", "-c", "user.email=test@example.invalid",
                        "-c", "commit.gpgSign=false", *args], cwd=self.root, check=True,
                       capture_output=True)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.git("init", "-b", "main")
        self.git("remote", "add", "origin", "https://github.com/Chimes-AI-Projects/Chimes-ERP.git")
        self.summary = self.root / "summary"
        self.summary.write_text("Summary")
        self.git("add", "summary")
        self.git("commit", "-m", "base")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

        self.gate_file = self.root / "gate-repos.json"
        self.gate_file.write_text(json.dumps({
            "manibari/rivendell": {"ticket": r"RIV-\d+", "actions": ["merge", "close", "approve"]},
            "Chimes-AI-Projects/Chimes-ERP": {"ticket": r"ERP-\d+", "actions": ["merge"]},
        }))

        self.review_form = "Reviewer: codex (m-1)\n" + "".join(
            f"- [pass] {key} — app/erp.py:1\n" for key in sorted(pr_flow.REQUIRED)) + "Verdict: pass"
        self.db = self.root / "repo.json"
        self.reset_db()

        self.env = dict(
            os.environ,
            SK_GH_BIN=self.program("repo-gh", ANY_REPO_GH),
            SK_CODEX_BIN=self.program("fake-codex", CODEX),
            SK_GATE_REPOS=str(self.gate_file),
            SK_PR_PAUSE="0",
        )

    def reset_db(self, *, body=None, review=None, head="sha-1"):
        data = {
            "pr": {
                "state": "OPEN",
                "body": body if body is not None else "ERP-3736: Fix tax calculation\nrefs #72\n\n## Who wrote it\nclaude (m-1)",
                "headRefOid": head,
                "baseRefName": "trunk",
            },
            "commits": [{
                "sha": head,
                "commit": {
                    "message": "fix\nWritten by: claude (m-1)",
                    "committer": {"date": "2026-12-23T00:00:00Z"},
                },
            }],
            "comments": [{
                "number": "101",
                "body": review if review is not None else self.review_form,
                "created_at": "2026-12-24T00:00:00Z",
            }],
            "merged": [],
            "posted": [],
        }
        self.db.write_text(json.dumps(data))

    def data(self):
        return json.loads(self.db.read_text())

    def run_pr(self, *args, code=0, **env):
        result = subprocess.run([sys.executable, pr_flow.__file__, *args],
                                cwd=self.root, env={**self.env, **env}, capture_output=True, text=True)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stdout + result.stderr

    def test_merge_with_bad_neighbor(self):
        self.git("remote", "set-url", "origin", f"https://github.com/{pr_flow.RIVENDELL}.git")
        install_fake(self.root, [issue(61, "RIV-051 TEST: PR"), issue(87, "RIV-086 TEST: Good"),
                                 dict(issue(126, "RIV-089 TEST: Bad"), body="bad")])
        self.reset_db(body="Ticket: RIV-051, refs #61.", review="", head="a" * 40)
        review = self.root / "review.md"
        review.write_text(self.review_form.replace("\n", "\nCommit: " + "a" * 40 + "\n", 1))
        post = self.run_pr("post", "--ticket", "RIV-051", "--pr", "101", "--file", str(review))
        self.assertIn("#126 RIV-089", post)
        self.assertEqual(self.data()["posted"], ["101", "61"])
        output = self.run_pr("merge", "--ticket", "RIV-051", "--pr", "101")
        self.assertIn("merged-oid", output)
        self.assertEqual(len(self.data()["merged"]), 1)

    def test_chimes_erp_merge(self):
        output = self.run_pr("merge", "--ticket", "ERP-3736", "--pr", "101")
        self.assertIn("merged-oid", output)
        self.assertEqual(self.data()["merged"], [["pr", "merge", "101", "--merge", "--match-head-commit", "sha-1"]])

    def test_chimes_erp_refuses_other_review_layout_and_wrong_ticket(self):
        self.reset_db(review="Reviewer: codex (m-1)\nLooks good to me.\n- scope: ok\nVerdict: pass")
        self.run_pr("merge", "--ticket", "ERP-3736", "--pr", "101", code=1)
        self.assertEqual(self.data()["merged"], [])

        self.reset_db()
        wrong = self.run_pr("merge", "--ticket", "ERP-1", "--pr", "101", code=1)
        self.assertIn("first 10 lines", wrong)
        self.assertEqual(self.data()["merged"], [])

        pattern_err = self.run_pr("merge", "--ticket", "RIV-001", "--pr", "101", code=1)
        self.assertIn(r"ERP-\d+", pattern_err)
        self.assertEqual(self.data()["merged"], [])

    def test_ticket_rule_reports_which_part_failed(self):
        self.reset_db(body="ERP-3736: Fix tax\n\n## Who wrote it\nclaude (m-1)")
        missing_refs = self.run_pr("merge", "--ticket", "ERP-3736", "--pr", "101", code=1)
        self.assertIn("refs #<n>", missing_refs)

        late_ticket = "refs #72\n" + ("line\n" * 10) + "ERP-3736\n## Who wrote it\nclaude (m-1)"
        self.reset_db(body=late_ticket)
        missing_top = self.run_pr("merge", "--ticket", "ERP-3736", "--pr", "101", code=1)
        self.assertIn("first 10 lines", missing_top)

    def test_unlisted_repo_uses_default_ticket_pattern(self):
        self.git("remote", "set-url", "origin", "https://github.com/other/tool.git")
        self.reset_db(body="TOOL2-9: Update\nrefs #12\n\n## Who wrote it\nclaude (m-1)")
        self.run_pr("merge", "--ticket", "TOOL2-9", "--pr", "101")
        self.assertEqual(len(self.data()["merged"]), 1)

        self.reset_db(body="bad_1: Update\nrefs #12\n\n## Who wrote it\nclaude (m-1)")
        err = self.run_pr("merge", "--ticket", "bad_1", "--pr", "101", code=1)
        self.assertIn(pr_flow.DEFAULT_TICKET, err)

    def test_post_non_rivendell_with_and_without_refs(self):
        review_file = self.root / "review.md"
        review_file.write_text(self.review_form.replace("\n", "\nCommit: " + "a" * 40 + "\n", 1))
        self.reset_db(review="", head="a" * 40)
        self.run_pr("post", "--ticket", "ERP-3736", "--pr", "101", "--file", str(review_file))
        self.assertEqual(self.data()["posted"], ["101", "72"])

        self.reset_db(body="Ticket: ERP-3736\n\n## Who wrote it\nclaude (m-1)", review="", head="a" * 40)
        self.run_pr("post", "--ticket", "ERP-3736", "--pr", "101", "--file", str(review_file))
        self.assertEqual(self.data()["posted"], ["101"])

    def test_open_refused_outside_rivendell_and_review_works(self):
        err = self.run_pr("open", "--ticket", "ERP-3736", "--writer", "claude (m-1)",
                          "--summary-file", "summary", "--tests", "ok", code=1)
        self.assertIn("manibari/rivendell", err)

        out = self.root / "out.md"
        self.run_pr("review", "--ticket", "ERP-3736", "--writer", "claude (m-1)", "--out", str(out))
        self.assertIn("Verdict: pass", out.read_text())
        self.run_pr("review", "--ticket", "RIV-001", "--writer", "claude (m-1)", "--out", str(out), code=1)
