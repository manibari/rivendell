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
Path(args[6]).write_text("Reviewer: guessed\\nFindings\\n" + os.getenv("VERDICT", "Verdict: pass"))
"""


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
                         ["Reviewer: codex (m-1, reasoning high; from the run log)", "Findings", "Verdict: pass"])
        question = (self.root / "question").read_text()
        for part in ("git diff origin/main...HEAD", self.writer, "Summary", "git log"):
            self.assertIn(part, question)
        self.assertIn("model: m-1", (self.root / "review.log").read_text())
        self.command("review", *args, self.writer, VERDICT="", code=1)
        self.assertNotIn("Verdict:", self.out.read_text())
        self.assertEqual(pr_flow.run_model("user\nmodel: guessed"), ("model unknown", "model unknown"))

    def test_post(self):
        for bad in ("Reviewer: x", "Verdict: pass"):
            self.out.write_text(bad)
            self.command("post", *self.post_args, code=1)
        self.out.write_text("Reviewer: x\nVerdict: pass")
        self.command("post", *self.post_args, THROTTLE="2")
        self.command("post", *self.post_args)
        self.assertEqual(self.data()["writes"], ["71", "71", "71", "61"])
        self.assertEqual(len(self.data()["comments"]), 2)

    def test_partial(self):
        self.out.write_text("Reviewer: x\nVerdict: changes needed")
        self.command("post", *self.post_args, SK_GH_BIN="missing-program", code=2)
        self.assertIn("#61", self.command("post", *self.post_args, FAIL="61", code=1))
        self.command("post", *self.post_args)
        self.assertEqual(self.data()["writes"], ["71", "61", "61"])

    def test_retry_limit_and_unreadable_issue(self):
        self.out.write_text("Reviewer: x\nVerdict: pass")
        self.command("post", *self.post_args, THROTTLE="9", code=1)
        self.assertEqual(self.data()["writes"], ["71"] * 5)
        self.assertIn("#61", self.command("post", *self.post_args, UNREADABLE="61", code=2))
        self.command("post", *self.post_args)
        self.assertEqual([c["number"] for c in self.data()["comments"]], ["71", "61"])
