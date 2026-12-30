"""Rule 1 (issue vs delivery version) and Rule 2 (missing tag recovery) tests."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import check_version, pr_flow, release, release_guard, release_test, tickets
from scripts.tickets_test import issue


class ReleaseGuardRecoveryTests(unittest.TestCase):
    def setUp(self):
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
        self.base_sha = self.run_git(self.root, "rev-parse", "HEAD")
        self.run_git(self.root, "tag", "-a", "v0.31.0", "-m", "0.31.0 — Base")
        self.run_git(self.root, "push", "-qu", "origin", "main", "--tags")

        self.run_git(self.root, "checkout", "-qb", "feat/riv-092")
        self.commit_sha = self.commit_file(
            "scripts/feature.py", "value = 2\n", "RIV-092 work\n\nWritten by: claude (m)",
        )
        self.binary = self.root / "fake-gh"
        self.binary.write_text(release_test.FAKE_GH_SCRIPT, encoding="utf-8")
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
        self.enterContext(patch.object(tickets, "ROOT", self.root))
        self.enterContext(patch.object(tickets, "LEDGER", self.root / "docs/development/deliveries.md"))
        self.enterContext(patch.object(check_version, "ROOT", self.root))
        self.enterContext(patch.object(pr_flow, "current_repo", return_value=pr_flow.RIVENDELL))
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

    def review_comment(self, reviewer, created_at):
        items = "".join(f"- [pass] {item} — scripts/release.py:1\n" for item in sorted(pr_flow.REQUIRED))
        return {"body": f"Reviewer: {reviewer} (m)\n{items}Verdict: pass", "created_at": created_at}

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
        return files, tags, commits, db["writes"], db["comments"], db["issues"]

    def run_release(self, *extra, env=None):
        argv = ["release", "--ticket", "RIV-092", "--kind", "feature", "--title", "Release order", *extra]
        stdout, stderr = io.StringIO(), io.StringIO()
        ctx = patch.dict(os.environ, env) if env else contextmanager(lambda: (yield))()
        with ctx, patch.object(sys, "argv", argv), redirect_stdout(stdout), redirect_stderr(stderr):
            code = release.main()
        return code, stderr.getvalue()

    def run_mark_released(self, ticket, version, commit):
        argv = ["tickets", "mark-released", ticket, version, commit]
        stderr = io.StringIO()
        with patch.object(sys, "argv", argv), redirect_stderr(stderr):
            code = tickets.main()
        return code, stderr.getvalue()

    def create_untagged_release_commit(self):
        real_git = release.git

        def fail_tag(*args):
            if args[:2] == ("tag", "-a"):
                raise ValueError("injected tag failure")
            return real_git(*args)

        with patch.object(release, "git", side_effect=fail_tag):
            code, stderr = self.run_release()
        self.assertEqual(code, 3, stderr)
        full_sha = self.run_git(self.root, "rev-parse", "HEAD")
        short_sha = self.run_git(self.root, "rev-parse", "--short", full_sha)
        return full_sha, short_sha, stderr

    def test_older_issue_version_after_failed_supersede_refuses_with_repair_command(self):
        for status_label in ("status:review", "status:in-progress"):
            with self.subTest(status_label=status_label):
                self.setUp()
                code, stderr = self.run_release()
                self.assertEqual(code, 0, stderr)
                fix_sha = self.commit_file(
                    "scripts/feature.py", "value = 4\n", "RIV-092 fix\n\nWritten by: claude (m)",
                )
                data = self.load_db()
                data["prs"][0]["headRefOid"] = fix_sha
                data["pr_commits"].append(self.pr_commit_entry(fix_sha, "2026-12-29T03:00:00Z"))
                data["pr_comments"].append(self.review_comment("codex", "2026-12-29T04:00:00Z"))
                self.save_db(data)
                code, stderr = self.run_release(
                    "--kind", "fix", "--title", "Supersede fail", env={"FAKE_GH_FAIL": "issue_write"},
                )
                self.assertEqual(code, 3, stderr)
                data = self.load_db()
                data["issues"][0]["labels"] = [{"name": status_label}]
                self.save_db(data)
                self.safety.reset_mock()
                short_commit = self.run_git(self.root, "rev-parse", "--short", "v0.32.1^{commit}")

                before = self.snapshot()
                code, stderr = self.run_release("--kind", "fix", "--title", "Another try")
                self.assertEqual(code, 1, stderr)
                self.safety.assert_not_called()
                self.assertIn("0.32.1", stderr)
                self.assertIn(f"mark-released RIV-092 0.32.1 {short_commit}", stderr)
                self.assertEqual(self.snapshot(), before)

    def test_issue_version_newer_than_all_delivery_records_keeps_today_behavior(self):
        prior_deliveries = (
            '# Deliveries\n\n```json\n{"version": "0.31.0", "delivered_on": "2026-12-28", '
            '"verified_on": null, "work_ids": ["RIV-067"]}\n```\n\n'
            '```json\n{"version": "0.31.1", "delivered_on": "2026-12-28", '
            '"verified_on": null, "work_ids": ["RIV-092"]}\n```\n'
        )
        for case in ("planned_not_newer", "returned_allowed", "supersede_missing_tag"):
            with self.subTest(case=case):
                self.setUp()
                if case != "planned_not_newer":
                    (self.root / "VERSION").write_text("0.32.0\n", encoding="utf-8")
                (self.root / "docs/development/deliveries.md").write_text(prior_deliveries, encoding="utf-8")
                self.run_git(self.root, "add", "VERSION", "docs/development/deliveries.md")
                self.run_git(self.root, "commit", "-qm", "RIV-092 record\n\nWritten by: claude (m)")
                head_sha = self.run_git(self.root, "rev-parse", "HEAD")
                data = self.load_db()
                data["prs"][0]["headRefOid"] = head_sha
                data["pr_commits"].append(self.pr_commit_entry(head_sha, "2026-12-29T03:00:00Z"))
                data["pr_comments"].append(self.review_comment("codex", "2026-12-29T04:00:00Z"))
                data["issues"][0]["body"] = data["issues"][0]["body"].replace("version: -", "version: 0.32.0")
                label = "status:in-progress" if case != "supersede_missing_tag" else "status:review"
                data["issues"][0]["labels"] = [{"name": label}]
                self.save_db(data)

                extra = ("--kind", "fix", "--title", "Next") if case != "planned_not_newer" else ()
                code, stderr = self.run_release(*extra)
                if case == "planned_not_newer":
                    self.assertEqual(code, 1, stderr)
                    self.assertIn("not older than 0.32.0", stderr)
                elif case == "returned_allowed":
                    self.assertEqual(code, 0, stderr)
                    self.assertIn("version: 0.32.1", self.load_db()["issues"][0]["body"])
                else:
                    self.assertEqual(code, 1, stderr)
                    self.assertIn("v0.32.0", stderr)
                    self.assertNotIn("mark-released RIV-092 0.31.1", stderr)

    def test_release_tag_failure_exits_3_with_recovery_command_for_value_and_timeout_errors(self):
        for err_factory in (
            lambda: ValueError("tag write failed"),
            lambda: tickets.GhTimeoutError("git tag timed out"),
        ):
            with self.subTest(err=type(err_factory()).__name__):
                self.setUp()
                real_git = release.git

                def fail_tag(*args):
                    if args[:2] == ("tag", "-a"):
                        raise err_factory()
                    return real_git(*args)

                with patch.object(release, "git", side_effect=fail_tag):
                    code, stderr = self.run_release()
                short_commit = self.run_git(self.root, "rev-parse", "--short", "HEAD")
                self.assertEqual(code, 3, stderr)
                self.assertIn(f"mark-released RIV-NNN 0.32.0 {short_commit}", stderr)
                self.assertNotIn("v0.32.0", self.run_git(self.root, "tag", "--list").splitlines())
                with release_guard.acquire_release_lock(self.root, ["RIV-092"], timeout=0.05):
                    pass

                lock_calls = []
                real_lock = release_guard.acquire_release_lock

                @contextmanager
                def track_lock(*args, **kwargs):
                    lock_calls.append(args)
                    with real_lock(*args, **kwargs) as path:
                        yield path

                with patch.object(release_guard, "acquire_release_lock", side_effect=track_lock):
                    code, err = self.run_mark_released("RIV-092", "0.32.0", short_commit)
                self.assertEqual(code, 0, err)
                self.assertEqual(len(lock_calls), 1)
                self.assertEqual(
                    self.run_git(self.root, "for-each-ref", "--format=%(contents)", "refs/tags/v0.32.0"),
                    "0.32.0 — Release order",
                )
                self.assertIn("version: 0.32.0", self.load_db()["issues"][0]["body"])

    def test_mark_released_recovers_missing_tag_when_commit_is_only_in_origin_main(self):
        full_sha, short_sha, _ = self.create_untagged_release_commit()
        self.run_git(self.root, "update-ref", "refs/remotes/origin/main", full_sha)
        self.run_git(self.root, "checkout", "-q", "--detach", self.base_sha)

        code, err = self.run_mark_released("RIV-092", "0.32.0", short_sha)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.run_git(self.root, "rev-parse", "v0.32.0^{commit}"), full_sha)
        self.assertIn("version: 0.32.0", self.load_db()["issues"][0]["body"])

    def test_mark_released_refuses_invalid_commits_without_creating_tag_or_writing(self):
        # 1. Not a release commit (product commit, root commit, merge commit, bad subject)
        for case in ("product_commit", "root_commit", "merge_commit", "wrong_subject"):
            with self.subTest(case=case):
                self.setUp()
                if case == "product_commit":
                    target = self.commit_sha
                elif case == "root_commit":
                    target = self.base_sha
                elif case == "merge_commit":
                    self.run_git(self.root, "checkout", "-qb", "side", self.base_sha)
                    self.commit_file("README.md", "side\n", "side work")
                    self.run_git(self.root, "checkout", "-q", "feat/riv-092")
                    self.run_git(self.root, "merge", "--no-ff", "-qm", "release: 0.32.0 — Merge", "side")
                    target = self.run_git(self.root, "rev-parse", "HEAD")
                else:
                    full_sha, _, _ = self.create_untagged_release_commit()
                    self.run_git(self.root, "commit", "--amend", "-qm", "chore: 0.32.0")
                    target = self.run_git(self.root, "rev-parse", "HEAD")
                    self.assertNotEqual(target, full_sha)
                before = self.snapshot()
                code, stderr = self.run_mark_released("RIV-092", "0.32.0", target[:7])
                self.assertEqual(code, 1, stderr)
                self.assertEqual(self.snapshot(), before)

        # 2. Wrong version
        with self.subTest(case="wrong_version_arg"):
            self.setUp()
            _, short_sha, _ = self.create_untagged_release_commit()
            before = self.snapshot()
            code, stderr = self.run_mark_released("RIV-092", "0.32.1", short_sha)
            self.assertEqual(code, 1, stderr)
            self.assertEqual(self.snapshot(), before)

        with self.subTest(case="wrong_version_blob"):
            self.setUp()
            self.create_untagged_release_commit()
            (self.root / "VERSION").write_text("0.32.9\n", encoding="utf-8")
            self.run_git(self.root, "add", "VERSION")
            self.run_git(self.root, "commit", "--amend", "--no-edit", "-q")
            amended = self.run_git(self.root, "rev-parse", "--short", "HEAD")
            before = self.snapshot()
            code, stderr = self.run_mark_released("RIV-092", "0.32.0", amended)
            self.assertEqual(code, 1, stderr)
            self.assertEqual(self.snapshot(), before)

        # 3. Edited commits (extra file, missing release file, missing ticket in delivery, missing changelog heading)
        for edit in ("extra_file", "only_two_files", "wrong_ticket_in_delivery", "missing_changelog_heading"):
            with self.subTest(edit=edit):
                self.setUp()
                self.create_untagged_release_commit()
                if edit == "extra_file":
                    (self.root / "scripts/feature.py").write_text("value = 999\n", encoding="utf-8")
                    self.run_git(self.root, "add", "scripts/feature.py")
                elif edit == "only_two_files":
                    self.run_git(self.root, "checkout", "HEAD^", "--", "CHANGELOG.md")
                    self.run_git(self.root, "add", "CHANGELOG.md")
                elif edit == "wrong_ticket_in_delivery":
                    path = self.root / "docs/development/deliveries.md"
                    path.write_text(path.read_text(encoding="utf-8").replace("RIV-092", "RIV-999"), encoding="utf-8")
                    self.run_git(self.root, "add", "docs/development/deliveries.md")
                else:
                    path = self.root / "CHANGELOG.md"
                    path.write_text(path.read_text(encoding="utf-8").replace("## 0.32.0", "## 0.31.9"), encoding="utf-8")
                    self.run_git(self.root, "add", "CHANGELOG.md")
                self.run_git(self.root, "commit", "--amend", "--no-edit", "-q")
                amended = self.run_git(self.root, "rev-parse", "--short", "HEAD")
                before = self.snapshot()
                code, stderr = self.run_mark_released("RIV-092", "0.32.0", amended)
                self.assertEqual(code, 1, stderr)
                self.assertEqual(self.snapshot(), before)

        # 4. Commit on no branch (dangling, other unmerged branch, detached HEAD)
        for branch_case in ("dangling", "other_branch", "detached_head"):
            with self.subTest(branch_case=branch_case):
                self.setUp()
                full_sha, short_sha, _ = self.create_untagged_release_commit()
                if branch_case == "dangling":
                    self.run_git(self.root, "reset", "--hard", "-q", "HEAD^")
                elif branch_case == "other_branch":
                    self.run_git(self.root, "branch", "other-unmerged", full_sha)
                    self.run_git(self.root, "reset", "--hard", "-q", "HEAD^")
                else:
                    self.run_git(self.root, "checkout", "-q", "--detach", full_sha)
                    self.run_git(self.root, "branch", "-f", "feat/riv-092", self.commit_sha)
                before = self.snapshot()
                code, stderr = self.run_mark_released("RIV-092", "0.32.0", short_sha)
                self.assertEqual(code, 1, stderr)
                self.assertEqual(self.snapshot(), before)

    def test_existing_tag_is_never_moved_including_race_while_waiting_for_lock(self):
        full_sha, short_sha, _ = self.create_untagged_release_commit()
        real_lock = release_guard.acquire_release_lock

        @contextmanager
        def race_create_tag(*args, **kwargs):
            self.run_git(self.root, "tag", "-a", "v0.32.0", "-m", "0.32.0 — Earlier", self.base_sha)
            with real_lock(*args, **kwargs) as path:
                yield path

        with patch.object(release_guard, "acquire_release_lock", side_effect=race_create_tag):
            code, stderr = self.run_mark_released("RIV-092", "0.32.0", short_sha)
        self.assertEqual(code, 1, stderr)
        self.assertEqual(self.run_git(self.root, "rev-parse", "v0.32.0^{commit}"), self.base_sha)
        self.assertNotEqual(self.base_sha, full_sha)
        self.assertEqual(self.load_db()["writes"], [])
        self.assertEqual(self.load_db()["comments"], [])
