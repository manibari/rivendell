"""Run the audit CLI against a local GitHub substitute."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("rule_audit.py")
RIV = "manibari/rivendell"
ERP = "Chimes-AI-Projects/Chimes-ERP"
START = "2026-12-22T00:00:00Z"
SHA = "abc123456789"
RELEASE = "release: 1.0.0 — x"
BODY = "RIV-054 refs #67\nWritten by: codex (m)"
FAKE = """#!/usr/bin/env python3
import json
import os
import re
import sys

command, path, *flags = sys.argv[1:]
assert command == "api"
data = json.loads(os.environ["AUDIT_DATA"])
root, owner, name, *rest = path.split("/")
assert root == "repos"
repo = data[owner + "/" + name]
if repo is None:
    sys.exit(7)
key = "/".join(rest)
if key.startswith("commits?"):
    assert re.fullmatch(r"commits[?]sha=trunk&since=[0-9T:.Z-]+&per_page=100", key)
    key = "commits"
paged = key in ("commits", "issues/67/comments", "pulls/67/commits")
assert flags == (["--paginate"] if paged else [])
print(json.dumps(repo[key]))
"""


def review(verdict="pass", executor="claude", hour=10):
    return {"body": f"Reviewer: {executor} (x)\nVerdict: {verdict}",
            "created_at": f"2026-12-23T{hour}:00:00Z"}


def commit(message, sha=SHA):
    return {"sha": sha, "commit": {"message": message}}


def fixture(body=BODY, comments=None, messages=()):
    pull = {"number": 67, "body": body, "title": "Audit changes",
            "merged_at": "2026-12-23T12:00:00Z"}
    return {"": {"default_branch": "trunk"},
            "commits": [commit(RELEASE)],
            f"commits/{SHA}/pulls": [pull],
            "issues/67/comments": [review()] if comments is None else comments,
            "pulls/67/commits": [commit(m) for m in messages]}


class AuditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.binary = Path(temp.name) / "fake-gh"
        self.binary.write_text(FAKE)
        self.binary.chmod(0o755)

    def run_cli(self, data, status, *args):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), *args], text=True, capture_output=True,
            env={**os.environ, "SK_GH_BIN": str(self.binary), "AUDIT_DATA": json.dumps(data)})
        self.assertEqual(result.returncode, status, result.stderr + result.stdout)
        return result

    def check(self, repo, *codes):
        result = self.run_cli({RIV: repo}, int(bool(codes)), "--repo", RIV,
                              "--since", START, "--json")
        report = json.loads(result.stdout)[RIV]
        self.assertEqual(report["since"], START)
        self.assertEqual([f["code"] for f in report["findings"]], list(codes))
        return report

    def test_text_limit(self):
        repo = fixture()
        repo[f"commits/{SHA}/pulls"] = []
        full = self.run_cli({RIV: repo}, 1, "--repo", RIV, "--since", START).stdout
        self.assertIn("direct-push 1", full)
        self.assertIn(SHA[:7], full)
        cut = self.run_cli({RIV: repo}, 1, "--repo", RIV, "--since", START, "--limit", "0").stdout
        self.assertIn("direct-push 1", cut)
        self.assertNotIn(SHA[:7], cut)
        # A negative limit is an argument error, not a wrong count.
        bad = self.run_cli({RIV: repo}, 2, "--repo", RIV, "--since", START, "--limit", "-1")
        self.assertIn("--limit", bad.stderr)

    def test_release_requires_merged_pull(self):
        repo = fixture()
        self.assertEqual(self.check(repo)["pulls"], 1)
        for pulls in ([], [{"merged_at": None}]):
            repo[f"commits/{SHA}/pulls"] = pulls
            report = self.check(repo, "direct-push")
            self.assertEqual(report["findings"], [
                dict(code="direct-push", pr=None, sha=SHA, subject=RELEASE)])

    def test_body(self):
        self.check(fixture(BODY.replace("RIV", "ERP")), "no-ticket")
        for verb in ("Closes", "fixes", "RESOLVES"):
            self.check(fixture(BODY.replace("refs", verb)), "closes-issue")
        self.check(fixture("RIV-054\nWritten by: codex\n## Tests\nclaude (x)"), "no-writer")
        self.check(fixture("RIV-054", messages=["change\nWritten by: qwen (m)"]))

    def test_cross_review(self):
        body = "RIV-054\n## Who wrote it\n- claude (m, high)\n## Tests"
        self.check(fixture(body), "self-review")
        self.check(fixture(body, [review(), review(executor="codex")],
                           ["Written by: codex (m)"]))

    def test_other_layout(self):
        def note(text, hour=10):
            return {"body": text, "created_at": f"2026-12-23T{hour}:00:00Z"}
        # The reviewer is in the text, with a list mark or "Reviewed by:".
        for text in ("## Review\n- Reviewer: Claude Fable 5.2 (claude-fable-5-2). Read the diff.\nVerdict: pass",
                     "Written by: codex (m). Reviewed by: claude read-only (m).\n- Verdict: pass"):
            self.check(fixture(comments=[note(text)]), "review-format")
        # The same layout by the writer is also a self review.
        self.check(fixture(comments=[note("Reviewed by: codex (m)\nVerdict: pass")]),
                   "review-format", "self-review")
        # A later comment with only the final verdict decides.
        self.check(fixture(comments=[review("changes needed"), note("Final state.\nVerdict: pass", 11)]),
                   "review-format")
        self.check(fixture(comments=[review("pass."), ]))
        # A quoted verdict is not a verdict.
        self.check(fixture(comments=[note("Reviewer: claude (x)\nVerdict: changes needed\n> Verdict: pass")]),
                   "merged-on-changes-needed")
        # "Not reviewed by" does not name a reviewer.
        self.check(fixture(comments=[note("Reviewer: codex (x)\nNot reviewed by: Claude\nVerdict: pass")]),
                   "self-review")
        # A review that names no executor.
        self.check(fixture(comments=[note("Reviewer: TBD\nVerdict: pass")]), "no-reviewer")
        # Two writers and one review: the part of the reviewer has no other reviewer.
        self.check(fixture(messages=["x\nWritten by: claude (m)"]), "self-review")

    def test_timing(self):
        self.check(fixture(comments=[]), "no-review")
        parts = [dict(review(), body=line) for line in ("Reviewer: claude", "Verdict: pass")]
        # A verdict with no "Reviewer:" line is a review in another layout, not no review.
        # It also names no reviewer: the "Reviewer:" line is in another comment.
        self.check(fixture(comments=parts), "review-format", "no-reviewer")
        self.check(fixture(comments=[review(hour=13)]), "review-after-merge")
        self.check(fixture(comments=[review(), review("changes needed", hour=13)]))

    def test_last_verdict(self):
        fail = "changes needed"
        self.check(fixture(comments=[review(fail), review(hour=11)]))
        self.check(fixture(comments=[review(), review(fail, hour=11)]),
                   "merged-on-changes-needed")
        self.check(fixture(comments=[review("changes needed\nVerdict: pass")]))

    def test_one_finding_per_pull(self):
        repo = fixture(comments=[])
        repo["commits"].append(commit("another", "def"))
        repo["commits/def/pulls"] = repo[f"commits/{SHA}/pulls"]
        report = self.check(repo, "no-review")
        self.assertEqual((report["commits"], report["pulls"]), (2, 1))
        self.assertEqual(report["findings"][0]["pr"], 67)

    def test_profiles_and_text(self):
        repo = fixture(comments=[])
        repo[f"commits/{SHA}/pulls"][0]["title"] = "a" * 70
        data = {RIV: repo, ERP: fixture(BODY.replace("RIV", "ERP"))}
        output = self.run_cli(data, 1, "--since", "48h").stdout
        self.assertIn("no-review #67 " + "a" * 60 + "\n", output)
        self.assertIn(ERP, output)
        self.assertIn("未發現違規 / No findings", output)

    def test_unreadable(self):
        result = self.run_cli({RIV: None, ERP: fixture()}, 2)
        self.assertIn(RIV, result.stderr)
        self.assertIn(ERP, result.stdout)

    def test_branch_findings(self):
        body = "Ticket: RIV-001, refs #1.\nTicket: RIV-002, refs #2.\n## Who wrote it\ncodex (m)"
        messages = ["RIV-001\nWritten by: codex (m)", "RIV-002\nChanged in review by: claude (m)"]
        first = review(executor="codex")
        first["body"] = first["body"].replace("\n", "\nTicket: RIV-001\n")
        repo = fixture(body, [first, review()], messages)
        result = self.check(repo, "self-review", "no-review")
        self.assertEqual([r["ticket"] for r in result["findings"]], ["RIV-001", "RIV-002"])
        last = review("changes needed", "gemini", 11)
        last["body"] = last["body"].replace("\n", "\nTicket: RIV-002\n")
        earlier = dict(last, body=last["body"].replace("changes needed", "pass"),
                       created_at=first["created_at"])
        self.check(fixture(body, [last, first, earlier], messages),
                   "self-review", "merged-on-changes-needed")
