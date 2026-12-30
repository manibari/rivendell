"""Check one branch release without external writes."""

import errno
import io
import json
import os
import stat
import subprocess
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import call, patch

from scripts import release


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(release.release_safety, "require_pass"))
        self.enterContext(patch.object(
            release, "require_branch_reviews",
            return_value=release.ReviewState(branch="feat/test", pr_number=1, commit="base123"),
        ))
        blobs = {
            "VERSION": "0.3.0\n",
            "CHANGELOG.md": "# Changelog\n\n## Unreleased\n",
            "docs/development/deliveries.md": "",
        }
        self.enterContext(patch.object(
            release.release_guard,
            "read_git_blob",
            side_effect=lambda _root, _rev, path, _ticket, **_kw: blobs[path],
        ))
        from scripts import pr_flow_branch

        self.enterContext(patch.object(pr_flow_branch, "require_reviews", return_value="base123"))

    def fake_git(self):
        committed = {"done": False}

        def run(op, *args):
            if op == "branch":
                return "feat/test"
            if op == "commit":
                committed["done"] = True
                return ""
            if op == "rev-parse":
                if args == ("--git-common-dir",):
                    return "."
                return "abc1234" if committed["done"] else "base123"
            if op == "rev-list":
                return "abc1234 base123"
            if op == "diff-tree":
                return "\0".join(release.FILES) + "\0"
            return ""

        return run

    def test_partial_snapshot_stops_before_release(self):
        from scripts.tickets_test import install_fake, issue

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, text in zip(release.FILES, ["1.2.3", "## Unreleased\n", ""]):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        binary, db = install_fake(root, [issue(61, "RIV-051 TEST: PR"), issue(87, "RIV-086 TEST: Good"),
                                        dict(issue(126, "RIV-089 TEST: Bad"), body="bad")])
        self.enterContext(patch.dict(os.environ, SK_GH_BIN=str(binary)))
        self.enterContext(patch.object(release, "ROOT", root))
        self.enterContext(patch.object(release.tickets, "ROOT", root))
        self.enterContext(patch("sys.argv", ["release", "--ticket", "RIV-051",
                                             "--kind", "fix", "--title", "Fix"]))
        git = self.enterContext(patch.object(release, "git", return_value=""))
        with redirect_stderr(StringIO()) as errors:
            self.assertEqual(release.main(), 1)
        self.assertIn("#126 RIV-089", errors.getvalue())
        self.assertEqual((root / "VERSION").read_text(), "1.2.3")
        self.assertFalse(json.loads(db.read_text())["writes"])
        self.assertEqual([c.args[0] for c in git.call_args_list], ["diff"])

    def test_one_release(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, text in zip(release.FILES, ["1.2.3", "## Unreleased\n", ""]):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        ids = ["RIV-070", "RIV-071"]
        rows = [dict(id=key, status="in-progress", version="-", note="commit abc1234",
                     url=key, slug="TEST", title="Work") for key in ids]
        self.enterContext(patch.object(release, "ROOT", root))
        self.enterContext(patch("sys.argv", ["release", "--ticket", ids[0], "--ticket", ids[1],
                                             "--kind", "feature", "--title", "Together"]))
        self.enterContext(patch.object(release.tickets, "read_tickets", return_value=rows))
        self.enterContext(patch.object(release.tickets, "export"))
        mark = self.enterContext(patch.object(release.tickets, "released"))
        self.enterContext(patch.object(release.subprocess, "run")).return_value.returncode = 1
        git = self.enterContext(patch.object(release, "git", side_effect=self.fake_git()))
        self.assertEqual(release.main(), 0)
        self.assertEqual((root / "VERSION").read_text(), "1.3.0\n")
        ledger = (root / release.FILES[2]).read_text()
        self.assertEqual(ledger.count("```json"), 1)
        delivery = json.loads(ledger.split("```json")[1].split("```")[0])
        self.assertEqual(delivery["work_ids"], ids)
        self.assertEqual(delivery["version"], "1.3.0")
        self.assertEqual([c for c in git.call_args_list if c.args[0] == "tag"],
                         [call("tag", "-a", "v1.3.0", "-m", "1.3.0 — Together", "abc1234")])
        self.assertEqual(mark.call_args_list, [call(row, "1.3.0", "abc1234") for row in rows])

    def released_again(self, status, version="1.2.3"):
        """Release a ticket that has version 1.2.3. Give the result, the files and the writes."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        old = ["1.2.3", "## Unreleased\n\n## 1.2.3 — First — 2026-12-26\n\n- RIV-070 old\n",
               '```json\n{"version": "1.2.3", "work_ids": ["RIV-070"]}\n```\n']
        for name, text in zip(release.FILES, old):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        row = dict(id="RIV-070", number=7, status=status, version=version, note="", url="u",
                   slug="TEST", title="Work", zh="", module="release")
        argv = ["release", "--ticket", "RIV-070", "--kind", "fix", "--title", "Again"]
        with (patch.object(release, "ROOT", root), patch("sys.argv", argv),
              patch.object(release.tickets, "read_tickets", return_value=[row]),
              patch.object(release.tickets, "export"),
              patch.object(release.tickets, "write_issue") as write,
              patch.object(release.tickets, "ensure_labels") as label,
              patch.object(release.subprocess, "run") as run,
              patch.object(release, "git", side_effect=self.fake_git()) as git):
            run.return_value.returncode = 1
            code = release.main()
        new = [(root / name).read_text() for name in release.FILES]
        return code, old, new, write, label, git

    def test_returned_ticket_gets_a_new_version(self):
        code, old, new, write, label, _ = self.released_again("in-progress")
        self.assertEqual(code, 0)
        self.assertEqual(new[0], "1.2.4\n")
        self.assertIn(old[1].split("## Unreleased\n\n")[1], new[1])
        self.assertTrue(new[2].startswith(old[2].rstrip()))
        self.assertEqual(len(write.call_args_list), 2)
        self.assertEqual(write.call_args_list[0].args, ("/7/comments",))
        self.assertEqual(write.call_args_list[1].args, ("/7",))
        self.assertIn("version: 1.2.4", write.call_args_list[1].kwargs["body"])
        self.assertEqual(write.call_args_list[1].kwargs["labels"], ["status:review"])
        label.assert_called_once_with(["status:review"])

    def test_refused_release_changes_nothing(self):
        # A ticket that waits for acceptance, and a returned one with a newer version than VERSION.
        for args in (("review",), ("in-progress", "1.10.0")):
            with self.subTest(args=args):
                code, old, new, write, label, git = self.released_again(*args)
                self.assertEqual(code, 1)
                self.assertEqual(new, old)
                write.assert_not_called()
                label.assert_not_called()
                self.assertFalse([c for c in git.call_args_list if c.args[0] in ("commit", "tag")])


class SafetyGateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.main = self.root / "main"
        self.api = self.root / "apps/dashboard-api"
        self.folder = self.api / "tests/safety"
        self.guard = self.root / "platform/console/drafter_guard_test.py"
        for name in release.release_safety.REQUIRED:
            if name.startswith("platform/console/"):
                self.write_case(self.root / name, "pass")
        self.old = dict.fromkeys(release.FILES, "before")
        for name, value in self.old.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value)
        self.enterContext(patch.object(release, "ROOT", self.root))
        self.enterContext(patch("sys.argv", ["release", "--ticket", "RIV-067",
                                             "--kind", "fix", "--title", "Test"]))
        self.git = self.enterContext(patch.object(release, "git", return_value=str(self.main / ".git")))
        self.enterContext(patch.object(release, "plan_release", return_value=release.ReleasePlan(
            version="1.0.0",
            section="",
            block="",
            old=self.old,
            new=dict.fromkeys(release.FILES, "after"),
            selected=[],
            review=release.ReviewState("feat/test", 1, "base123"),
            superseded_versions=(),
        )))
        self.enterContext(patch.object(release.tickets, "export"))

    def interpreter(self, root):
        import sys

        path = root / "apps/dashboard-api/.venv/bin/python"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(sys.executable)

    def suite(self, body):
        self.empty_dashboard()
        self.write_case(self.folder / "test_case.py", body)

    def empty_dashboard(self):
        self.folder.mkdir(parents=True)
        for name in release.release_safety.REQUIRED:
            if name.startswith("apps/"):
                (self.root / name).touch()

    def write_case(self, path, body):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "import unittest\nclass Case(unittest.TestCase):\n"
            "    def test_one(self): pass\n"
            f"    def test_two(self): {body}\n"
        )

    def refused(self, reason):
        with redirect_stderr(StringIO()) as errors:
            self.assertEqual(release.main(), 1)
        self.assertIn(reason, errors.getvalue())
        self.assertEqual({name: (self.root / name).read_text() for name in release.FILES}, self.old)
        self.assertFalse(any(c.args[0] in ("commit", "tag") for c in self.git.call_args_list))

    def test_absent(self):
        self.interpreter(self.root)
        self.refused("找不到登入安全測試目錄")

    def test_dry_run_still_checks(self):
        with patch("sys.argv", ["release", "--ticket", "RIV-067", "--kind", "fix",
                                "--title", "Test", "--dry-run"]):
            self.refused("找不到登入安全測試目錄")

    def test_no_python(self):
        self.suite("pass")
        self.refused("找不到可執行")

    def test_empty(self):
        self.interpreter(self.root)
        self.empty_dashboard()
        self.refused("沒有執行任何")

    def test_skip(self):
        self.interpreter(self.root)
        self.suite("self.skipTest('skip')")
        self.refused("略過")

    def test_failure(self):
        self.interpreter(self.root)
        self.suite("self.fail()")
        self.refused("測試失敗")

    def test_timeout(self):
        self.interpreter(self.root)
        self.suite("pass")
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("tests", 120)) as run:
            self.refused("超過 120 秒")
        self.assertEqual(run.call_args.kwargs["timeout"], 120)

    def test_interpreter_order(self):
        self.suite("pass")
        self.interpreter(self.main)
        release.release_safety.require_pass(self.root, self.git)
        self.git.assert_called_once_with("rev-parse", "--git-common-dir")
        self.git.reset_mock()
        self.interpreter(self.root)
        release.release_safety.require_pass(self.root, self.git)
        self.git.assert_not_called()

    def test_guard_failure(self):
        self.interpreter(self.root)
        self.suite("pass")
        self.write_case(self.guard, "self.fail()")
        self.refused("需求助理安全測試失敗")

    def test_guard_skip(self):
        self.interpreter(self.root)
        self.suite("pass")
        self.write_case(self.guard, "self.skipTest('skip')")
        self.refused("需求助理安全測試被略過")

    def test_missing_guard(self):
        self.interpreter(self.root)
        self.suite("pass")
        self.guard.unlink()
        self.refused("找不到需求助理安全測試檔案 platform/console/drafter_guard_test.py")


FAKE_GH_SCRIPT = """#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path

args = sys.argv[1:]
path = Path(__file__).with_name("fake.json")
data = json.loads(path.read_text())

if os.environ.get("FAKE_GH_FAIL") == "all":
    sys.exit(1)
if os.environ.get("FAKE_GH_FAIL") == "pr_list" and args[:2] == ["pr", "list"]:
    sys.exit(1)
if os.environ.get("FAKE_GH_FAIL") == "issue_write" and args[:1] == ["api"] and "--method" in args:
    sys.exit(1)
if os.environ.get("FAKE_GH_FAIL_ISSUE") and args[:1] == ["api"] and "--method" in args:
    if f"/{os.environ['FAKE_GH_FAIL_ISSUE']}" in args[3]:
        sys.exit(1)
if os.environ.get("FAKE_GH_BAD_JSON") == "pr_list" and args[:2] == ["pr", "list"]:
    print(json.dumps({"not": "a list"}))
    sys.exit(0)
if os.environ.get("FAKE_GH_BAD_JSON") == "comments" and args[:1] == ["api"] and args[1].endswith("/comments"):
    print(json.dumps([[{"body": 123, "created_at": "bad"}]]))
    sys.exit(0)

if args[:2] == ["issue", "list"]:
    if data.get("sleep_issue_list"):
        time.sleep(float(data["sleep_issue_list"]))
    print(json.dumps(data["issues"]))
elif args[:2] == ["label", "list"]:
    print(json.dumps([{"name": name} for name in data["labels"]]))
elif args[:2] == ["pr", "list"]:
    head = args[args.index("--head") + 1] if "--head" in args else None
    prs = [pr for pr in data["prs"] if (head is None or pr.get("head") == head) and pr.get("state") == "OPEN"]
    print(json.dumps([{"number": pr["number"]} for pr in prs]))
elif args[:2] == ["pr", "view"]:
    number = int(args[2])
    if args[-1] == "mergeCommit":
        print(json.dumps({"mergeCommit": {"oid": "merged-sha"}}))
    else:
        if data.get("sleep_pr_view"):
            time.sleep(float(data["sleep_pr_view"]))
        pr = next(item for item in data["prs"] if item["number"] == number)
        print(json.dumps({"state": pr["state"], "body": pr["body"], "headRefOid": pr["headRefOid"]}))
elif args[:2] == ["pr", "merge"]:
    data["merged"].append(args)
    path.write_text(json.dumps(data))
elif args[:1] == ["api"] and len(args) > 1 and args[1].endswith("/commits"):
    if data.get("sleep_pr_commits"):
        time.sleep(float(data["sleep_pr_commits"]))
    pr_num = args[1].rsplit("/pulls/", 1)[-1].split("/", 1)[0]
    commits = data.get("pr_commits_by_pr", {}).get(pr_num, data["pr_commits"])
    print(json.dumps([commits]))
elif args[:1] == ["api"] and len(args) > 1 and args[1].endswith("/comments") and "--method" not in args:
    if data.get("sleep_pr_comments"):
        time.sleep(float(data["sleep_pr_comments"]))
    print(json.dumps([data["pr_comments"]]))
else:
    data["writes"].append(args)
    if args[:2] == ["label", "create"]:
        data["labels"].append(args[2])
        path.write_text(json.dumps(data))
    else:
        fields = json.load(sys.stdin)
        suffix = args[3].split("repos/{owner}/{repo}/issues")[1]
        if "labels" in fields:
            fields["labels"] = [{"name": name} for name in fields["labels"]]
        row = next(item for item in data["issues"] if item["number"] == int(suffix.split("/")[1]))
        if suffix.endswith("/comments"):
            data["comments"].append(fields["body"])
        else:
            row.update(fields)
        path.write_text(json.dumps(data))
        print(json.dumps(row))
"""


class ReleaseReviewOrderTests(unittest.TestCase):
    def setUp(self):
        from scripts import check_version, pr_flow
        from scripts.tickets_test import issue

        self.pr_flow = pr_flow
        self.check_version = check_version
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.origin = self.temp / "origin.git"
        self.root = self.temp / "work"
        self.root.mkdir()
        self.run_git(self.temp, "init", "--bare", "-q", "-b", "main", str(self.origin))
        self.run_git(self.root, "init", "-q", "-b", "main")
        self.run_git(self.root, "config", "user.name", "Test")
        self.run_git(self.root, "config", "user.email", "test@example.org")
        self.run_git(self.root, "config", "commit.gpgSign", "false")
        self.run_git(self.root, "remote", "add", "origin", str(self.origin))

        (self.root / "docs/development").mkdir(parents=True)
        (self.root / "scripts").mkdir(parents=True)
        (self.root / "VERSION").write_text("0.31.0\n", encoding="utf-8")
        (self.root / "CHANGELOG.md").write_text(
            "# Changelog\n\n## Unreleased\n\n## 0.31.0 — Base — 2026-12-28\n\n- RIV-067 BASE: Base\n",
            encoding="utf-8",
        )
        (self.root / "docs/development/deliveries.md").write_text(
            '# Deliveries\n\n```json\n{"version": "0.31.0", "delivered_on": "2026-12-28", '
            '"verified_on": null, "work_ids": ["RIV-067"]}\n```\n',
            encoding="utf-8",
        )
        (self.root / "TODOS.md").write_text("# Snapshot\n", encoding="utf-8")
        (self.root / "scripts/feature.py").write_text("value = 1\n", encoding="utf-8")
        self.run_git(self.root, "add", ".")
        self.run_git(self.root, "commit", "-qm", "base")
        self.run_git(self.root, "tag", "-a", "v0.31.0", "-m", "0.31.0 — Base")
        self.run_git(self.root, "push", "-qu", "origin", "main", "--tags")

        self.run_git(self.root, "checkout", "-qb", "feat/riv-092")
        self.commit_sha = self.commit_file("scripts/feature.py", "value = 2\n",
                                           "RIV-092 work\n\nWritten by: claude (m)")

        self.binary = self.root / "fake-gh"
        self.binary.write_text(FAKE_GH_SCRIPT, encoding="utf-8")
        self.binary.chmod(0o755)
        self.db = self.root / "fake.json"
        self.save_db({
            "issues": [issue(137, "RIV-092 ORDER: Release order")],
            "labels": [],
            "comments": [],
            "writes": [],
            "merged": [],
            "prs": [{
                "number": 138,
                "head": "feat/riv-092",
                "state": "OPEN",
                "body": "Ticket: RIV-092, refs #137.\n\n## Who wrote it\nclaude (m)\n",
                "headRefOid": self.commit_sha,
            }],
            "pr_commits": [self.pr_commit_entry(self.commit_sha, "2026-12-29T01:00:00Z")],
            "pr_comments": [self.review_comment("codex", "2026-12-29T02:00:00Z")],
        })

        self.enterContext(patch.dict(os.environ, SK_GH_BIN=str(self.binary)))
        self.enterContext(patch.object(release, "ROOT", self.root))
        self.enterContext(patch.object(release.tickets, "ROOT", self.root))
        self.enterContext(patch.object(release.tickets, "LEDGER", self.root / "docs/development/deliveries.md"))
        self.enterContext(patch.object(self.check_version, "ROOT", self.root))
        self.enterContext(patch.object(self.pr_flow, "current_repo", return_value=self.pr_flow.RIVENDELL))
        self.safety = self.enterContext(patch.object(release.release_safety, "require_pass"))

    def run_git(self, cwd, *args):
        result = subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def commit_file(self, relative, content, message):
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        self.run_git(self.root, "add", relative)
        self.run_git(self.root, "commit", "-qm", message)
        return self.run_git(self.root, "rev-parse", "HEAD")

    def pr_commit_entry(self, sha, date_iso):
        message = self.run_git(self.root, "log", "-1", "--format=%B", sha)
        return {"sha": sha, "commit": {"message": message, "committer": {"date": date_iso}}}

    def review_comment(self, reviewer, created_at, verdict="pass"):
        items = "".join(f"- [pass] {item} — scripts/release.py:1\n" for item in sorted(self.pr_flow.REQUIRED))
        if verdict != "pass":
            items = items.replace("- [pass] scope", "- [fail] scope", 1)
        return {
            "body": f"Reviewer: {reviewer} (m)\n{items}Verdict: {verdict}",
            "created_at": created_at,
        }

    def load_db(self):
        return json.loads(self.db.read_text(encoding="utf-8"))

    def save_db(self, data):
        self.db.write_text(json.dumps(data), encoding="utf-8")

    def snapshot(self):
        files = {name: (self.root / name).read_bytes() for name in (*release.FILES, "TODOS.md")}
        tags = {}
        for tag in self.run_git(self.root, "tag", "--list").splitlines():
            if tag:
                tags[tag] = self.run_git(self.root, "rev-parse", f"{tag}^{{commit}}")
        commits = self.run_git(self.root, "rev-list", "--all").splitlines()
        db = self.load_db()
        return files, tags, commits, db["writes"], db["comments"]

    def run_release(self, *extra, env=None):
        argv = ["release", "--ticket", "RIV-092", "--kind", "feature", "--title", "Release order", *extra]
        stderr = StringIO()
        with patch("sys.argv", argv), patch.dict(os.environ, env or {}), redirect_stderr(stderr):
            code = release.main()
        return code, stderr.getvalue()

    def assert_refused(self, expected_code, expected_parts, *extra, env=None):
        before = self.snapshot()
        code, stderr = self.run_release(*extra, env=env)
        self.assertEqual(code, expected_code, stderr)
        for part in expected_parts:
            self.assertIn(part, stderr)
        self.assertEqual(self.snapshot(), before)

    def test_missing_review_refuses_before_safety_and_writes(self):
        data = self.load_db()
        data["pr_comments"] = []
        self.save_db(data)
        self.assert_refused(1, ["RIV-092", "codex", "gemini", "qwen"])
        self.safety.assert_not_called()
        self.assert_refused(1, ["RIV-092", "codex"], "--dry-run")
        self.safety.assert_not_called()

    def test_two_writers_one_review_refuses_and_names_missing_reviewers(self):
        sha = self.commit_file("scripts/feature.py", "value = 3\n",
                               "RIV-092 part two\n\nWritten by: gemini (m)\nChanged in review by: codex (m)")
        data = self.load_db()
        data["prs"][0]["body"] = "Ticket: RIV-092, refs #137.\n\n## Who wrote it\ngemini (m), codex (m)\n"
        data["prs"][0]["headRefOid"] = sha
        data["pr_commits"] = [self.pr_commit_entry(sha, "2026-12-29T01:00:00Z")]
        data["pr_comments"] = [self.review_comment("codex", "2026-12-29T02:00:00Z")]
        self.save_db(data)
        self.assert_refused(1, ["RIV-092", "已有：codex", "claude", "gemini", "qwen"])
        self.safety.assert_not_called()

    def test_review_changes_needed_refuses(self):
        data = self.load_db()
        data["pr_comments"] = [self.review_comment("codex", "2026-12-29T02:00:00Z", verdict="changes needed")]
        self.save_db(data)
        self.assert_refused(1, ["RIV-092", "codex", "審查要求修改"])
        self.safety.assert_not_called()

    def test_stale_review_refuses(self):
        data = self.load_db()
        data["pr_comments"] = [self.review_comment("codex", "2026-12-29T01:00:00Z")]
        self.save_db(data)
        self.assert_refused(1, ["RIV-092", "codex", "審查已過期"])
        self.safety.assert_not_called()

    def test_github_unreadable_refuses_with_exit_2(self):
        self.assert_refused(2, ["RIV-092"], env={"FAKE_GH_FAIL": "pr_list"})
        self.assert_refused(2, ["RIV-092"], env={"FAKE_GH_BAD_JSON": "pr_list"})
        self.assert_refused(2, ["RIV-092"], env={"FAKE_GH_BAD_JSON": "comments"})
        self.safety.assert_not_called()

    def test_no_open_pull_request_refuses(self):
        data = self.load_db()
        data["prs"] = []
        self.save_db(data)
        self.assert_refused(1, ["RIV-092", "沒有開啟中的 PR"])
        self.safety.assert_not_called()

    def test_passing_reviews_allow_release_and_merge(self):
        from types import SimpleNamespace

        code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)
        self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8"), "0.32.0\n")
        self.assertIn("v0.32.0", self.run_git(self.root, "tag", "--list").splitlines())
        errors, _ = self.check_version.check(since_tag=True)
        self.assertEqual(errors, [])

        release_sha = self.run_git(self.root, "rev-parse", "v0.32.0^{commit}")
        head_sha = self.run_git(self.root, "rev-parse", "HEAD")
        data = self.load_db()
        data["prs"][0]["headRefOid"] = head_sha
        data["pr_commits"].append(self.pr_commit_entry(release_sha, "2026-12-29T03:00:00Z"))
        if head_sha != release_sha:
            data["pr_commits"].append(self.pr_commit_entry(head_sha, "2026-12-29T03:01:00Z"))
        self.save_db(data)

        from contextlib import chdir
        with chdir(self.root), patch("builtins.print"):
            self.pr_flow.merge(SimpleNamespace(ticket=["RIV-092"], pr=138, dry_run=False))
        self.assertEqual(len(self.load_db()["merged"]), 1)

    def test_unmerged_ticket_with_product_change_gets_superseding_version(self):
        code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)
        old_tag_commit = self.run_git(self.root, "rev-parse", "v0.32.0^{commit}")

        fix_sha = self.commit_file("scripts/feature.py", "value = 4\n",
                                   "RIV-092 fix after review\n\nWritten by: claude (m)")
        data = self.load_db()
        data["prs"][0]["headRefOid"] = fix_sha
        data["pr_commits"].append(self.pr_commit_entry(fix_sha, "2026-12-29T04:00:00Z"))
        data["pr_comments"].append(self.review_comment("codex", "2026-12-29T05:00:00Z"))
        self.save_db(data)

        code, stderr = self.run_release("--kind", "fix", "--title", "Release order fix")
        self.assertEqual(code, 0, stderr)
        self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8"), "0.32.1\n")
        self.assertEqual(self.run_git(self.root, "rev-parse", "v0.32.0^{commit}"), old_tag_commit)
        self.assertIn("v0.32.1", self.run_git(self.root, "tag", "--list").splitlines())

        changelog = (self.root / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("## 0.32.1 — Release order fix", changelog)
        self.assertIn("## 0.32.0 — Release order", changelog)
        self.assertIn("此版本未上線，由 0.32.1 取代。", changelog)

        deliveries_text = (self.root / "docs/development/deliveries.md").read_text(encoding="utf-8")
        records = [json.loads(match[1]) for match in release.tickets.BLOCK.finditer(deliveries_text)]
        old_record = next(rec for rec in records if rec.get("version") == "0.32.0")
        new_record = next(rec for rec in records if rec.get("version") == "0.32.1")
        self.assertIs(old_record.get("not_shipped"), True)
        self.assertEqual(new_record["release"].get("supersedes"), "0.32.0")
        self.assertNotIn("not_shipped", new_record)

        issue_body = self.load_db()["issues"][0]["body"]
        self.assertIn("version: 0.32.1", issue_body)
        errors, _ = self.check_version.check(since_tag=True)
        self.assertEqual(errors, [])

        rows = release.tickets.read_tickets()
        release.tickets.review_ages(rows)
        self.assertIsNotNone(rows[0]["age_days"])
        rows[0]["status"] = "done"
        rows[0]["closedAt"] = "2026-12-30T01:00:00Z"
        with patch("builtins.print"):
            release.tickets.sync_accepted(rows)
        synced = [json.loads(match[1]) for match in release.tickets.BLOCK.finditer(
            (self.root / "docs/development/deliveries.md").read_text(encoding="utf-8")
        )]
        self.assertIsNone(next(rec for rec in synced if rec.get("version") == "0.32.0")["verified_on"])
        self.assertIsNotNone(next(rec for rec in synced if rec.get("version") == "0.32.1")["verified_on"])

    def test_old_version_in_origin_main_refuses(self):
        code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)
        self.run_git(self.root, "push", "-q", "origin", "feat/riv-092:main")

        fix_sha = self.commit_file("scripts/feature.py", "value = 5\n",
                                   "RIV-092 late change\n\nWritten by: claude (m)")
        data = self.load_db()
        data["prs"][0]["headRefOid"] = fix_sha
        data["pr_commits"].append(self.pr_commit_entry(fix_sha, "2026-12-29T04:00:00Z"))
        data["pr_comments"].append(self.review_comment("codex", "2026-12-29T05:00:00Z"))
        self.save_db(data)

        self.assert_refused(1, ["RIV-092", "已合併至 main"], "--kind", "fix", "--title", "Should refuse")

    def test_no_product_change_after_old_tag_refuses(self):
        code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)
        release_sha = self.run_git(self.root, "rev-parse", "v0.32.0^{commit}")
        head_sha = self.run_git(self.root, "rev-parse", "HEAD")
        data = self.load_db()
        data["prs"][0]["headRefOid"] = head_sha
        data["pr_commits"].append(self.pr_commit_entry(release_sha, "2026-12-29T03:00:00Z"))
        if head_sha != release_sha:
            data["pr_commits"].append(self.pr_commit_entry(head_sha, "2026-12-29T03:01:00Z"))
        self.save_db(data)
        self.assert_refused(1, ["RIV-092", "沒有產品程式碼變更"], "--kind", "fix", "--title", "No change")

        doc_sha = self.commit_file("docs/notes.md", "doc only\n",
                                   "RIV-092 docs only\n\nWritten by: claude (m)")
        data = self.load_db()
        data["prs"][0]["headRefOid"] = doc_sha
        data["pr_commits"].append(self.pr_commit_entry(doc_sha, "2026-12-29T04:00:00Z"))
        data["pr_comments"].append(self.review_comment("codex", "2026-12-29T05:00:00Z"))
        self.save_db(data)
        self.assert_refused(1, ["RIV-092", "沒有產品程式碼變更"], "--kind", "fix", "--title", "Doc only")

    def test_failed_fetch_refuses_supersede(self):
        code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)
        fix_sha = self.commit_file("scripts/feature.py", "value = 6\n",
                                   "RIV-092 fix\n\nWritten by: claude (m)")
        data = self.load_db()
        data["prs"][0]["headRefOid"] = fix_sha
        data["pr_commits"].append(self.pr_commit_entry(fix_sha, "2026-12-29T04:00:00Z"))
        data["pr_comments"].append(self.review_comment("codex", "2026-12-29T05:00:00Z"))
        self.save_db(data)
        self.run_git(self.root, "remote", "set-url", "origin", str(self.temp / "missing.git"))
        self.assert_refused(1, ["RIV-092", "無法同步 origin/main"], "--kind", "fix", "--title", "Offline")

    def test_check_version_validates_not_shipped_and_supersedes(self):
        (self.root / "VERSION").write_text("0.32.0\n", encoding="utf-8")
        (self.root / "CHANGELOG.md").write_text(
            "# Changelog\n\n## Unreleased\n\n## 0.32.0 — Unshipped — 2026-12-29\n",
            encoding="utf-8",
        )
        (self.root / "docs/development/deliveries.md").write_text(
            '```json\n{"version": "0.32.0", "not_shipped": true, "work_ids": ["RIV-092"]}\n```\n',
            encoding="utf-8",
        )
        errors, _ = self.check_version.check()
        self.assertTrue(any("deliveries.md needs version 0.32.0" in err for err in errors))

    def test_unpushed_local_commit_refuses(self):
        self.commit_file("scripts/feature.py", "value = 3\n",
                         "RIV-092 unpushed local work\n\nWritten by: claude (m)")
        expected = ["RIV-092", "請先推送或更新分支", "push or update the branch first"]
        self.assert_refused(1, expected)
        self.safety.assert_not_called()
        self.assert_refused(1, expected, "--dry-run")
        self.safety.assert_not_called()

    def test_branch_behind_pull_request_refuses(self):
        remote_sha = self.commit_file("scripts/feature.py", "value = 3\n",
                                      "RIV-092 remote work\n\nWritten by: claude (m)")
        self.run_git(self.root, "push", "-q", "origin", "feat/riv-092")
        data = self.load_db()
        data["prs"][0]["headRefOid"] = remote_sha
        data["pr_commits"].append(self.pr_commit_entry(remote_sha, "2026-12-29T03:00:00Z"))
        data["pr_comments"].append(self.review_comment("codex", "2026-12-29T04:00:00Z"))
        self.save_db(data)
        self.run_git(self.root, "reset", "--hard", "-q", self.commit_sha)
        expected = ["RIV-092", "請先推送或更新分支", "push or update the branch first"]
        self.assert_refused(1, expected)
        self.safety.assert_not_called()
        self.assert_refused(1, expected, "--dry-run")
        self.safety.assert_not_called()

    def test_uncommitted_product_file_refuses(self):
        target = self.root / "scripts/feature.py"
        target.write_text("value = 99\n", encoding="utf-8")
        self.assert_refused(1, ["RIV-092", "scripts/feature.py"])
        self.safety.assert_not_called()
        self.assert_refused(1, ["RIV-092", "scripts/feature.py"], "--dry-run")
        self.safety.assert_not_called()
        self.assertEqual(target.read_text(encoding="utf-8"), "value = 99\n")

        self.run_git(self.root, "add", "scripts/feature.py")
        self.assert_refused(1, ["RIV-092", "scripts/feature.py"])
        self.safety.assert_not_called()
        self.assert_refused(1, ["RIV-092", "scripts/feature.py"], "--dry-run")
        self.safety.assert_not_called()
        self.assertEqual(target.read_text(encoding="utf-8"), "value = 99\n")

    def test_matching_head_and_clean_product_files_allow_release(self):
        (self.root / "TODOS.md").write_text("# Snapshot\nlocal note\n", encoding="utf-8")
        before = self.snapshot()
        with patch("builtins.print"):
            code, stderr = self.run_release("--dry-run")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.snapshot(), before)

        self.run_git(self.root, "checkout", "--", "TODOS.md")
        with patch("builtins.print"):
            code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)
        self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8"), "0.32.0\n")
        self.assertIn("v0.32.0", self.run_git(self.root, "tag", "--list").splitlines())

    def prepare_supersede_candidate(self):
        with patch("builtins.print"):
            code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)
        fix_sha = self.commit_file("scripts/feature.py", "value = 5\n",
                                   "RIV-092 follow-up\n\nWritten by: claude (m)")
        data = self.load_db()
        data["prs"][0]["headRefOid"] = fix_sha
        data["pr_commits"].append(self.pr_commit_entry(fix_sha, "2026-12-29T04:00:00Z"))
        data["pr_comments"].append(self.review_comment("codex", "2026-12-29T05:00:00Z"))
        self.save_db(data)
        return fix_sha

    def push_origin_main_files(self, updates=None, remove=()):
        clone = self.temp / f"origin-main-{len(list(self.temp.glob('origin-main-*')))}"
        self.run_git(self.temp, "clone", "-q", "-b", "main", str(self.origin), str(clone))
        self.run_git(clone, "config", "user.name", "Test")
        self.run_git(clone, "config", "user.email", "test@example.org")
        self.run_git(clone, "config", "commit.gpgSign", "false")
        for rel_path, content in (updates or {}).items():
            target = clone / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                target.write_bytes(content)
            else:
                target.write_text(content, encoding="utf-8")
        for rel_path in remove:
            target = clone / rel_path
            if target.exists():
                target.unlink()
        self.run_git(clone, "add", "-A")
        self.run_git(clone, "commit", "-qm", "squash merge to main")
        self.run_git(clone, "push", "-q", "origin", "main")
        self.run_git(self.root, "fetch", "-q", "origin", "main")
        ancestry = subprocess.run(
            ["git", "merge-base", "--is-ancestor", "v0.32.0^{commit}", "origin/main"],
            cwd=self.root, text=True, capture_output=True,
        )
        self.assertEqual(ancestry.returncode, 1)

    def test_squash_merge_deliveries_sign_alone_refuses_supersede(self):
        self.prepare_supersede_candidate()
        self.push_origin_main_files({
            "VERSION": "0.33.0\n",
            "CHANGELOG.md": (
                "# Changelog\n\n## Unreleased\n\n## 0.33.0 — Later — 2026-12-30\n\n- RIV-099 LATER: Later\n"
            ),
            "docs/development/deliveries.md": (
                '# Deliveries\n\n```json\n{"version": "0.32.0", "delivered_on": "2026-12-29", '
                '"verified_on": null, "work_ids": ["RIV-092"]}\n```\n'
            ),
        })
        self.assert_refused(
            1, ["RIV-092", "0.32.0", "origin/main", "docs/development/deliveries.md"],
            "--kind", "fix", "--title", "Squash deliveries",
        )

    def test_squash_merge_changelog_sign_alone_refuses_supersede(self):
        self.prepare_supersede_candidate()
        self.push_origin_main_files({
            "VERSION": "0.33.0\n",
            "CHANGELOG.md": (
                "# Changelog\n\n## Unreleased\n\n## 0.32.0 — Release order — 2026-12-29\n\n"
                "- RIV-092 ORDER: Release order\n"
            ),
            "docs/development/deliveries.md": (
                '# Deliveries\n\n```json\n{"version": "0.31.0", "delivered_on": "2026-12-28", '
                '"verified_on": null, "work_ids": ["RIV-067"]}\n```\n'
            ),
        })
        self.assert_refused(
            1, ["RIV-092", "0.32.0", "origin/main", "CHANGELOG.md"],
            "--kind", "fix", "--title", "Squash changelog",
        )

    def test_squash_merge_version_sign_alone_refuses_supersede(self):
        self.prepare_supersede_candidate()
        self.push_origin_main_files({
            "VERSION": "0.32.0\n",
            "CHANGELOG.md": (
                "# Changelog\n\n## Unreleased\n\n## 0.31.0 — Base — 2026-12-28\n\n- RIV-067 BASE: Base\n"
            ),
            "docs/development/deliveries.md": (
                '# Deliveries\n\n```json\n{"version": "0.31.0", "delivered_on": "2026-12-28", '
                '"verified_on": null, "work_ids": ["RIV-067"]}\n```\n'
            ),
        })
        self.assert_refused(
            1, ["RIV-092", "0.32.0", "origin/main", "VERSION"],
            "--kind", "fix", "--title", "Squash version",
        )

    def test_origin_main_unreadable_deliveries_refuses_supersede(self):
        self.prepare_supersede_candidate()
        self.push_origin_main_files(remove=("docs/development/deliveries.md",))
        self.assert_refused(
            1, ["RIV-092", "origin/main", "docs/development/deliveries.md"],
            "--kind", "fix", "--title", "Missing deliveries",
        )
        self.push_origin_main_files({"docs/development/deliveries.md": "```json\n{not valid json\n```\n"})
        self.assert_refused(
            1, ["RIV-092", "origin/main", "docs/development/deliveries.md"],
            "--kind", "fix", "--title", "Corrupt deliveries",
        )

    def test_commit_during_safety_tests_refuses_with_nothing_written(self):
        after_safety = {}

        def mutate_head(_root, _git):
            self.commit_file("scripts/feature.py", "value = 9\n",
                             "RIV-092 sneak commit\n\nWritten by: claude (m)")
            after_safety["snapshot"] = self.snapshot()

        self.safety.side_effect = mutate_head
        code, stderr = self.run_release()
        self.assertEqual(code, 1, stderr)
        self.assertIn("RIV-092", stderr)
        self.assertIn(self.commit_sha[:7], stderr)
        self.assertEqual(self.snapshot(), after_safety["snapshot"])
        self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8"), "0.31.0\n")
        self.assertNotIn("v0.32.0", self.run_git(self.root, "tag", "--list").splitlines())

    def test_product_file_changed_during_safety_tests_refuses_with_nothing_written(self):
        after_safety = {}
        target = self.root / "scripts/feature.py"

        def mutate_product(_root, _git):
            target.write_text("value = 99\n", encoding="utf-8")
            after_safety["snapshot"] = self.snapshot()

        self.safety.side_effect = mutate_product
        code, stderr = self.run_release()
        self.assertEqual(code, 1, stderr)
        self.assertIn("RIV-092", stderr)
        self.assertIn("scripts/feature.py", stderr)
        self.assertEqual(self.snapshot(), after_safety["snapshot"])
        self.assertEqual(target.read_text(encoding="utf-8"), "value = 99\n")

    def test_release_file_changed_during_safety_tests_refuses_with_nothing_written(self):
        for name in release.FILES:
            with self.subTest(file=name):
                original = (self.root / name).read_text(encoding="utf-8")
                after_safety = {}

                def mutate_release(_root, _git, target=name, base=original):
                    (self.root / target).write_text(base + "\n# changed during safety\n", encoding="utf-8")
                    after_safety["snapshot"] = self.snapshot()

                self.safety.side_effect = mutate_release
                code, stderr = self.run_release()
                self.assertEqual(code, 1, stderr)
                self.assertIn("RIV-092", stderr)
                self.assertIn(name, stderr)
                self.assertEqual(self.snapshot(), after_safety["snapshot"])
                (self.root / name).write_text(original, encoding="utf-8")

    def test_pr_head_changed_during_safety_tests_refuses_with_nothing_written(self):
        after_safety = {}
        new_head = "deadbeef" * 5

        def mutate_pr(_root, _git):
            data = self.load_db()
            data["prs"][0]["headRefOid"] = new_head
            data["pr_commits"].append({
                "sha": new_head,
                "commit": {
                    "message": "RIV-092 remote work\n\nWritten by: claude (m)",
                    "committer": {"date": "2026-12-29T03:00:00Z"},
                },
            })
            data["pr_comments"].append(self.review_comment("codex", "2026-12-29T04:00:00Z"))
            self.save_db(data)
            after_safety["snapshot"] = self.snapshot()

        self.safety.side_effect = mutate_pr
        code, stderr = self.run_release()
        self.assertEqual(code, 1, stderr)
        self.assertIn("RIV-092", stderr)
        self.assertIn(new_head[:7], stderr)
        self.assertEqual(self.snapshot(), after_safety["snapshot"])

    def test_changes_requested_during_safety_tests_refuses_with_nothing_written(self):
        after_safety = {}

        def mutate_reviews(_root, _git):
            data = self.load_db()
            data["pr_comments"].append(
                self.review_comment("gemini", "2026-12-29T03:00:00Z", verdict="changes needed")
            )
            self.save_db(data)
            after_safety["snapshot"] = self.snapshot()

        self.safety.side_effect = mutate_reviews
        code, stderr = self.run_release()
        self.assertEqual(code, 1, stderr)
        self.assertIn("RIV-092", stderr)
        self.assertIn("gemini", stderr)
        self.assertIn("審查要求修改", stderr)
        self.assertEqual(self.snapshot(), after_safety["snapshot"])

    def test_review_comment_deleted_during_safety_tests_refuses_with_nothing_written(self):
        after_safety = {}

        def mutate_reviews(_root, _git):
            data = self.load_db()
            data["pr_comments"] = []
            self.save_db(data)
            after_safety["snapshot"] = self.snapshot()

        self.safety.side_effect = mutate_reviews
        code, stderr = self.run_release()
        self.assertEqual(code, 1, stderr)
        self.assertIn("RIV-092", stderr)
        self.assertIn("缺少交叉審查", stderr)
        self.assertEqual(self.snapshot(), after_safety["snapshot"])

    def test_pr_closed_during_safety_tests_refuses_with_nothing_written(self):
        after_safety = {}

        def mutate_pr(_root, _git):
            data = self.load_db()
            data["prs"][0]["state"] = "CLOSED"
            self.save_db(data)
            after_safety["snapshot"] = self.snapshot()

        self.safety.side_effect = mutate_pr
        code, stderr = self.run_release()
        self.assertEqual(code, 1, stderr)
        self.assertIn("RIV-092", stderr)
        self.assertIn("PR 未開啟", stderr)
        self.assertEqual(self.snapshot(), after_safety["snapshot"])

    def test_passing_reviews_during_safety_tests_allow_release(self):
        def add_passing_review(_root, _git):
            data = self.load_db()
            data["pr_comments"].append(self.review_comment("gemini", "2026-12-29T03:00:00Z"))
            self.save_db(data)

        self.safety.side_effect = add_passing_review
        code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)
        self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8"), "0.32.0\n")
        self.assertIn("v0.32.0", self.run_git(self.root, "tag", "--list").splitlines())

    def test_head_changed_during_second_review_check_refuses_with_nothing_written(self):
        from scripts import pr_flow_branch

        real_require_reviews = pr_flow_branch.require_reviews
        state = {"calls": 0}

        def racing_require_reviews(*args, **kwargs):
            state["calls"] += 1
            pr_head = real_require_reviews(*args, **kwargs)
            if state["calls"] == 2:
                self.commit_file("docs/late.md", "late\n", "late commit")
                state["snapshot"] = self.snapshot()
            return pr_head

        with patch.object(pr_flow_branch, "require_reviews", side_effect=racing_require_reviews):
            code, stderr = self.run_release()
        self.assertEqual(state["calls"], 2)
        self.assertEqual(code, 1, stderr)
        self.assertIn("RIV-092", stderr)
        self.assertIn(self.commit_sha[:7], stderr)
        self.assertEqual(self.snapshot(), state["snapshot"])
        self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8"), "0.31.0\n")
        self.assertNotIn("v0.32.0", self.run_git(self.root, "tag", "--list").splitlines())

    def test_release_file_changed_during_second_review_check_refuses_and_keeps_edit(self):
        from scripts import pr_flow_branch

        real_require_reviews = pr_flow_branch.require_reviews
        for name in release.FILES:
            with self.subTest(file=name):
                self.setUp()
                original = (self.root / name).read_text(encoding="utf-8")
                edited = original + "\n# changed during second review check\n"
                state = {"calls": 0}

                def racing_require_reviews(*args, target=name, content=edited, box=state, **kwargs):
                    box["calls"] += 1
                    pr_head = real_require_reviews(*args, **kwargs)
                    if box["calls"] == 2:
                        (self.root / target).write_text(content, encoding="utf-8")
                        box["snapshot"] = self.snapshot()
                    return pr_head

                with patch.object(pr_flow_branch, "require_reviews", side_effect=racing_require_reviews):
                    code, stderr = self.run_release()
                self.assertEqual(state["calls"], 2)
                self.assertEqual(code, 1, stderr)
                self.assertIn("RIV-092", stderr)
                self.assertIn(name, stderr)
                self.assertEqual(self.snapshot(), state["snapshot"])
                self.assertEqual((self.root / name).read_text(encoding="utf-8"), edited)
                self.assertNotIn("v0.32.0", self.run_git(self.root, "tag", "--list").splitlines())

    def test_product_file_changed_during_second_review_check_refuses_and_keeps_edit(self):
        from scripts import pr_flow_branch

        real_require_reviews = pr_flow_branch.require_reviews
        target = self.root / "scripts/feature.py"
        state = {"calls": 0}

        def racing_require_reviews(*args, **kwargs):
            state["calls"] += 1
            pr_head = real_require_reviews(*args, **kwargs)
            if state["calls"] == 2:
                target.write_text("value = 99\n", encoding="utf-8")
                state["snapshot"] = self.snapshot()
            return pr_head

        with patch.object(pr_flow_branch, "require_reviews", side_effect=racing_require_reviews):
            code, stderr = self.run_release()
        self.assertEqual(state["calls"], 2)
        self.assertEqual(code, 1, stderr)
        self.assertIn("RIV-092", stderr)
        self.assertIn("scripts/feature.py", stderr)
        self.assertEqual(self.snapshot(), state["snapshot"])
        self.assertEqual(target.read_text(encoding="utf-8"), "value = 99\n")
        self.assertNotIn("v0.32.0", self.run_git(self.root, "tag", "--list").splitlines())

    def test_new_commit_during_second_review_check_refuses_and_keeps_commit(self):
        from scripts import pr_flow_branch

        real_require_reviews = pr_flow_branch.require_reviews
        state = {"calls": 0}

        def racing_require_reviews(*args, **kwargs):
            state["calls"] += 1
            pr_head = real_require_reviews(*args, **kwargs)
            if state["calls"] == 2:
                state["late"] = self.commit_file("docs/late.md", "late\n", "late commit")
                state["snapshot"] = self.snapshot()
            return pr_head

        with patch.object(pr_flow_branch, "require_reviews", side_effect=racing_require_reviews):
            code, stderr = self.run_release()
        self.assertEqual(state["calls"], 2)
        self.assertEqual(code, 1, stderr)
        self.assertIn("RIV-092", stderr)
        self.assertIn(self.commit_sha[:7], stderr)
        self.assertEqual(self.snapshot(), state["snapshot"])
        self.assertEqual(self.run_git(self.root, "rev-parse", "HEAD"), state["late"])
        self.assertEqual((self.root / "docs/late.md").read_text(encoding="utf-8"), "late\n")
        self.assertNotIn("v0.32.0", self.run_git(self.root, "tag", "--list").splitlines())

    def assert_no_temp_files(self):
        for folder in (self.root, self.root / "docs/development"):
            leftovers = [entry.name for entry in folder.iterdir() if ".release-" in entry.name or entry.name.endswith(".tmp")]
            self.assertEqual(leftovers, [], f"Leftover temp files in {folder}: {leftovers}")
        untracked = self.run_git(self.root, "ls-files", "--others", "--exclude-standard").splitlines()
        temp_untracked = [entry for entry in untracked if ".release-" in entry or entry.endswith(".tmp")]
        self.assertEqual(temp_untracked, [], f"Untracked temp files: {temp_untracked}")

    @staticmethod
    def is_release_payload(target_name, data):
        if target_name == "VERSION":
            return data == "0.32.0\n"
        if target_name == "CHANGELOG.md":
            return data.startswith("# Changelog") and "## 0.32.0" in data
        if target_name == "docs/development/deliveries.md":
            return data.startswith("# Deliveries") and '"version": "0.32.0"' in data
        return False

    @staticmethod
    def write_direct(real_open, target, content):
        with real_open(target, "w", encoding="utf-8") as handle:
            handle.write(content)

    @staticmethod
    def wrap_io_open_for_writes(real_open, on_write):
        class WriteProxy:
            def __init__(self, inner):
                self._inner = inner

            def write(self, data):
                return on_write(self._inner, data)

            def __enter__(self):
                self._inner.__enter__()
                return self

            def __exit__(self, exc_type, exc, tb):
                return self._inner.__exit__(exc_type, exc, tb)

            def __getattr__(self, name):
                return getattr(self._inner, name)

        def patched_open(file, mode="r", *args, **kwargs):
            handle = real_open(file, mode, *args, **kwargs)
            if isinstance(mode, str) and "w" in mode:
                return WriteProxy(handle)
            return handle

        return patched_open

    def test_failed_second_write_restores_only_written_file_and_keeps_other_edit(self):
        real_replace = os.replace
        first = self.root / release.FILES[0]
        second = self.root / release.FILES[1]
        third = self.root / release.FILES[2]
        first_original = first.read_text(encoding="utf-8")
        second_original = second.read_text(encoding="utf-8")
        third_edited = third.read_text(encoding="utf-8") + "\n<!-- edited by another process -->\n"
        failed = {"done": False}

        def failing_replace(src, dst, *args, **kwargs):
            if Path(dst) == second and not failed["done"]:
                failed["done"] = True
                third.write_text(third_edited, encoding="utf-8")
                raise OSError("simulated disk full")
            return real_replace(src, dst, *args, **kwargs)

        with patch.object(os, "replace", failing_replace):
            code, stderr = self.run_release()
        self.assertEqual(code, 1, stderr)
        self.assertIn("docs/development/deliveries.md", stderr)
        self.assertEqual(first.read_text(encoding="utf-8"), first_original)
        self.assertEqual(second.read_text(encoding="utf-8"), second_original)
        self.assertEqual(third.read_text(encoding="utf-8"), third_edited)
        self.assertEqual(self.run_git(self.root, "rev-parse", "HEAD"), self.commit_sha)
        self.assertNotIn("v0.32.0", self.run_git(self.root, "tag", "--list").splitlines())
        self.assert_no_temp_files()

    def test_failed_write_keeps_concurrent_edits_in_written_and_partial_files(self):
        real_open = io.open
        first = self.root / release.FILES[0]
        second = self.root / release.FILES[1]
        third = self.root / release.FILES[2]
        second_original = second.read_text(encoding="utf-8")
        first_edited = "9.9.9\n"
        second_partial = "# partial write\n"
        third_edited = third.read_text(encoding="utf-8") + "\n<!-- concurrent third edit -->\n"
        failed = {"done": False}

        def on_write(inner, data):
            if self.is_release_payload("CHANGELOG.md", data) and not failed["done"]:
                failed["done"] = True
                inner.write(second_partial)
                inner.flush()
                self.write_direct(real_open, first, first_edited)
                self.write_direct(real_open, third, third_edited)
                raise OSError("simulated short write")
            return inner.write(data)

        with patch("io.open", self.wrap_io_open_for_writes(real_open, on_write)):
            code, stderr = self.run_release()
        self.assertEqual(code, 1, stderr)
        self.assertEqual(first.read_text(encoding="utf-8"), first_edited)
        self.assertEqual(second.read_text(encoding="utf-8"), second_original)
        self.assertEqual(third.read_text(encoding="utf-8"), third_edited)
        self.assert_no_temp_files()

    def test_commit_between_last_check_and_release_commit_refuses(self):
        before_tags = self.run_git(self.root, "tag", "--list").splitlines()
        real_git = release.git
        injected = {}

        def racing_git(op, *args):
            if op == "commit" and not injected:
                injected["sneak"] = self.commit_file("docs/sneak.md", "sneak\n", "sneak commit")
            return real_git(op, *args)

        with patch.object(release, "git", side_effect=racing_git):
            code, stderr = self.run_release()
        self.assertEqual(code, 1, stderr)
        release_sha = self.run_git(self.root, "rev-parse", "HEAD")
        self.assertNotEqual(release_sha, injected["sneak"])
        parents = self.run_git(self.root, "rev-list", "--parents", "-n", "1", release_sha).split()[1:]
        self.assertEqual(parents, [injected["sneak"]])
        self.assertIn("RIV-092", stderr)
        self.assertIn(release_sha, stderr)
        self.assertIn(self.commit_sha[:7], stderr)
        self.assertEqual(self.run_git(self.root, "tag", "--list").splitlines(), before_tags)
        db = self.load_db()
        self.assertEqual(db["writes"], [])
        self.assertEqual(db["comments"], [])
        self.assertEqual((self.root / "TODOS.md").read_text(encoding="utf-8"), "# Snapshot\n")

    def test_second_commit_after_release_commit_before_tag_tags_release_commit(self):
        for stage in ("after_commit", "before_tag"):
            with self.subTest(stage=stage):
                self.setUp()
                real_git = release.git
                state = {}

                def racing_git(op, *args):
                    if stage == "before_tag" and op == "tag" and "extra" not in state:
                        state["release"] = self.run_git(self.root, "rev-parse", "HEAD")
                        state["extra"] = self.commit_file("docs/after.md", "after\n", "second commit")
                    result = real_git(op, *args)
                    if stage == "after_commit" and op == "commit" and "extra" not in state:
                        state["release"] = self.run_git(self.root, "rev-parse", "HEAD")
                        state["extra"] = self.commit_file("docs/after.md", "after\n", "second commit")
                    return result

                with patch.object(release, "git", side_effect=racing_git), patch("builtins.print"):
                    code, stderr = self.run_release()
                self.assertEqual(code, 0, stderr)
                tagged_sha = self.run_git(self.root, "rev-parse", "v0.32.0^{commit}")
                self.assertEqual(tagged_sha, state["release"])
                self.assertNotEqual(tagged_sha, state["extra"])
                parents = self.run_git(self.root, "rev-list", "--parents", "-n", "1", tagged_sha).split()[1:]
                self.assertEqual(parents, [self.commit_sha])
                release_short = self.run_git(self.root, "rev-parse", "--short", tagged_sha)
                extra_short = self.run_git(self.root, "rev-parse", "--short", state["extra"])
                db = self.load_db()
                self.assertEqual(len(db["comments"]), 1)
                self.assertIn(f"released in 0.32.0 ({release_short})", db["comments"][0])
                self.assertNotIn(extra_short, db["comments"][0])
                self.assertIn("version: 0.32.0", db["issues"][0]["body"])

    def review_comment_for(self, reviewer, created_at, ticket_id=None, verdict="pass"):
        comment = self.review_comment(reviewer, created_at, verdict=verdict)
        if ticket_id:
            first, _, rest = comment["body"].partition("\n")
            comment["body"] = f"{first}\nTicket: {ticket_id}\n{rest}"
        return comment

    def commit_deliveries(self, content, ticket_ids=("RIV-092",), timestamp="2026-12-29T06:00:00Z"):
        prefix = " ".join(ticket_ids)
        sha = self.commit_file(
            "docs/development/deliveries.md",
            content,
            f"{prefix} update ledger\n\nWritten by: claude (m)",
        )
        data = self.load_db()
        data["prs"][0]["headRefOid"] = sha
        data["pr_commits"].append(self.pr_commit_entry(sha, timestamp))
        if len(ticket_ids) > 1:
            for tid in ticket_ids:
                data["pr_comments"].append(self.review_comment_for("codex", "2026-12-29T07:00:00Z", ticket_id=tid))
        else:
            data["pr_comments"].append(self.review_comment("codex", "2026-12-29T07:00:00Z"))
        self.save_db(data)
        return sha

    def setup_two_ticket_pr(self, *, second_issue_version="-", second_issue_status=None):
        from scripts.tickets_test import issue

        second = issue(139, "RIV-093 EXTRA: Second ticket")
        if second_issue_version != "-":
            second["body"] = second["body"].replace("version: -", f"version: {second_issue_version}")
        if second_issue_status:
            second["labels"].append({"name": f"status:{second_issue_status}"})
        sha = self.commit_file(
            "scripts/feature.py",
            "value = 3\n",
            "RIV-092 RIV-093 shared work\n\nWritten by: claude (m)",
        )
        data = self.load_db()
        data["issues"].append(second)
        data["prs"][0]["body"] = (
            "Ticket: RIV-092, refs #137.\n"
            "Ticket: RIV-093, refs #139.\n\n"
            "## Who wrote it\nclaude (m)\n"
        )
        data["prs"][0]["headRefOid"] = sha
        data["pr_commits"] = [self.pr_commit_entry(sha, "2026-12-29T01:30:00Z")]
        data["pr_comments"] = [
            self.review_comment_for("codex", "2026-12-29T02:00:00Z", ticket_id="RIV-092"),
            self.review_comment_for("codex", "2026-12-29T02:01:00Z", ticket_id="RIV-093"),
        ]
        self.save_db(data)
        return sha

    def test_supersede_refuses_when_old_delivery_names_another_ticket_only(self):
        self.prepare_supersede_candidate()
        deliveries = (self.root / "docs/development/deliveries.md").read_text(encoding="utf-8")
        self.assertIn('"RIV-092"', deliveries)
        self.commit_deliveries(deliveries.replace('"RIV-092"', '"RIV-099"'))
        self.safety.reset_mock()

        self.assert_refused(
            1, ["RIV-092", "RIV-099", "0.32.0"],
            "--kind", "fix", "--title", "Other ticket only",
        )
        self.safety.assert_not_called()

    def test_supersede_refuses_when_old_delivery_names_extra_ticket_not_in_release(self):
        self.prepare_supersede_candidate()
        deliveries = (self.root / "docs/development/deliveries.md").read_text(encoding="utf-8")
        self.commit_deliveries(deliveries.replace('"RIV-092"', '"RIV-092", "RIV-093"'))
        self.safety.reset_mock()

        self.assert_refused(
            1, ["RIV-093", "RIV-092", "0.32.0"],
            "--kind", "fix", "--title", "Partial supersede",
        )
        self.safety.assert_not_called()

    def test_supersede_passes_when_both_tickets_are_in_release_and_released_accepts_both(self):
        self.setup_two_ticket_pr()
        with patch("builtins.print"):
            code, stderr = self.run_release("--ticket", "RIV-093")
        self.assertEqual(code, 0, stderr)

        fix_sha = self.commit_file(
            "scripts/feature.py",
            "value = 4\n",
            "RIV-092 RIV-093 follow-up\n\nWritten by: claude (m)",
        )
        data = self.load_db()
        data["prs"][0]["headRefOid"] = fix_sha
        data["pr_commits"].append(self.pr_commit_entry(fix_sha, "2026-12-29T04:00:00Z"))
        data["pr_comments"].extend([
            self.review_comment_for("codex", "2026-12-29T05:00:00Z", ticket_id="RIV-092"),
            self.review_comment_for("codex", "2026-12-29T05:01:00Z", ticket_id="RIV-093"),
        ])
        self.save_db(data)

        with patch("builtins.print"):
            code, stderr = self.run_release(
                "--ticket", "RIV-093", "--kind", "fix", "--title", "Supersede both",
            )
        self.assertEqual(code, 0, stderr)

        records = [
            json.loads(match[1])
            for match in release.tickets.BLOCK.finditer(
                (self.root / "docs/development/deliveries.md").read_text(encoding="utf-8")
            )
        ]
        old_record = next(rec for rec in records if rec["version"] == "0.32.0")
        new_record = next(rec for rec in records if rec["version"] == "0.32.1")
        self.assertIs(old_record.get("not_shipped"), True)
        self.assertEqual(old_record["work_ids"], ["RIV-092", "RIV-093"])
        self.assertEqual(new_record["work_ids"], ["RIV-092", "RIV-093"])
        self.assertEqual(new_record["release"].get("supersedes"), "0.32.0")

        rows = release.tickets.read_tickets()
        commit = self.run_git(self.root, "rev-parse", "--short", "v0.32.1^{commit}")
        for ticket_id in ("RIV-092", "RIV-093"):
            row = release.tickets.lookup(rows, ticket_id)
            self.assertEqual((row["version"], row["status"]), ("0.32.1", "review"))
            release.tickets.released(row, "0.32.1", commit)

    def test_supersede_refuses_when_two_records_have_old_version(self):
        for duplicate_work_ids, expected_names in (
            (["RIV-092"], ["RIV-092", "0.32.0"]),
            (["RIV-099"], ["RIV-092", "RIV-099", "0.32.0"]),
        ):
            with self.subTest(duplicate_work_ids=duplicate_work_ids):
                self.setUp()
                self.prepare_supersede_candidate()
                deliveries = (self.root / "docs/development/deliveries.md").read_text(encoding="utf-8")
                extra_block = (
                    '\n```json\n'
                    + json.dumps({
                        "version": "0.32.0",
                        "delivered_on": "2026-12-29",
                        "verified_on": None,
                        "work_ids": duplicate_work_ids,
                    })
                    + '\n```\n'
                )
                self.commit_deliveries(deliveries + extra_block)
                self.safety.reset_mock()

                self.assert_refused(
                    1, expected_names,
                    "--kind", "fix", "--title", "Two old records",
                )
                self.safety.assert_not_called()

    def test_supersede_refuses_when_local_ledger_has_broken_json_block(self):
        broken_blocks = (
            ("invalid_json", "\n```json\n{broken json\n```\n"),
            ("unclosed_fence", '\n```json\n{"version": "0.30.0", "work_ids": ["RIV-001"]}\n'),
            ("non_dict_record", '\n```json\n["not", "a", "record"]\n```\n'),
        )
        for name, broken in broken_blocks:
            with self.subTest(name=name):
                self.setUp()
                self.prepare_supersede_candidate()
                deliveries = (self.root / "docs/development/deliveries.md").read_text(encoding="utf-8")
                self.commit_deliveries(deliveries + broken)
                self.safety.reset_mock()

                self.assert_refused(
                    1, ["RIV-092", "docs/development/deliveries.md"],
                    "--kind", "fix", "--title", "Broken local ledger",
                )
                self.safety.assert_not_called()

    def test_property_every_passing_prepare_is_accepted_by_released_including_recovery(self):
        from types import SimpleNamespace

        cases = (
            "first_feature",
            "returned_ticket",
            "single_supersede",
            "double_supersede",
            "supersede_plus_new",
            "supersede_plus_returned",
        )
        for case in cases:
            with self.subTest(case=case):
                self.setUp()
                if case == "first_feature":
                    ticket_ids = ["RIV-092"]
                    kind = "feature"
                    extra = ()
                elif case == "returned_ticket":
                    data = self.load_db()
                    data["issues"][0]["body"] = data["issues"][0]["body"].replace("version: -", "version: 0.31.0")
                    data["issues"][0]["labels"].append({"name": "status:in-progress"})
                    self.save_db(data)
                    ticket_ids = ["RIV-092"]
                    kind = "fix"
                    extra = ("--kind", "fix", "--title", "Returned fix")
                elif case == "single_supersede":
                    self.prepare_supersede_candidate()
                    ticket_ids = ["RIV-092"]
                    kind = "fix"
                    extra = ("--kind", "fix", "--title", "Single supersede")
                elif case == "double_supersede":
                    self.setup_two_ticket_pr()
                    with patch("builtins.print"):
                        code, stderr = self.run_release("--ticket", "RIV-093")
                    self.assertEqual(code, 0, stderr)
                    fix_sha = self.commit_file(
                        "scripts/feature.py", "value = 5\n",
                        "RIV-092 RIV-093 fix\n\nWritten by: claude (m)",
                    )
                    data = self.load_db()
                    data["prs"][0]["headRefOid"] = fix_sha
                    data["pr_commits"].append(self.pr_commit_entry(fix_sha, "2026-12-29T04:00:00Z"))
                    data["pr_comments"].extend([
                        self.review_comment_for("codex", "2026-12-29T05:00:00Z", ticket_id="RIV-092"),
                        self.review_comment_for("codex", "2026-12-29T05:01:00Z", ticket_id="RIV-093"),
                    ])
                    self.save_db(data)
                    ticket_ids = ["RIV-092", "RIV-093"]
                    kind = "fix"
                    extra = ("--ticket", "RIV-093", "--kind", "fix", "--title", "Double supersede")
                elif case == "supersede_plus_new":
                    self.prepare_supersede_candidate()
                    self.setup_two_ticket_pr()
                    ticket_ids = ["RIV-092", "RIV-093"]
                    kind = "feature"
                    extra = ("--ticket", "RIV-093", "--kind", "feature", "--title", "Supersede plus new")
                elif case == "supersede_plus_returned":
                    self.setup_two_ticket_pr()
                    with patch("builtins.print"):
                        code, stderr = self.run_release("--ticket", "RIV-093")
                    self.assertEqual(code, 0, stderr)
                    fix_sha = self.commit_file(
                        "scripts/feature.py", "value = 6\n",
                        "RIV-092 RIV-093 returned\n\nWritten by: claude (m)",
                    )
                    data = self.load_db()
                    data["issues"][1]["labels"] = [
                        label for label in data["issues"][1]["labels"] if label["name"] != "status:review"
                    ] + [{"name": "status:in-progress"}]
                    data["prs"][0]["headRefOid"] = fix_sha
                    data["pr_commits"].append(self.pr_commit_entry(fix_sha, "2026-12-29T04:00:00Z"))
                    data["pr_comments"].extend([
                        self.review_comment_for("codex", "2026-12-29T05:00:00Z", ticket_id="RIV-092"),
                        self.review_comment_for("codex", "2026-12-29T05:01:00Z", ticket_id="RIV-093"),
                    ])
                    self.save_db(data)
                    ticket_ids = ["RIV-092", "RIV-093"]
                    kind = "fix"
                    extra = ("--ticket", "RIV-093", "--kind", "fix", "--title", "Supersede plus returned")

                title = f"Property {case}"
                args = SimpleNamespace(ticket=ticket_ids, kind=kind, title=title, deployed=None)
                plan = release.plan_release(args)
                version, new = plan.version, plan.new

                # Fail between the tag and the GitHub issue update (partial for 2 tickets, full for 1).
                fail_env = {"FAKE_GH_FAIL_ISSUE": "139"} if len(ticket_ids) > 1 else {"FAKE_GH_FAIL": "issue_write"}
                with patch("builtins.print"):
                    code, stderr = self.run_release(*extra, "--title", title, env=fail_env)
                self.assertEqual(code, 3, stderr)
                self.assertIn(f"v{version}", self.run_git(self.root, "tag", "--list").splitlines())
                self.assertEqual(
                    (self.root / "docs/development/deliveries.md").read_text(encoding="utf-8"),
                    new["docs/development/deliveries.md"],
                )

                short_commit = self.run_git(self.root, "rev-parse", "--short", f"v{version}^{{commit}}")
                # First recovery run completes every ticket using the written ledger.
                rows = release.tickets.read_tickets()
                for ticket_id in ticket_ids:
                    release.tickets.released(release.tickets.lookup(rows, ticket_id), version, short_commit)

                after_first = release.tickets.read_tickets()
                for ticket_id in ticket_ids:
                    row = release.tickets.lookup(after_first, ticket_id)
                    self.assertEqual((row["version"], row["status"]), (version, "review"))
                comments_after_first = list(self.load_db()["comments"])

                # Second recovery run is also accepted cleanly without duplicate comments.
                for ticket_id in ticket_ids:
                    release.tickets.released(release.tickets.lookup(after_first, ticket_id), version, short_commit)
                self.assertEqual(self.load_db()["comments"], comments_after_first)

    def test_non_ascii_product_change_counts_in_supersede_and_check_version(self):
        self.run_git(self.root, "config", "core.quotepath", "true")
        with patch("builtins.print"):
            code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)

        fix_sha = self.commit_file(
            "scripts/測試.py", "value = 1\n",
            "RIV-092 non-ascii product file\n\nWritten by: claude (m)",
        )
        errors, _ = self.check_version.check(since_tag=True)
        self.assertTrue(any("產品程式碼變更但版本未更新" in err for err in errors), errors)
        release.verify_supersede("RIV-092", "0.32.0", fetched=False, reviewed_commit=fix_sha)

        data = self.load_db()
        data["prs"][0]["headRefOid"] = fix_sha
        data["pr_commits"].append(self.pr_commit_entry(fix_sha, "2026-12-29T04:00:00Z"))
        data["pr_comments"].append(self.review_comment("codex", "2026-12-29T05:00:00Z"))
        self.save_db(data)
        with patch("builtins.print"):
            code, stderr = self.run_release("--kind", "fix", "--title", "Non-ASCII path")
        self.assertEqual(code, 0, stderr)
        self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8"), "0.32.1\n")

    def test_space_path_change_counts_in_supersede_and_check_version(self):
        with patch("builtins.print"):
            code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)

        fix_sha = self.commit_file(
            "scripts/my tool.py", "value = 1\n",
            "RIV-092 space path\n\nWritten by: claude (m)",
        )
        errors, _ = self.check_version.check(since_tag=True)
        self.assertTrue(any("產品程式碼變更但版本未更新" in err for err in errors), errors)
        release.verify_supersede("RIV-092", "0.32.0", fetched=False, reviewed_commit=fix_sha)

        self.setUp()
        with patch("builtins.print"):
            code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)

        leading_sha = self.commit_file(
            " scripts/not_product.py", "value = 1\n",
            "RIV-092 leading space path\n\nWritten by: claude (m)",
        )
        errors, _ = self.check_version.check(since_tag=True)
        self.assertEqual(errors, [])
        with self.assertRaises(ValueError):
            release.verify_supersede("RIV-092", "0.32.0", fetched=False, reviewed_commit=leading_sha)

        trailing_sha = self.commit_file(
            "scripts/note.md ", "value = 2\n",
            "RIV-092 trailing space path\n\nWritten by: claude (m)",
        )
        errors, _ = self.check_version.check(since_tag=True)
        self.assertTrue(any("產品程式碼變更但版本未更新" in err for err in errors), errors)
        release.verify_supersede("RIV-092", "0.32.0", fetched=False, reviewed_commit=trailing_sha)

    def test_rename_product_to_non_product_counts_in_supersede_and_check_version(self):
        self.run_git(self.root, "config", "diff.renames", "true")
        with patch("builtins.print"):
            code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)

        self.run_git(self.root, "mv", "scripts/feature.py", "docs/feature.py")
        self.run_git(self.root, "commit", "-qm", "RIV-092 rename out\n\nWritten by: claude (m)")
        rename_sha = self.run_git(self.root, "rev-parse", "HEAD")

        errors, _ = self.check_version.check(since_tag=True)
        self.assertTrue(any("產品程式碼變更但版本未更新" in err for err in errors), errors)
        release.verify_supersede("RIV-092", "0.32.0", fetched=False, reviewed_commit=rename_sha)

        data = self.load_db()
        data["prs"][0]["headRefOid"] = rename_sha
        data["pr_commits"].append(self.pr_commit_entry(rename_sha, "2026-12-29T04:00:00Z"))
        data["pr_comments"].append(self.review_comment("codex", "2026-12-29T05:00:00Z"))
        self.save_db(data)
        with patch("builtins.print"):
            code, stderr = self.run_release("--kind", "fix", "--title", "Rename out")
        self.assertEqual(code, 0, stderr)
        self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8"), "0.32.1\n")

    def test_dirty_non_ascii_product_file_refuses(self):
        self.run_git(self.root, "config", "core.quotepath", "true")
        target = self.root / "scripts/測試.py"
        target.write_text("value = 1\n", encoding="utf-8")
        self.assert_refused(1, ["RIV-092", "scripts/測試.py", "尚未提交的產品檔案變更"])

        self.run_git(self.root, "add", "scripts/測試.py")
        self.assert_refused(1, ["RIV-092", "scripts/測試.py", "尚未提交的產品檔案變更"])

        self.run_git(self.root, "commit", "-qm", "RIV-092 add non-ascii\n\nWritten by: claude (m)")
        new_sha = self.run_git(self.root, "rev-parse", "HEAD")
        data = self.load_db()
        data["prs"][0]["headRefOid"] = new_sha
        data["pr_commits"].append(self.pr_commit_entry(new_sha, "2026-12-29T04:00:00Z"))
        data["pr_comments"].append(self.review_comment("codex", "2026-12-29T05:00:00Z"))
        self.save_db(data)

        target.write_text("value = 2\n", encoding="utf-8")
        self.assert_refused(1, ["RIV-092", "scripts/測試.py", "尚未提交的產品檔案變更"])

    def test_mid_write_stop_leaves_complete_old_text_for_each_file(self):
        for target_name in release.FILES:
            for silent in (False, True):
                with self.subTest(file=target_name, silent=silent):
                    self.setUp()
                    real_open = io.open
                    before = {name: (self.root / name).read_text(encoding="utf-8") for name in release.FILES}
                    other_name = next(name for name in release.FILES if name != target_name)
                    other_edited = before[other_name] + "\n# concurrent edit during mid-write\n"
                    if other_name == "VERSION":
                        other_edited = "9.9.9\n"
                    state = {"triggered": False}

                    def on_write(inner, data, target=target_name, other=other_name, edited=other_edited,
                                 quiet=silent, box=state):
                        if self.is_release_payload(target, data) and not box["triggered"]:
                            box["triggered"] = True
                            partial = data[:max(1, len(data) // 2)]
                            written = inner.write(partial)
                            inner.flush()
                            self.write_direct(real_open, self.root / other, edited)
                            if quiet:
                                return written
                            raise OSError("simulated mid-write stop")
                        return inner.write(data)

                    with patch("io.open", self.wrap_io_open_for_writes(real_open, on_write)):
                        code, stderr = self.run_release()
                    self.assertTrue(state["triggered"])
                    self.assertEqual(code, 1, stderr)
                    self.assertEqual((self.root / target_name).read_text(encoding="utf-8"), before[target_name])
                    self.assertEqual((self.root / other_name).read_text(encoding="utf-8"), other_edited)
                    for name in release.FILES:
                        if name not in (target_name, other_name):
                            self.assertEqual((self.root / name).read_text(encoding="utf-8"), before[name])
                    self.assertEqual(self.run_git(self.root, "rev-parse", "HEAD"), self.commit_sha)
                    self.assertNotIn("v0.32.0", self.run_git(self.root, "tag", "--list").splitlines())
                    self.assert_no_temp_files()

    def test_full_disk_on_write_or_fsync_keeps_old_files_and_concurrent_edit(self):
        for stage in ("write", "fsync"):
            for index, target_name in enumerate(release.FILES):
                with self.subTest(stage=stage, file=target_name):
                    self.setUp()
                    real_open = io.open
                    real_fsync = os.fsync
                    before = {name: (self.root / name).read_text(encoding="utf-8") for name in release.FILES}
                    other_name = release.FILES[(index + 1) % len(release.FILES)]
                    other_edited = "8.8.8\n" if other_name == "VERSION" else before[other_name] + "\n# concurrent\n"
                    state = {"count": 0, "triggered": False}

                    if stage == "write":
                        def on_write(inner, data, target=target_name, other=other_name, edited=other_edited, box=state):
                            if self.is_release_payload(target, data) and not box["triggered"]:
                                box["triggered"] = True
                                self.write_direct(real_open, self.root / other, edited)
                                raise OSError(errno.ENOSPC, "No space left on device")
                            return inner.write(data)

                        with patch("io.open", self.wrap_io_open_for_writes(real_open, on_write)):
                            code, stderr = self.run_release()
                    else:
                        def failing_fsync(fd, fail_at=index + 1, other=other_name, edited=other_edited, box=state):
                            box["count"] += 1
                            if box["count"] == fail_at and not box["triggered"]:
                                box["triggered"] = True
                                (self.root / other).write_text(edited, encoding="utf-8")
                                raise OSError(errno.ENOSPC, "No space left on device")
                            return real_fsync(fd)

                        with patch.object(os, "fsync", failing_fsync):
                            code, stderr = self.run_release()

                    self.assertTrue(state["triggered"])
                    self.assertEqual(code, 1, stderr)
                    self.assertEqual((self.root / target_name).read_text(encoding="utf-8"), before[target_name])
                    self.assertEqual((self.root / other_name).read_text(encoding="utf-8"), other_edited)
                    for name in release.FILES:
                        if name not in (target_name, other_name):
                            self.assertEqual((self.root / name).read_text(encoding="utf-8"), before[name])
                    self.assertEqual(self.run_git(self.root, "rev-parse", "HEAD"), self.commit_sha)
                    self.assertNotIn("v0.32.0", self.run_git(self.root, "tag", "--list").splitlines())
                    self.assert_no_temp_files()

    def test_failed_second_and_third_replacement_restores_atomically_and_keeps_modes(self):
        modes = {"VERSION": 0o640, "CHANGELOG.md": 0o600, "docs/development/deliveries.md": 0o664}
        for fail_index in (1, 2):
            with self.subTest(fail_index=fail_index):
                self.setUp()
                for name, mode in modes.items():
                    os.chmod(self.root / name, mode)
                before = {name: (self.root / name).read_text(encoding="utf-8") for name in release.FILES}
                fail_target = self.root / release.FILES[fail_index]
                real_replace = os.replace
                replace_calls = []
                failed = {"done": False}

                def tracking_replace(src, dst, *args, target=fail_target, box=failed, log=replace_calls, **kwargs):
                    src_path = Path(src)
                    dst_path = Path(dst)
                    log.append((src_path, dst_path))
                    if dst_path == target and not box["done"]:
                        box["done"] = True
                        raise OSError("simulated replace failure")
                    return real_replace(src, dst, *args, **kwargs)

                with patch.object(os, "replace", tracking_replace):
                    code, stderr = self.run_release()
                self.assertEqual(code, 1, stderr)
                for name in release.FILES:
                    target = self.root / name
                    self.assertEqual(target.read_text(encoding="utf-8"), before[name])
                    self.assertEqual(stat.S_IMODE(os.lstat(target).st_mode), modes[name])
                # Initial replacements up to fail_index + restore replacements for the fail_index replaced files.
                self.assertEqual(len(replace_calls), (fail_index + 1) + fail_index)
                for src_path, dst_path in replace_calls:
                    self.assertEqual(src_path.parent, dst_path.parent)
                self.assert_no_temp_files()

    def test_failed_second_and_third_replacement_keeps_concurrent_edits_and_names_left_files(self):
        # Failed 2nd replacement: concurrent edits to 1st (already replaced) and 3rd (not replaced).
        first = self.root / release.FILES[0]
        second = self.root / release.FILES[1]
        third = self.root / release.FILES[2]
        second_original = second.read_text(encoding="utf-8")
        first_edited = "9.9.9\n"
        third_edited = third.read_text(encoding="utf-8") + "\n<!-- edit during 2nd replace -->\n"
        real_replace = os.replace
        failed = {"done": False}

        def fail_second(src, dst, *args, **kwargs):
            if Path(dst) == second and not failed["done"]:
                failed["done"] = True
                first.write_text(first_edited, encoding="utf-8")
                third.write_text(third_edited, encoding="utf-8")
                raise OSError("simulated 2nd replace failure")
            return real_replace(src, dst, *args, **kwargs)

        with patch.object(os, "replace", fail_second):
            code, stderr = self.run_release()
        self.assertEqual(code, 1, stderr)
        self.assertIn("VERSION", stderr)
        self.assertIn("docs/development/deliveries.md", stderr)
        self.assertNotIn("CHANGELOG.md", stderr)
        self.assertEqual(first.read_text(encoding="utf-8"), first_edited)
        self.assertEqual(second.read_text(encoding="utf-8"), second_original)
        self.assertEqual(third.read_text(encoding="utf-8"), third_edited)
        self.assert_no_temp_files()

        # Failed 3rd replacement: concurrent edits to 1st and 3rd; 2nd (still new text) is restored.
        self.setUp()
        first = self.root / release.FILES[0]
        second = self.root / release.FILES[1]
        third = self.root / release.FILES[2]
        second_original = second.read_text(encoding="utf-8")
        first_edited = "7.7.7\n"
        third_edited = third.read_text(encoding="utf-8") + "\n<!-- edit during 3rd replace -->\n"
        failed = {"done": False}

        def fail_third(src, dst, *args, **kwargs):
            if Path(dst) == third and not failed["done"]:
                failed["done"] = True
                first.write_text(first_edited, encoding="utf-8")
                third.write_text(third_edited, encoding="utf-8")
                raise OSError("simulated 3rd replace failure")
            return real_replace(src, dst, *args, **kwargs)

        with patch.object(os, "replace", fail_third):
            code, stderr = self.run_release()
        self.assertEqual(code, 1, stderr)
        self.assertIn("VERSION", stderr)
        self.assertIn("docs/development/deliveries.md", stderr)
        self.assertNotIn("CHANGELOG.md", stderr)
        self.assertEqual(first.read_text(encoding="utf-8"), first_edited)
        self.assertEqual(second.read_text(encoding="utf-8"), second_original)
        self.assertEqual(third.read_text(encoding="utf-8"), third_edited)
        self.assert_no_temp_files()

    def test_rollback_edit_or_mid_write_stop_never_truncates_and_names_left_file(self):
        # Concurrent edit to VERSION while restore_written_files writes VERSION's restore temp file.
        first = self.root / release.FILES[0]
        second = self.root / release.FILES[1]
        third = self.root / release.FILES[2]
        second_original = second.read_text(encoding="utf-8")
        third_original = third.read_text(encoding="utf-8")
        first_edited = "6.6.6\n"
        real_replace = os.replace
        real_write_temp = release.write_temp_file
        state = {"failed_third": False, "edited_during_restore": False}

        def fail_third(src, dst, *args, **kwargs):
            if Path(dst) == third and not state["failed_third"]:
                state["failed_third"] = True
                raise OSError("simulated 3rd replace failure")
            return real_replace(src, dst, *args, **kwargs)

        def racing_restore_temp(target, content, label):
            tmp_path = real_write_temp(target, content, label)
            if state["failed_third"] and label == "VERSION" and not state["edited_during_restore"]:
                state["edited_during_restore"] = True
                first.write_text(first_edited, encoding="utf-8")
            return tmp_path

        with patch.object(os, "replace", fail_third), patch.object(release, "write_temp_file", racing_restore_temp):
            code, stderr = self.run_release()
        self.assertEqual(code, 1, stderr)
        self.assertTrue(state["edited_during_restore"])
        self.assertIn("VERSION", stderr)
        self.assertEqual(first.read_text(encoding="utf-8"), first_edited)
        self.assertEqual(second.read_text(encoding="utf-8"), second_original)
        self.assertEqual(third.read_text(encoding="utf-8"), third_original)
        self.assert_no_temp_files()

        # Mid-write stop while restoring VERSION leaves complete new text (not truncated) and restores CHANGELOG.md.
        self.setUp()
        first = self.root / release.FILES[0]
        second = self.root / release.FILES[1]
        third = self.root / release.FILES[2]
        second_original = second.read_text(encoding="utf-8")
        third_original = third.read_text(encoding="utf-8")
        real_open = io.open
        state = {"failed_third": False, "stopped_restore": False}

        def fail_third_again(src, dst, *args, **kwargs):
            if Path(dst) == third and not state["failed_third"]:
                state["failed_third"] = True
                raise OSError("simulated 3rd replace failure")
            return real_replace(src, dst, *args, **kwargs)

        def stop_restore_write(inner, data):
            if state["failed_third"] and data == "0.31.0\n" and not state["stopped_restore"]:
                state["stopped_restore"] = True
                inner.write("0.3")
                inner.flush()
                raise OSError("simulated restore mid-write stop")
            return inner.write(data)

        with patch.object(os, "replace", fail_third_again), \
                patch("io.open", self.wrap_io_open_for_writes(real_open, stop_restore_write)):
            code, stderr = self.run_release()
        self.assertEqual(code, 1, stderr)
        self.assertTrue(state["stopped_restore"])
        self.assertIn("VERSION", stderr)
        self.assertEqual(first.read_text(encoding="utf-8"), "0.32.0\n")
        self.assertEqual(second.read_text(encoding="utf-8"), second_original)
        self.assertEqual(third.read_text(encoding="utf-8"), third_original)
        self.assert_no_temp_files()

    def test_temp_files_written_before_local_checks_and_only_replaces_after(self):
        from scripts import pr_flow_branch

        events = []
        real_reviews = pr_flow_branch.require_reviews
        real_write_temp = release.write_temp_file
        real_local = release.verify_local_before_write
        real_replace = os.replace
        real_git = release.git
        review_calls = {"count": 0}

        def track_reviews(*args, **kwargs):
            review_calls["count"] += 1
            if review_calls["count"] == 2:
                events.append("reviews_second")
            return real_reviews(*args, **kwargs)

        def track_write_temp(target, content, label):
            tmp_path = real_write_temp(target, content, label)
            self.assertEqual(tmp_path.parent, target.parent)
            events.append(f"temp:{label}")
            return tmp_path

        def track_local(*args, **kwargs):
            events.append("local_checks_start")
            result = real_local(*args, **kwargs)
            events.append("local_checks_end")
            return result

        def track_replace(src, dst, *args, **kwargs):
            if "git:commit" not in events:
                events.append(f"replace:{Path(dst).relative_to(self.root).as_posix()}")
            return real_replace(src, dst, *args, **kwargs)

        def track_git(*args, **kwargs):
            if "local_checks_end" in events and not any(item == "git:commit" for item in events):
                events.append(f"git:{args[0]}")
            return real_git(*args, **kwargs)

        with patch.object(pr_flow_branch, "require_reviews", side_effect=track_reviews), \
                patch.object(release, "write_temp_file", side_effect=track_write_temp), \
                patch.object(release, "verify_local_before_write", side_effect=track_local), \
                patch.object(os, "replace", side_effect=track_replace), \
                patch.object(release, "git", side_effect=track_git), \
                patch("builtins.print"):
            code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)
        self.assertEqual(
            events,
            [
                "reviews_second",
                "temp:VERSION",
                "temp:CHANGELOG.md",
                "temp:docs/development/deliveries.md",
                "local_checks_start",
                "local_checks_end",
                "replace:VERSION",
                "replace:CHANGELOG.md",
                "replace:docs/development/deliveries.md",
                "git:commit",
            ],
        )
        self.assert_no_temp_files()

        # An edit by another process while staging temp files is caught by local checks and leaves no temp files.
        self.setUp()
        third = self.root / release.FILES[2]
        third_edited = third.read_text(encoding="utf-8") + "\n<!-- edited during temp write -->\n"
        before = {name: (self.root / name).read_text(encoding="utf-8") for name in release.FILES}
        replaces = []

        def edit_during_temp(target, content, label):
            tmp_path = real_write_temp(target, content, label)
            if label == "CHANGELOG.md":
                third.write_text(third_edited, encoding="utf-8")
            return tmp_path

        def record_replace(src, dst, *args, **kwargs):
            replaces.append(dst)
            return real_replace(src, dst, *args, **kwargs)

        with patch.object(release, "write_temp_file", side_effect=edit_during_temp), \
                patch.object(os, "replace", side_effect=record_replace):
            code, stderr = self.run_release()
        self.assertEqual(code, 1, stderr)
        self.assertIn("docs/development/deliveries.md", stderr)
        self.assertEqual(replaces, [])
        self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8"), before["VERSION"])
        self.assertEqual((self.root / "CHANGELOG.md").read_text(encoding="utf-8"), before["CHANGELOG.md"])
        self.assertEqual(third.read_text(encoding="utf-8"), third_edited)
        self.assert_no_temp_files()

    def test_symlink_target_refuses_before_first_write(self):
        for target_name in release.FILES:
            for timing in ("before_start", "during_safety", "during_temp_write"):
                with self.subTest(file=target_name, timing=timing):
                    self.setUp()
                    target = self.root / target_name
                    original_text = target.read_text(encoding="utf-8")
                    external = self.temp / f"external-{target.name}"
                    external.write_text(original_text, encoding="utf-8")
                    real_mkstemp = tempfile.mkstemp
                    real_replace = os.replace
                    real_write_temp = release.write_temp_file
                    mkstemp_calls = []
                    replace_calls = []

                    def spy_mkstemp(*args, **kwargs):
                        mkstemp_calls.append(kwargs.get("dir"))
                        return real_mkstemp(*args, **kwargs)

                    def spy_replace(src, dst, *args, **kwargs):
                        replace_calls.append(dst)
                        return real_replace(src, dst, *args, **kwargs)

                    def make_symlink():
                        target.unlink()
                        target.symlink_to(external)

                    if timing == "before_start":
                        make_symlink()
                        with patch.object(tempfile, "mkstemp", side_effect=spy_mkstemp), \
                                patch.object(os, "replace", side_effect=spy_replace):
                            code, stderr = self.run_release()
                        self.assertEqual(mkstemp_calls, [])
                    elif timing == "during_safety":
                        self.safety.side_effect = lambda *_args, **_kwargs: make_symlink()
                        with patch.object(tempfile, "mkstemp", side_effect=spy_mkstemp), \
                                patch.object(os, "replace", side_effect=spy_replace):
                            code, stderr = self.run_release()
                        self.assertEqual(mkstemp_calls, [])
                    else:
                        def swap_after_staging(path_arg, content, label):
                            tmp_path = real_write_temp(path_arg, content, label)
                            if label == release.FILES[-1]:
                                make_symlink()
                            return tmp_path

                        with patch.object(release, "write_temp_file", side_effect=swap_after_staging), \
                                patch.object(os, "replace", side_effect=spy_replace):
                            code, stderr = self.run_release()

                    self.assertEqual(code, 1, stderr)
                    self.assertIn(target_name, stderr)
                    self.assertEqual(replace_calls, [])
                    self.assertTrue(target.is_symlink())
                    self.assertEqual(external.read_text(encoding="utf-8"), original_text)
                    self.assert_no_temp_files()

    def test_release_preserves_file_modes_and_leaves_no_temp_files(self):
        modes = {"VERSION": 0o640, "CHANGELOG.md": 0o600, "docs/development/deliveries.md": 0o664}
        for name, mode in modes.items():
            os.chmod(self.root / name, mode)
        with patch("builtins.print"):
            code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)
        self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8"), "0.32.0\n")
        for name, mode in modes.items():
            self.assertEqual(stat.S_IMODE(os.lstat(self.root / name).st_mode), mode)
        release_committed = set(
            self.run_git(self.root, "show", "--name-only", "--format=", "v0.32.0^{commit}").splitlines()
        )
        self.assertEqual(release_committed, set(release.FILES))
        head_committed = set(self.run_git(self.root, "show", "--name-only", "--format=", "HEAD").splitlines())
        self.assertEqual(head_committed, {"TODOS.md"})
        self.assert_no_temp_files()

    def test_restricted_refspec_remote_main_with_old_version_refuses(self):
        self.prepare_supersede_candidate()
        base_main = self.run_git(self.root, "rev-parse", "refs/remotes/origin/main")
        old_commit = self.run_git(self.root, "rev-parse", "refs/tags/v0.32.0^{commit}")
        self.run_git(
            self.root, "config", "remote.origin.fetch",
            "+refs/heads/feat/riv-092:refs/remotes/origin/feat/riv-092",
        )
        self.run_git(self.root, "push", "-q", "origin", "refs/tags/v0.32.0^{commit}:refs/heads/main")
        self.assertEqual(self.run_git(self.root, "rev-parse", "refs/remotes/origin/main"), base_main)
        self.assertEqual(self.run_git(self.origin, "rev-parse", "refs/heads/main"), old_commit)

        self.assert_refused(
            1, ["RIV-092", "已合併至 main"],
            "--kind", "fix", "--title", "Restricted refspec",
        )
        self.assertEqual(self.run_git(self.root, "rev-parse", "refs/remotes/origin/main"), old_commit)

    def test_local_branch_named_origin_main_has_no_effect(self):
        self.prepare_supersede_candidate()
        base_main = self.run_git(self.root, "rev-parse", "refs/remotes/origin/main")
        old_commit = self.run_git(self.root, "rev-parse", "refs/tags/v0.32.0^{commit}")
        self.run_git(self.root, "branch", "origin/main", base_main)
        self.run_git(self.root, "push", "-q", "origin", "refs/tags/v0.32.0^{commit}:refs/heads/main")
        self.assertEqual(self.run_git(self.root, "rev-parse", "refs/heads/origin/main"), base_main)
        self.assertEqual(self.run_git(self.root, "rev-parse", "refs/remotes/origin/main"), old_commit)

        self.assert_refused(
            1, ["RIV-092", "已合併至 main"],
            "--kind", "fix", "--title", "Local origin/main branch",
        )
        self.assertEqual(self.run_git(self.root, "rev-parse", "refs/heads/origin/main"), base_main)
        self.assertEqual(self.run_git(self.root, "rev-parse", "refs/remotes/origin/main"), old_commit)

    def test_local_branch_cannot_masquerade_as_old_tag(self):
        self.prepare_supersede_candidate()
        old_commit = self.run_git(self.root, "rev-parse", "refs/tags/v0.32.0^{commit}")
        self.run_git(self.root, "branch", "v0.32.0", old_commit)
        self.run_git(self.root, "tag", "-d", "v0.32.0")

        self.assert_refused(
            1, ["RIV-092", "找不到舊版本標籤 v0.32.0"],
            "--kind", "fix", "--title", "Branch not tag",
        )


    def test_supersede_recovery_after_real_release_works_twice_even_with_edited_disk_ledger(self):
        self.prepare_supersede_candidate()
        with patch("builtins.print"):
            code, stderr = self.run_release(
                "--kind", "fix", "--title", "Supersede recovery",
                env={"FAKE_GH_FAIL": "issue_write"},
            )
        self.assertEqual(code, 3, stderr)
        self.assertIn("v0.32.1", self.run_git(self.root, "tag", "--list").splitlines())
        short_commit = self.run_git(self.root, "rev-parse", "--short", "refs/tags/v0.32.1^{commit}")

        # Corrupt working-tree deliveries.md on disk; recovery must read evidence from the tag commit.
        (self.root / "docs/development/deliveries.md").write_text("# Corrupted on disk\n", encoding="utf-8")

        rows = release.tickets.read_tickets()
        release.tickets.released(release.tickets.lookup(rows, "RIV-092"), "0.32.1", short_commit)
        after_first = release.tickets.read_tickets()
        row = release.tickets.lookup(after_first, "RIV-092")
        self.assertEqual((row["version"], row["status"]), ("0.32.1", "review"))
        comments_after_first = list(self.load_db()["comments"])
        self.assertEqual(comments_after_first[-1], f"released in 0.32.1 ({short_commit})")

        # Second recovery run is idempotent and posts no duplicate comment.
        release.tickets.released(row, "0.32.1", short_commit)
        self.assertEqual(self.load_db()["comments"], comments_after_first)

    def test_two_worktrees_concurrent_release_gives_version_to_one_only(self):
        import sys
        import time
        from scripts.tickets_test import issue

        wt2 = self.temp / "work2"
        self.run_git(self.root, "worktree", "add", "-q", "-b", "feat/riv-093", str(wt2), "main")
        self.addCleanup(
            lambda: subprocess.run(
                ["git", "worktree", "remove", "--force", str(wt2)],
                cwd=self.root, capture_output=True,
            )
        )
        (wt2 / "scripts/other.py").write_text("other = 2\n", encoding="utf-8")
        self.run_git(wt2, "add", "scripts/other.py")
        self.run_git(wt2, "commit", "-qm", "RIV-093 work\n\nWritten by: claude (m)")
        wt2_sha = self.run_git(wt2, "rev-parse", "HEAD")

        data = self.load_db()
        data["issues"].append(issue(139, "RIV-093 LOCK: Second worktree"))
        data["prs"].append({
            "number": 140,
            "head": "feat/riv-093",
            "state": "OPEN",
            "body": "Ticket: RIV-093, refs #139.\n\n## Who wrote it\nclaude (m)\n",
            "headRefOid": wt2_sha,
        })
        data["pr_commits_by_pr"] = {
            "138": list(data["pr_commits"]),
            "140": [{
                "sha": wt2_sha,
                "commit": {
                    "message": "RIV-093 work\n\nWritten by: claude (m)",
                    "committer": {"date": "2026-12-29T01:00:00Z"},
                },
            }],
        }
        data["pr_comments"].append(self.review_comment("codex", "2026-12-29T02:00:00Z"))
        self.save_db(data)

        wt1_before = {name: (self.root / name).read_bytes() for name in (*release.FILES, "TODOS.md")}
        wt2_before = {name: (wt2 / name).read_bytes() for name in (*release.FILES, "TODOS.md")}
        wt1_head_before = self.run_git(self.root, "rev-parse", "HEAD")
        wt2_head_before = wt2_sha

        sync_dir = self.temp / "sync"
        sync_dir.mkdir()
        repo_source = Path(__file__).resolve().parents[1]
        worker_code = """
import fcntl, os, sys, time
from pathlib import Path
from unittest.mock import patch

repo_source = Path(sys.argv[1])
worktree = Path(sys.argv[2])
ticket = sys.argv[3]
ready_file = Path(sys.argv[4])
go_file = Path(sys.argv[5])
sys.path.insert(0, str(repo_source))

from scripts import check_version, pr_flow, pr_flow_branch, release, release_guard

lock_path = release_guard.resolve_lock_path(worktree)

def assert_lock_not_held():
    if not lock_path.exists():
        return
    fd = os.open(lock_path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)

def assert_lock_held():
    fd = os.open(lock_path, os.O_RDWR)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        fcntl.flock(fd, fcntl.LOCK_UN)
        raise AssertionError("expected release lock to be held")
    finally:
        os.close(fd)

real_require_reviews = pr_flow_branch.require_reviews
review_calls = {"count": 0}

def synced_reviews(*args, **kwargs):
    review_calls["count"] += 1
    if review_calls["count"] == 1:
        assert_lock_not_held()
    else:
        assert_lock_held()
    result = real_require_reviews(*args, **kwargs)
    return result

def fake_safety(*args, **kwargs):
    assert_lock_not_held()
    ready_file.write_text("ready", encoding="utf-8")
    deadline = time.monotonic() + 15.0
    while not go_file.exists():
        if time.monotonic() > deadline:
            raise RuntimeError("timed out waiting for barrier")
        time.sleep(0.01)

argv = ["release", "--ticket", ticket, "--kind", "feature", "--title", f"Concurrent {ticket}"]
with patch.object(release, "ROOT", worktree), \
        patch.object(release.tickets, "ROOT", worktree), \
        patch.object(release.tickets, "LEDGER", worktree / "docs/development/deliveries.md"), \
        patch.object(check_version, "ROOT", worktree), \
        patch.object(pr_flow, "current_repo", return_value=pr_flow.RIVENDELL), \
        patch.object(release.release_safety, "require_pass", side_effect=fake_safety), \
        patch.object(pr_flow_branch, "require_reviews", side_effect=synced_reviews), \
        patch("sys.argv", argv):
    raise SystemExit(release.main())
"""
        env = {**os.environ, "SK_GH_BIN": str(self.binary)}
        ready1 = sync_dir / "ready1"
        ready2 = sync_dir / "ready2"
        go_file = sync_dir / "go"

        proc1 = subprocess.Popen(
            [sys.executable, "-c", worker_code, str(repo_source), str(self.root), "RIV-092", str(ready1), str(go_file)],
            cwd=self.root, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        proc2 = subprocess.Popen(
            [sys.executable, "-c", worker_code, str(repo_source), str(wt2), "RIV-093", str(ready2), str(go_file)],
            cwd=wt2, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 15.0
            while not (ready1.exists() and ready2.exists()):
                if time.monotonic() > deadline or proc1.poll() is not None or proc2.poll() is not None:
                    break
                time.sleep(0.01)
            go_file.write_text("go", encoding="utf-8")
            out1, err1 = proc1.communicate(timeout=20)
            out2, err2 = proc2.communicate(timeout=20)
        finally:
            for proc in (proc1, proc2):
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

        results = [
            (proc1.returncode, self.root, wt1_before, wt1_head_before, out1, err1),
            (proc2.returncode, wt2, wt2_before, wt2_head_before, out2, err2),
        ]
        winners = [item for item in results if item[0] == 0]
        losers = [item for item in results if item[0] != 0]
        self.assertEqual(len(winners), 1, f"p1={(proc1.returncode, err1)} p2={(proc2.returncode, err2)}")
        self.assertEqual(len(losers), 1, f"p1={(proc1.returncode, err1)} p2={(proc2.returncode, err2)}")

        _, winner_root, _, _, _, _ = winners[0]
        loser_code, loser_root, loser_before, loser_head_before, _, loser_err = losers[0]
        self.assertEqual(loser_code, 1, loser_err)
        self.assertIn("v0.32.0", loser_err)
        self.assertIn("下一個版本號", loser_err)
        self.assertEqual((winner_root / "VERSION").read_text(encoding="utf-8"), "0.32.0\n")
        self.assertEqual(self.run_git(loser_root, "rev-parse", "HEAD"), loser_head_before)
        for name, expected in loser_before.items():
            self.assertEqual((loser_root / name).read_bytes(), expected, name)
        self.assertEqual(list(loser_root.rglob("*.release-*.tmp")), [])
        tags = sorted(self.run_git(self.root, "tag", "--list").splitlines())
        self.assertEqual(tags, ["v0.31.0", "v0.32.0"])

    def test_release_lock_timeout_names_holder_and_killed_holder_frees_lock(self):
        import sys
        from scripts import release_guard

        wt2 = self.temp / "work-holder"
        self.run_git(self.root, "worktree", "add", "-q", "-b", "feat/holder", str(wt2), "main")
        self.addCleanup(
            lambda: subprocess.run(
                ["git", "worktree", "remove", "--force", str(wt2)],
                cwd=self.root, capture_output=True,
            )
        )
        repo_source = Path(__file__).resolve().parents[1]
        holder_code = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from scripts import release_guard
with release_guard.acquire_release_lock(Path(sys.argv[2]), ["RIV-093"]):
    print("LOCKED", flush=True)
    time.sleep(60)
"""
        holder = subprocess.Popen(
            [sys.executable, "-c", holder_code, str(repo_source), str(wt2)],
            cwd=wt2, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            self.assertEqual(holder.stdout.readline().strip(), "LOCKED")
            before = self.snapshot()
            with patch.object(release_guard, "LOCK_TIMEOUT_SECONDS", 0.15):
                code, stderr = self.run_release()
            self.assertEqual(code, 1, stderr)
            self.assertIn(str(holder.pid), stderr)
            self.assertIn(str(wt2.resolve()), stderr)
            self.assertEqual(self.snapshot(), before)
            self.assertEqual(self.safety.call_count, 1)

            holder.kill()
            holder.wait(timeout=5)
        finally:
            if holder.poll() is None:
                holder.kill()
                holder.wait()
            if holder.stdout is not None:
                holder.stdout.close()
            if holder.stderr is not None:
                holder.stderr.close()

        with patch("builtins.print"):
            code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)
        self.assertIn("v0.32.0", self.run_git(self.root, "tag", "--list").splitlines())

    def test_issue_body_and_label_edits_during_safety_tests_stay_after_release(self):
        data = self.load_db()
        data["labels"] = ["module:release", "keep-label", "remove-label", "added-label", "status:in-progress"]
        data["issues"][0]["body"] = "zh: 原本標題\nmodule: release\nversion: -\n\n原本內文\n"
        data["issues"][0]["labels"] = [
            {"name": "module:release"},
            {"name": "keep-label"},
            {"name": "remove-label"},
            {"name": "status:in-progress"},
        ]
        self.save_db(data)

        def edit_issue_during_safety(*args, **kwargs):
            live = self.load_db()
            live["issues"][0]["body"] = (
                "zh: 更新後標題\nmodule: release\nversion: -\n\n"
                "原本內文\n安全測試期間補充說明\n\n"
            )
            live["issues"][0]["labels"] = [
                {"name": "module:release"},
                {"name": "keep-label"},
                {"name": "added-label"},
                {"name": "status:in-progress"},
            ]
            self.save_db(live)

        self.safety.side_effect = edit_issue_during_safety
        with patch("builtins.print"):
            code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)

        after = self.load_db()["issues"][0]
        self.assertEqual(
            after["body"],
            "zh: 更新後標題\nmodule: release\nversion: 0.32.0\n\n"
            "原本內文\n安全測試期間補充說明\n\n",
        )
        labels = [item["name"] for item in after["labels"]]
        self.assertEqual(labels, ["module:release", "keep-label", "added-label", "status:review"])
        self.assertNotIn("remove-label", labels)
        self.assertNotIn("status:in-progress", labels)

    def test_issue_status_or_version_conflict_before_lock_refuses_and_after_tag_exits_3(self):
        for scenario in ("closed", "version_changed"):
            def apply_mutation(mode=scenario):
                live = self.load_db()
                if mode == "closed":
                    live["issues"][0]["state"] = "CLOSED"
                    live["issues"][0]["stateReason"] = "COMPLETED"
                else:
                    live["issues"][0]["body"] = live["issues"][0]["body"].replace("version: -", "version: 0.33.0")
                    live["issues"][0]["labels"].append({"name": "status:review"})
                self.save_db(live)

            with self.subTest(phase="before_lock", scenario=scenario):
                self.setUp()
                before = self.snapshot()
                self.safety.side_effect = lambda *_args, fn=apply_mutation, **_kwargs: fn()
                code, stderr = self.run_release()
                self.assertEqual(code, 1, stderr)
                self.assertNotIn("v0.32.0", self.run_git(self.root, "tag", "--list").splitlines())
                self.assertEqual(self.snapshot(), before)
                self.assert_no_temp_files()

            with self.subTest(phase="after_tag", scenario=scenario):
                self.setUp()
                real_released = release.tickets.released

                def mutate_after_tag(*args, fn=apply_mutation, **kwargs):
                    fn()
                    return real_released(*args, **kwargs)

                with patch.object(release.tickets, "released", side_effect=mutate_after_tag):
                    code, stderr = self.run_release()
                self.assertEqual(code, 3, stderr)
                self.assertIn("mark-released RIV-NNN 0.32.0", stderr)
                self.assertIn("v0.32.0", self.run_git(self.root, "tag", "--list").splitlines())
                db = self.load_db()
                self.assertEqual(db["writes"], [])
                self.assertEqual(db["comments"], [])

    def test_review_asking_for_changes_while_waiting_for_lock_refuses_with_nothing_written(self):
        import sys
        from contextlib import contextmanager
        from scripts import pr_flow_branch, release_guard

        repo_source = Path(__file__).resolve().parents[1]
        release_signal = self.temp / "release_lock.go"
        holder_code = """
import json, sys, time
from pathlib import Path
repo_source = Path(sys.argv[1])
root = Path(sys.argv[2])
db_path = Path(sys.argv[3])
signal_path = Path(sys.argv[4])
comment_json = sys.argv[5]
sys.path.insert(0, str(repo_source))
from scripts import release_guard
with release_guard.acquire_release_lock(root, ["RIV-093"]):
    print("LOCKED", flush=True)
    deadline = time.monotonic() + 15.0
    while not signal_path.exists():
        if time.monotonic() > deadline:
            raise RuntimeError("timed out waiting for release signal")
        time.sleep(0.01)
    time.sleep(0.05)
    data = json.loads(db_path.read_text(encoding="utf-8"))
    data["pr_comments"].append(json.loads(comment_json))
    db_path.write_text(json.dumps(data), encoding="utf-8")
"""
        changes_comment = self.review_comment("codex", "2026-12-29T03:00:00Z", verdict="changes_needed")
        holder = subprocess.Popen(
            [
                sys.executable, "-c", holder_code,
                str(repo_source), str(self.root), str(self.db), str(release_signal),
                json.dumps(changes_comment),
            ],
            cwd=self.root, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            self.assertEqual(holder.stdout.readline().strip(), "LOCKED")
            before = self.snapshot()
            events = []
            real_acquire = release_guard.acquire_release_lock
            real_reviews = pr_flow_branch.require_reviews
            review_calls = {"count": 0}

            @contextmanager
            def trigger_on_lock_wait(*args, **kwargs):
                release_signal.write_text("go", encoding="utf-8")
                with real_acquire(*args, **kwargs) as lock_path:
                    events.append("lock_acquired")
                    yield lock_path
                    events.append("lock_released")

            def track_reviews(*args, **kwargs):
                review_calls["count"] += 1
                if review_calls["count"] == 2:
                    events.append("reviews_second")
                return real_reviews(*args, **kwargs)

            with patch.object(release_guard, "acquire_release_lock", side_effect=trigger_on_lock_wait), \
                    patch.object(pr_flow_branch, "require_reviews", side_effect=track_reviews):
                code, stderr = self.run_release()
            holder.wait(timeout=5)
            self.assertEqual(holder.returncode, 0, holder.stderr.read())
        finally:
            if holder.poll() is None:
                holder.kill()
                holder.wait()
            if holder.stdout is not None:
                holder.stdout.close()
            if holder.stderr is not None:
                holder.stderr.close()

        self.assertEqual(code, 1, stderr)
        self.assertEqual(self.snapshot(), before)
        self.assert_no_temp_files()
        self.assertEqual(events[:2], ["lock_acquired", "reviews_second"])

    def test_hanging_review_request_inside_lock_times_out_and_releases_lock(self):
        import time
        from scripts import release_guard

        self.assertTrue(hasattr(release, "REVIEW_TIMEOUT_SECONDS"))
        self.assertGreater(release.REVIEW_TIMEOUT_SECONDS, 0)
        self.assertLessEqual(release.REVIEW_TIMEOUT_SECONDS, 60)

        scenarios = (
            ("single_hanging_call", {"sleep_pr_comments": 3.0}),
            ("combined_slow_calls", {"sleep_pr_view": 0.15, "sleep_pr_commits": 0.15, "sleep_pr_comments": 0.15}),
        )
        for name, sleep_config in scenarios:
            with self.subTest(scenario=name):
                self.setUp()

                def enable_hang(*args, cfg=sleep_config, **kwargs):
                    live = self.load_db()
                    live.update(cfg)
                    self.save_db(live)

                self.safety.side_effect = enable_hang
                before = self.snapshot()
                started = time.monotonic()
                with patch.object(release, "REVIEW_TIMEOUT_SECONDS", 0.25, create=True):
                    code, stderr = self.run_release()
                elapsed = time.monotonic() - started
                self.assertEqual(code, 2, stderr)
                self.assertIn("逾時", stderr)
                self.assertLess(elapsed, 2.0, f"hanging review took {elapsed:.2f}s")
                self.assertEqual(self.snapshot(), before)
                self.assert_no_temp_files()
                with release_guard.acquire_release_lock(self.root, ["RIV-092"], timeout=0.05):
                    pass

    def test_headerless_bodies_release_works_twice_and_preserves_body(self):
        base_form = (
            "### 目的分類\n"
            "讓無標頭票單可以出版本\n\n"
            "### 背景與目的\n"
            "網頁票單不帶標頭\n\n"
            "### 規格說明\n"
            "- 資料流：沒碰\n"
            "- 權限：沒碰\n"
            "- 不做：不改寫內文\n\n"
            "### 驗收標準\n"
            "- [ ] 驗證連續出兩次版本\n"
        )
        variants = (
            ("leading_blank_lines", "\n\n" + base_form),
            ("trailing_spaces", base_form.rstrip("\n") + "   \n"),
            ("crlf", base_form.replace("\n", "\r\n")),
            ("leading_trailing_crlf", "\r\n\r\n" + base_form.replace("\n", "\r\n").rstrip("\r\n") + "   \r\n"),
        )
        for name, raw_body in variants:
            with self.subTest(variant=name):
                self.setUp()
                live = self.load_db()
                live["issues"][0]["body"] = raw_body
                live["issues"][0]["labels"] = [{"name": "module:release"}]
                self.save_db(live)

                with patch("builtins.print"):
                    code, stderr = self.run_release()
                self.assertEqual(code, 0, stderr)
                self.assertEqual(self.run_git(self.root, "tag", "--list", "v0.32.0"), "v0.32.0")
                after_first = self.load_db()
                first_body = after_first["issues"][0]["body"]
                self.assertIn("version: 0.32.0", first_body)
                self.assertTrue(first_body.endswith(raw_body))
                self.assertIn({"name": "status:review"}, after_first["issues"][0]["labels"])

                after_first["issues"][0]["labels"] = [{"name": "module:release"}, {"name": "status:in-progress"}]
                next_sha = self.commit_file(
                    "scripts/feature.py",
                    "value = 3\n",
                    "RIV-092 second pass\n\nWritten by: claude (m)",
                )
                after_first["prs"][0]["headRefOid"] = next_sha
                after_first["pr_commits"].append(self.pr_commit_entry(next_sha, "2026-12-29T03:00:00Z"))
                after_first["pr_comments"].append(self.review_comment("codex", "2026-12-29T04:00:00Z"))
                self.save_db(after_first)

                with patch("builtins.print"):
                    code2, stderr2 = self.run_release()
                self.assertEqual(code2, 0, stderr2)
                self.assertEqual(self.run_git(self.root, "tag", "--list", "v0.33.0"), "v0.33.0")
                after_second = self.load_db()
                second_body = after_second["issues"][0]["body"]
                self.assertIn("version: 0.33.0", second_body)
                self.assertTrue(second_body.endswith(raw_body))

    def test_unupdatable_body_refuses_before_tag_in_prepare_and_during_safety_tests(self):
        valid_form = (
            "### 目的分類\n說明\n\n"
            "### 背景與目的\n原因\n\n"
            "### 規格說明\n- 資料流：沒碰\n- 權限：沒碰\n- 不做：無\n\n"
            "### 驗收標準\n- [ ] 驗證\n"
        )
        unupdatable_title = "RIV-092 ORDER: Title <!--x-->"

        live = self.load_db()
        live["issues"][0]["title"] = unupdatable_title
        live["issues"][0]["body"] = valid_form
        live["issues"][0]["labels"] = [{"name": "module:release"}]
        self.save_db(live)
        before = self.snapshot()
        code, stderr = self.run_release()
        self.assertEqual(code, 1, stderr)
        self.safety.assert_not_called()
        self.assertEqual(self.snapshot(), before)
        self.assert_no_temp_files()
        self.assertEqual(self.run_git(self.root, "tag", "--list", "v0.32.0"), "")
        self.assertEqual(self.load_db()["writes"], [])

        mutations = (
            ("replace_refused", lambda issue: issue.update(
                title=unupdatable_title, body=valid_form, labels=[{"name": "module:release"}],
            )),
            ("malformed_header", lambda issue: issue.update(
                body="zh: 標題\nmodule: release\n<!--note-->version: -\n\n內文\n",
            )),
        )
        for mode, mutate in mutations:
            with self.subTest(during_safety=mode):
                self.setUp()
                before_files = {name: (self.root / name).read_text(encoding="utf-8") for name in release.FILES}
                before_head = self.run_git(self.root, "rev-parse", "HEAD")

                def break_body_during_safety(*args, fn=mutate, **kwargs):
                    data = self.load_db()
                    fn(data["issues"][0])
                    self.save_db(data)

                self.safety.side_effect = break_body_during_safety
                code2, stderr2 = self.run_release()
                self.assertEqual(code2, 1, stderr2)
                self.assertEqual(
                    {name: (self.root / name).read_text(encoding="utf-8") for name in release.FILES},
                    before_files,
                )
                self.assertEqual(self.run_git(self.root, "rev-parse", "HEAD"), before_head)
                self.assertEqual(self.run_git(self.root, "tag", "--list", "v0.32.0"), "")
                self.assert_no_temp_files()
                self.assertEqual(self.load_db()["writes"], [])
                self.assertEqual(self.load_db()["comments"], [])

    def test_hanging_issue_read_inside_lock_times_out_and_releases_lock(self):
        import time
        from scripts import release_guard

        def enable_issue_hang(*args, **kwargs):
            live = self.load_db()
            live["sleep_issue_list"] = 3.0
            self.save_db(live)

        self.safety.side_effect = enable_issue_hang
        before = self.snapshot()
        started = time.monotonic()
        with patch.object(release, "REVIEW_TIMEOUT_SECONDS", 0.25, create=True):
            code, stderr = self.run_release()
        elapsed = time.monotonic() - started
        self.assertEqual(code, 2, stderr)
        self.assertIn("逾時", stderr)
        self.assertLess(elapsed, 2.0, f"hanging issue read took {elapsed:.2f}s")
        self.assertEqual(self.snapshot(), before)
        self.assert_no_temp_files()
        with release_guard.acquire_release_lock(self.root, ["RIV-092"], timeout=0.05):
            pass

    def test_hanging_git_fetch_inside_lock_times_out_and_releases_lock(self):
        import time
        from scripts import release_guard

        slow_upload = self.temp / "slow-upload-pack.sh"
        slow_upload.write_text("#!/bin/sh\nsleep 3\nexec git-upload-pack \"$@\"\n", encoding="utf-8")
        slow_upload.chmod(0o755)

        def enable_slow_fetch(*_args, **_kwargs):
            self.run_git(self.root, "config", "remote.origin.uploadpack", str(slow_upload))

        self.safety.side_effect = enable_slow_fetch
        before = self.snapshot()
        started = time.monotonic()
        with patch.object(release, "REVIEW_TIMEOUT_SECONDS", 0.25, create=True):
            code, stderr = self.run_release()
        elapsed = time.monotonic() - started
        self.assertEqual(code, 2, stderr)
        self.assertIn("逾時", stderr)
        self.assertLess(elapsed, 2.0, f"hanging git fetch took {elapsed:.2f}s")
        self.assertEqual(self.snapshot(), before)
        self.assert_no_temp_files()
        with release_guard.acquire_release_lock(self.root, ["RIV-092"], timeout=0.05):
            pass

    def local_state_snapshot(self):
        files = {name: (self.root / name).read_bytes() for name in (*release.FILES, "TODOS.md")}
        tags = {}
        for tag in self.run_git(self.root, "tag", "--list").splitlines():
            if tag:
                tags[tag] = self.run_git(self.root, "rev-parse", f"{tag}^{{commit}}")
        head = self.run_git(self.root, "rev-parse", "HEAD")
        branch_commits = self.run_git(self.root, "rev-list", "--branches").splitlines()
        db = self.load_db()
        return files, tags, head, branch_commits, db["writes"], db["comments"]

    def push_origin_main_without_fetch(self, updates):
        clone = self.temp / f"origin-main-nofetch-{len(list(self.temp.glob('origin-main-nofetch-*')))}"
        self.run_git(self.temp, "clone", "-q", "-b", "main", str(self.origin), str(clone))
        self.run_git(clone, "config", "user.name", "Test")
        self.run_git(clone, "config", "user.email", "test@example.org")
        self.run_git(clone, "config", "commit.gpgSign", "false")
        for rel_path, content in updates.items():
            target = clone / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        self.run_git(clone, "add", "-A")
        self.run_git(clone, "commit", "-qm", "concurrent main update")
        self.run_git(clone, "push", "-q", "origin", "main")

    def test_state_changes_during_safety_or_lock_wait_refuse_with_nothing_written(self):
        import sys
        import threading
        import time
        from contextlib import contextmanager
        from scripts import release_guard

        def mutate_ticket_closed():
            live = self.load_db()
            live["issues"][0]["state"] = "CLOSED"
            live["issues"][0]["stateReason"] = "COMPLETED"
            self.save_db(live)

        def mutate_ticket_gets_version():
            live = self.load_db()
            live["issues"][0]["body"] = live["issues"][0]["body"].replace("version: -", "version: 0.33.0")
            live["issues"][0]["labels"].append({"name": "status:review"})
            self.save_db(live)

        def mutate_ticket_back_to_in_progress():
            live = self.load_db()
            live["issues"][0]["labels"] = [
                item for item in live["issues"][0]["labels"] if item["name"] != "status:review"
            ] + [{"name": "status:in-progress"}]
            self.save_db(live)

        def mutate_body_changes_changelog():
            live = self.load_db()
            live["issues"][0]["body"] = live["issues"][0]["body"] + "\ncommit deadbee\n"
            self.save_db(live)

        def mutate_body_malformed():
            live = self.load_db()
            live["issues"][0]["body"] = "zh: 標題\nmodule: release\n<!--note-->version: -\n\n內文\n"
            self.save_db(live)

        def mutate_review_verdict():
            live = self.load_db()
            live["pr_comments"].append(
                self.review_comment("codex", "2026-12-29T06:00:00Z", verdict="changes_needed")
            )
            self.save_db(live)

        def mutate_pr_head():
            live = self.load_db()
            live["prs"][0]["headRefOid"] = "deadbeef" * 5
            self.save_db(live)

        def mutate_main_gets_old_version():
            self.run_git(self.root, "push", "-q", "origin", "refs/tags/v0.32.0^{commit}:refs/heads/main")

        def mutate_main_gets_new_version():
            self.push_origin_main_without_fetch({
                "VERSION": "0.32.0\n",
                "CHANGELOG.md": (
                    "# Changelog\n\n## Unreleased\n\n"
                    "## 0.32.0 — Other — 2026-12-29\n\n- RIV-099 OTHER: Other\n\n"
                    "## 0.31.0 — Base — 2026-12-28\n\n- RIV-067 BASE: Base\n"
                ),
                "docs/development/deliveries.md": (
                    '# Deliveries\n\n'
                    '```json\n{"version": "0.31.0", "delivered_on": "2026-12-28", '
                    '"verified_on": null, "work_ids": ["RIV-067"]}\n```\n\n'
                    '```json\n{"version": "0.32.0", "delivered_on": "2026-12-29", '
                    '"verified_on": null, "work_ids": ["RIV-099"]}\n```\n'
                ),
            })

        def mutate_tag_taken():
            self.run_git(self.root, "tag", "-a", "v0.32.0", "-m", "taken", "HEAD")

        cases = (
            ("ticket_closed", False, mutate_ticket_closed, ()),
            ("ticket_gets_version", False, mutate_ticket_gets_version, ()),
            ("ticket_back_to_in_progress", True, mutate_ticket_back_to_in_progress, ("請重新執行發布", "被取代版本")),
            ("body_changelog", False, mutate_body_changes_changelog, ("請重新執行發布", "CHANGELOG.md")),
            ("body_malformed", False, mutate_body_malformed, ()),
            ("review_verdict", False, mutate_review_verdict, ()),
            ("pr_head", False, mutate_pr_head, ()),
            ("main_gets_old_version", True, mutate_main_gets_old_version, ("0.32.0", "main")),
            ("main_gets_new_version", False, mutate_main_gets_new_version, ("0.32.0", "origin/main")),
            ("tag_taken", False, mutate_tag_taken, ("v0.32.0",)),
        )
        repo_source = Path(__file__).resolve().parents[1]
        holder_code = (
            "import sys, time\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from scripts import release_guard\n"
            "signal = Path(sys.argv[3])\n"
            "with release_guard.acquire_release_lock(Path(sys.argv[2]), ['RIV-093']):\n"
            "    print('LOCKED', flush=True)\n"
            "    deadline = time.monotonic() + 15.0\n"
            "    while not signal.exists():\n"
            "        if time.monotonic() > deadline:\n"
            "            raise RuntimeError('timed out waiting for release signal')\n"
            "        time.sleep(0.01)\n"
        )

        for phase in ("during_safety", "waiting_for_lock"):
            for name, use_supersede, mutate, expected_parts in cases:
                with self.subTest(phase=phase, case=name):
                    self.setUp()
                    extra = ()
                    if use_supersede:
                        self.prepare_supersede_candidate()
                        extra = ("--kind", "fix", "--title", "Supersede check")
                    before_db = self.load_db()
                    before_writes = list(before_db["writes"])
                    before_comments = list(before_db["comments"])
                    after_mutate = {}

                    if phase == "during_safety":
                        def run_in_safety(*_args, fn=mutate, **_kwargs):
                            fn()
                            after_mutate["state"] = self.local_state_snapshot()

                        self.safety.side_effect = run_in_safety
                        code, stderr = self.run_release(*extra)
                    else:
                        release_signal = self.temp / f"unlock-{name}.go"
                        holder = subprocess.Popen(
                            [sys.executable, "-c", holder_code, str(repo_source), str(self.root), str(release_signal)],
                            cwd=self.root, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        )
                        real_acquire = release_guard.acquire_release_lock
                        worker_errors = []
                        worker_holder = {}

                        @contextmanager
                        def mutate_while_blocked(*args, fn=mutate, sig=release_signal, **kwargs):
                            def worker():
                                try:
                                    time.sleep(0.05)
                                    fn()
                                    after_mutate["state"] = self.local_state_snapshot()
                                except BaseException as exc:
                                    worker_errors.append(exc)
                                finally:
                                    sig.write_text("go", encoding="utf-8")

                            thread = threading.Thread(target=worker)
                            worker_holder["thread"] = thread
                            thread.start()
                            with real_acquire(*args, **kwargs) as lock_path:
                                yield lock_path

                        try:
                            self.assertEqual(holder.stdout.readline().strip(), "LOCKED")
                            with patch.object(release_guard, "acquire_release_lock", side_effect=mutate_while_blocked):
                                code, stderr = self.run_release(*extra)
                            worker_holder["thread"].join(timeout=5)
                            self.assertEqual(worker_errors, [])
                            holder.wait(timeout=5)
                            self.assertEqual(holder.returncode, 0, holder.stderr.read())
                        finally:
                            if holder.poll() is None:
                                holder.kill()
                                holder.wait()
                            if holder.stdout is not None:
                                holder.stdout.close()
                            if holder.stderr is not None:
                                holder.stderr.close()

                    self.assertEqual(code, 1, stderr)
                    for part in expected_parts:
                        self.assertIn(part, stderr)
                    self.assertEqual(self.local_state_snapshot(), after_mutate["state"])
                    self.assertEqual(self.load_db()["writes"], before_writes)
                    self.assertEqual(self.load_db()["comments"], before_comments)
                    self.assert_no_temp_files()

    def test_version_dash_with_existing_delivery_refuses_and_returned_ticket_still_allowed(self):
        with self.subTest(case="branch_record"):
            data = self.load_db()
            data["issues"][0]["labels"].append({"name": "status:in-progress"})
            self.save_db(data)
            with patch("builtins.print"):
                code, stderr = self.run_release(env={"FAKE_GH_FAIL": "issue_write"})
            self.assertEqual(code, 3, stderr)
            self.assertIn("version: -", self.load_db()["issues"][0]["body"])
            short_commit = self.run_git(self.root, "rev-parse", "--short", "v0.32.0^{commit}")

            follow_sha = self.commit_file(
                "scripts/feature.py",
                "value = 3\n",
                "RIV-092 follow-up\n\nWritten by: claude (m)",
            )
            data = self.load_db()
            data["prs"][0]["headRefOid"] = follow_sha
            data["pr_commits"].append(self.pr_commit_entry(follow_sha, "2026-12-29T03:00:00Z"))
            data["pr_comments"].append(self.review_comment("codex", "2026-12-29T04:00:00Z"))
            self.save_db(data)
            self.safety.reset_mock()

            before = self.snapshot()
            code, stderr = self.run_release("--kind", "fix", "--title", "Retry after failed update")
            self.assertEqual(code, 1, stderr)
            self.safety.assert_not_called()
            self.assertIn("RIV-092", stderr)
            self.assertIn("0.32.0", stderr)
            self.assertIn(f"mark-released RIV-092 0.32.0 {short_commit}", stderr)
            self.assertEqual(self.snapshot(), before)

        with self.subTest(case="origin_main_record"):
            self.setUp()
            data = self.load_db()
            data["issues"][0]["labels"].append({"name": "status:in-progress"})
            self.save_db(data)
            self.push_origin_main_without_fetch({
                "VERSION": "0.31.1\n",
                "CHANGELOG.md": (
                    "# Changelog\n\n## Unreleased\n\n"
                    "## 0.31.1 — Prior — 2026-12-28\n\n- RIV-092 ORDER: Release order\n\n"
                    "## 0.31.0 — Base — 2026-12-28\n\n- RIV-067 BASE: Base\n"
                ),
                "docs/development/deliveries.md": (
                    "# Deliveries\n\n"
                    "```json\n"
                    "{\"version\": \"0.31.0\", \"delivered_on\": \"2026-12-28\", "
                    "\"verified_on\": null, \"work_ids\": [\"RIV-067\"]}\n"
                    "```\n\n"
                    "```json\n"
                    "{\"version\": \"0.31.1\", \"delivered_on\": \"2026-12-28\", "
                    "\"verified_on\": null, \"work_ids\": [\"RIV-092\"]}\n"
                    "```\n"
                ),
            })
            self.safety.reset_mock()

            before = self.local_state_snapshot()
            code, stderr = self.run_release()
            self.assertEqual(code, 1, stderr)
            self.safety.assert_not_called()
            self.assertIn("RIV-092", stderr)
            self.assertIn("0.31.1", stderr)
            self.assertIn("mark-released RIV-092 0.31.1 <commit>", stderr)
            self.assertEqual(self.local_state_snapshot(), before)

        with self.subTest(case="returned_ticket_allowed"):
            self.setUp()
            prior_deliveries = (
                "# Deliveries\n\n"
                "```json\n"
                "{\"version\": \"0.31.0\", \"delivered_on\": \"2026-12-28\", "
                "\"verified_on\": null, \"work_ids\": [\"RIV-067\"]}\n"
                "```\n\n"
                "```json\n"
                "{\"version\": \"0.31.1\", \"delivered_on\": \"2026-12-28\", "
                "\"verified_on\": null, \"work_ids\": [\"RIV-092\"]}\n"
                "```\n"
            )
            self.push_origin_main_without_fetch({
                "VERSION": "0.31.1\n",
                "CHANGELOG.md": (
                    "# Changelog\n\n## Unreleased\n\n"
                    "## 0.31.1 — Prior — 2026-12-28\n\n- RIV-092 ORDER: Release order\n\n"
                    "## 0.31.0 — Base — 2026-12-28\n\n- RIV-067 BASE: Base\n"
                ),
                "docs/development/deliveries.md": prior_deliveries,
            })
            self.commit_deliveries(prior_deliveries)
            data = self.load_db()
            data["issues"][0]["body"] = data["issues"][0]["body"].replace("version: -", "version: 0.31.1")
            data["issues"][0]["labels"].append({"name": "status:in-progress"})
            self.save_db(data)

            with patch("builtins.print"):
                code, stderr = self.run_release()
            self.assertEqual(code, 0, stderr)
            self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8"), "0.32.0\n")
            self.assertIn("v0.32.0", self.run_git(self.root, "tag", "--list").splitlines())
            updated_issue = self.load_db()["issues"][0]
            self.assertIn("version: 0.32.0", updated_issue["body"])
            self.assertIn({"name": "status:review"}, updated_issue["labels"])

    def test_supersede_reads_tagged_old_record_and_refuses_edited_branch_tickets(self):
        self.setup_two_ticket_pr()
        with patch("builtins.print"):
            code, stderr = self.run_release("--ticket", "RIV-093")
        self.assertEqual(code, 0, stderr)

        self.commit_file(
            "scripts/feature.py",
            "value = 5\n",
            "RIV-092 RIV-093 follow-up\n\nWritten by: claude (m)",
        )
        deliveries = (self.root / "docs/development/deliveries.md").read_text(encoding="utf-8")
        edited = deliveries.replace('"RIV-092",\n    "RIV-093"', '"RIV-092"')
        self.assertNotEqual(edited, deliveries)
        self.commit_deliveries(edited, ticket_ids=("RIV-092", "RIV-093"))
        self.safety.reset_mock()

        # Narrow PR to RIV-092 alone after editing branch deliveries.md to drop RIV-093.
        data = self.load_db()
        original_pr_body = data["prs"][0]["body"]
        data["prs"][0]["body"] = "Ticket: RIV-092, refs #137.\n\n## Who wrote it\nclaude (m)\n"
        data["pr_comments"].append(self.review_comment("codex", "2026-12-29T08:00:00Z"))
        self.save_db(data)
        before = self.snapshot()
        code, stderr = self.run_release("--kind", "fix", "--title", "Drop RIV-093")
        self.assertEqual(code, 1, stderr)
        self.safety.assert_not_called()
        for part in ("0.32.0", "v0.32.0", "RIV-092", "RIV-093"):
            self.assertIn(part, stderr)
        self.assertEqual(self.snapshot(), before)

        # Even with both tickets selected, edited branch record disagrees with tag v0.32.0.
        data = self.load_db()
        data["prs"][0]["body"] = original_pr_body
        self.save_db(data)
        before = self.snapshot()
        code, stderr = self.run_release("--ticket", "RIV-093", "--kind", "fix", "--title", "Still mismatched")
        self.assertEqual(code, 1, stderr)
        self.safety.assert_not_called()
        for part in ("0.32.0", "v0.32.0", "RIV-092", "RIV-093"):
            self.assertIn(part, stderr)
        self.assertEqual(self.snapshot(), before)

    def test_fetch_origin_main_uses_no_tags_on_refusal(self):
        clone = self.temp / "origin-with-tag"
        self.run_git(self.temp, "clone", "-q", "-b", "main", str(self.origin), str(clone))
        self.run_git(clone, "config", "user.name", "Test")
        self.run_git(clone, "config", "user.email", "test@example.org")
        self.run_git(clone, "config", "commit.gpgSign", "false")
        (clone / "VERSION").write_text("0.32.0\n", encoding="utf-8")
        (clone / "CHANGELOG.md").write_text(
            "# Changelog\n\n## Unreleased\n\n"
            "## 0.32.0 — Other — 2026-12-29\n\n- RIV-099 OTHER: Other\n\n"
            "## 0.31.0 — Base — 2026-12-28\n\n- RIV-067 BASE: Base\n",
            encoding="utf-8",
        )
        (clone / "docs/development/deliveries.md").write_text(
            "# Deliveries\n\n"
            "```json\n"
            "{\"version\": \"0.31.0\", \"delivered_on\": \"2026-12-28\", "
            "\"verified_on\": null, \"work_ids\": [\"RIV-067\"]}\n"
            "```\n\n"
            "```json\n"
            "{\"version\": \"0.32.0\", \"delivered_on\": \"2026-12-29\", "
            "\"verified_on\": null, \"work_ids\": [\"RIV-099\"]}\n"
            "```\n",
            encoding="utf-8",
        )
        self.run_git(clone, "add", "-A")
        self.run_git(clone, "commit", "-qm", "release: 0.32.0 — Other")
        self.run_git(clone, "tag", "-a", "v0.32.0", "-m", "0.32.0 — Other")
        self.run_git(clone, "push", "-q", "origin", "main", "refs/tags/v0.32.0")
        self.safety.reset_mock()

        before = self.local_state_snapshot()
        self.assertNotIn("v0.32.0", before[1])
        code, stderr = self.run_release()
        self.assertEqual(code, 1, stderr)
        self.safety.assert_not_called()
        self.assertIn("0.32.0", stderr)
        self.assertIn("origin/main", stderr)
        self.assertEqual(self.local_state_snapshot(), before)
        self.assertNotIn("v0.32.0", self.run_git(self.root, "tag", "--list").splitlines())
