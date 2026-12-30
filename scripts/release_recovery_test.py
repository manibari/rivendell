"""Recovery tests for every step of release.main (normal and superseding)."""

from contextlib import redirect_stderr, redirect_stdout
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


class _SimulatedKill(BaseException):
    pass


class ReleaseRecoveryTests(unittest.TestCase):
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

    def review_comment(self, reviewer, created_at, ticket_id=None):
        items = "".join(f"- [pass] {item} — scripts/release.py:1\n" for item in sorted(pr_flow.REQUIRED))
        ticket_line = f"Ticket: {ticket_id}\n" if ticket_id else ""
        return {"body": f"Reviewer: {reviewer} (m)\n{ticket_line}{items}Verdict: pass", "created_at": created_at}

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

    def run_release(self, *extra):
        argv = ["release", "--ticket", "RIV-092", "--kind", "feature", "--title", "Release order", *extra]
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", argv), redirect_stdout(stdout), redirect_stderr(stderr):
            code = release.main()
        return code, stderr.getvalue()

    def run_mark_released(self, ticket, version, commit):
        argv = ["tickets", "mark-released", ticket, version, commit]
        stderr = io.StringIO()
        with patch.object(sys, "argv", argv), redirect_stderr(stderr):
            code = tickets.main()
        return code, stderr.getvalue()

    def prepare_supersede(self):
        code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)
        fix_sha = self.commit_file(
            "scripts/feature.py", "value = 5\n", "RIV-092 follow-up\n\nWritten by: claude (m)",
        )
        data = self.load_db()
        data["prs"][0]["headRefOid"] = fix_sha
        data["pr_commits"].append(self.pr_commit_entry(fix_sha, "2026-12-29T04:00:00Z"))
        data["pr_comments"].append(self.review_comment("codex", "2026-12-29T05:00:00Z"))
        self.save_db(data)

    def assert_release_complete(self, version, title, *, superseded=None, tickets_expected=("RIV-092",)):
        tags = self.run_git(self.root, "tag", "--list", f"v{version}").splitlines()
        self.assertEqual(tags, [f"v{version}"])
        tag_type = self.run_git(self.root, "cat-file", "-t", f"refs/tags/v{version}")
        self.assertEqual(tag_type, "tag")
        tag_msg = self.run_git(self.root, "for-each-ref", "--format=%(contents)", f"refs/tags/v{version}")
        self.assertEqual(tag_msg, f"{version} — {title}")
        deliveries = (self.root / "docs/development/deliveries.md").read_text(encoding="utf-8")
        records = [rec for _, rec in release_guard.parse_delivery_blocks(deliveries, "d", "d", "RIV-092")]
        active = [rec for rec in records if rec["version"] == version and rec.get("not_shipped") is not True]
        self.assertEqual(len(active), 1)
        for ticket in tickets_expected:
            self.assertIn(ticket, active[0]["work_ids"])
        if superseded:
            self.assertEqual(active[0]["release"].get("supersedes"), superseded)
            old = [rec for rec in records if rec["version"] == superseded]
            self.assertEqual(len(old), 1)
            self.assertTrue(old[0].get("not_shipped") is True)
        issues = {item["title"].split()[0]: item for item in self.load_db()["issues"]}
        for ticket in tickets_expected:
            self.assertIn(f"version: {version}", issues[ticket]["body"])
            self.assertIn({"name": "status:review"}, issues[ticket]["labels"])
        self.assertEqual(self.run_git(self.root, "status", "--porcelain", "--", *release.FILES, "TODOS.md"), "")
        self.assertIn(f"version: {version}", (self.root / "TODOS.md").read_text(encoding="utf-8"))
        with release_guard.acquire_release_lock(self.root, list(tickets_expected), timeout=0.05):
            pass

    def _stop_at_step(self, step, extra_args):
        real_replace = os.replace
        real_git = release.git
        real_write_issue = tickets.write_issue
        real_released = tickets.released
        real_export = tickets.export
        counts = {"replace": 0}

        def stop_replace(src, dst):
            result = real_replace(src, dst)
            if Path(dst).parent in (self.root, self.root / "docs/development") and Path(dst).name in (
                "VERSION", "CHANGELOG.md", "deliveries.md",
            ):
                counts["replace"] += 1
                if step == f"replace_{counts['replace']}":
                    raise _SimulatedKill(step)
            return result

        def stop_git(*args):
            result = real_git(*args)
            if step == "after_release_commit" and args[:2] == ("commit", "--only") and "VERSION" in args:
                raise _SimulatedKill(step)
            if step == "after_tag" and args[:2] == ("tag", "-a"):
                raise _SimulatedKill(step)
            if step == "after_todos_commit" and args[:2] == ("commit", "--only") and "TODOS.md" in args:
                raise _SimulatedKill(step)
            return result

        def stop_write_issue(path="", **fields):
            result = real_write_issue(path, **fields)
            if step == "after_issue_comment" and path.endswith("/comments"):
                raise _SimulatedKill(step)
            return result

        def stop_released(row, version, commit):
            result = real_released(row, version, commit)
            if step == "after_issue_update":
                raise _SimulatedKill(step)
            return result

        def stop_export(rows=None):
            result = real_export(rows)
            if step == "after_export":
                raise _SimulatedKill(step)
            return result

        with patch.object(os, "replace", side_effect=stop_replace), \
                patch.object(release, "git", side_effect=stop_git), \
                patch.object(tickets, "write_issue", side_effect=stop_write_issue), \
                patch.object(tickets, "released", side_effect=stop_released), \
                patch.object(tickets, "export", side_effect=stop_export):
            with self.assertRaises(_SimulatedKill):
                self.run_release(*extra_args)

    def test_every_main_step_blocks_next_release_and_recovers_cleanly(self):
        steps = (
            "replace_1",
            "replace_2",
            "replace_3",
            "after_release_commit",
            "after_tag",
            "after_issue_comment",
            "after_issue_update",
            "after_export",
            "after_todos_commit",
        )
        modes = (
            ("normal", (), "0.32.0", "Release order", None),
            ("supersede", ("--kind", "fix", "--title", "Supersede fix"), "0.32.1", "Supersede fix", "0.32.0"),
        )
        for mode, extra_args, version, title, superseded in modes:
            for step in steps:
                with self.subTest(mode=mode, step=step):
                    self.setUp()
                    if mode == "supersede":
                        self.prepare_supersede()
                    self._stop_at_step(step, extra_args)
                    stopped_snapshot = self.snapshot()

                    code, stderr = self.run_release(*extra_args)
                    self.assertEqual(code, 1, stderr)
                    self.assertEqual(self.snapshot(), stopped_snapshot)

                    if step in ("replace_1", "replace_2", "replace_3"):
                        for name in release.FILES:
                            self.assertIn(name, stderr)
                        self.assertIn("git checkout -- VERSION CHANGELOG.md docs/development/deliveries.md", stderr)
                        self.run_git(self.root, "checkout", "--", *release.FILES)
                        after_restore = self.snapshot()
                        self.run_git(self.root, "checkout", "--", *release.FILES)
                        self.assertEqual(self.snapshot(), after_restore)
                        code, stderr = self.run_release(*extra_args)
                        self.assertEqual(code, 0, stderr)
                    elif step in ("after_release_commit", "after_tag", "after_issue_comment", "after_issue_update"):
                        short_commit = self.run_git(self.root, "rev-parse", "--short", "HEAD")
                        if step != "after_issue_update":
                            self.assertIn(version, stderr)
                            self.assertIn(f"mark-released RIV-092 {version} {short_commit}", stderr)
                        if step == "after_release_commit":
                            self.assertNotIn(f"v{version}", self.run_git(self.root, "tag", "--list").splitlines())
                        code, err = self.run_mark_released("RIV-092", version, short_commit)
                        self.assertEqual(code, 0, err)
                        after_first_repair = self.snapshot()
                        code, err = self.run_mark_released("RIV-092", version, short_commit)
                        self.assertEqual(code, 0, err)
                        self.assertEqual(self.snapshot(), after_first_repair)
                        if self.run_git(self.root, "status", "--porcelain", "--", "TODOS.md"):
                            self.run_git(
                                self.root, "commit", "--only", "-m",
                                f"docs: ticket snapshot after {version}", "--", "TODOS.md",
                            )
                    elif step == "after_export":
                        self.run_git(
                            self.root, "commit", "--only", "-m",
                            f"docs: ticket snapshot after {version}", "--", "TODOS.md",
                        )
                        after_commit = self.snapshot()
                        self.assertEqual(self.run_git(self.root, "status", "--porcelain", "--", "TODOS.md"), "")
                        short_commit = self.run_git(self.root, "rev-parse", "--short", f"v{version}^{{commit}}")
                        code, err = self.run_mark_released("RIV-092", version, short_commit)
                        self.assertEqual(code, 0, err)
                        self.assertEqual(self.snapshot(), after_commit)
                    else:
                        short_commit = self.run_git(self.root, "rev-parse", "--short", f"v{version}^{{commit}}")
                        code, err = self.run_mark_released("RIV-092", version, short_commit)
                        self.assertEqual(code, 0, err)
                        self.assertEqual(self.snapshot(), stopped_snapshot)

                    self.assert_release_complete(version, title, superseded=superseded)

    def test_multi_ticket_stop_between_issues_refuses_and_recovers(self):
        sha = self.commit_file(
            "scripts/feature.py", "value = 3\n", "RIV-092 RIV-093 shared\n\nWritten by: claude (m)",
        )
        data = self.load_db()
        data["issues"].append(issue(139, "RIV-093 SECOND: Second ticket"))
        data["prs"][0]["body"] = (
            "Ticket: RIV-092, refs #137.\n"
            "Ticket: RIV-093, refs #139.\n\n"
            "## Who wrote it\nclaude (m)\n"
        )
        data["prs"][0]["headRefOid"] = sha
        data["pr_commits"] = [self.pr_commit_entry(sha, "2026-12-29T01:30:00Z")]
        data["pr_comments"] = [
            self.review_comment("codex", "2026-12-29T02:00:00Z", ticket_id="RIV-092"),
            self.review_comment("codex", "2026-12-29T02:01:00Z", ticket_id="RIV-093"),
        ]
        self.save_db(data)
        real_released = tickets.released
        calls = {"count": 0}

        def stop_after_first_ticket(row, version, commit):
            calls["count"] += 1
            result = real_released(row, version, commit)
            if calls["count"] == 1:
                raise _SimulatedKill("between_tickets")
            return result

        with patch.object(tickets, "released", side_effect=stop_after_first_ticket):
            with self.assertRaises(_SimulatedKill):
                self.run_release("--ticket", "RIV-093")

        stopped = self.snapshot()
        short_commit = self.run_git(self.root, "rev-parse", "--short", "HEAD")
        code, stderr = self.run_release("--ticket", "RIV-093")
        self.assertEqual(code, 1, stderr)
        self.assertIn("0.32.0", stderr)
        self.assertIn(f"mark-released RIV-093 0.32.0 {short_commit}", stderr)
        self.assertEqual(self.snapshot(), stopped)

        for ticket in ("RIV-092", "RIV-093"):
            code, err = self.run_mark_released(ticket, "0.32.0", short_commit)
            self.assertEqual(code, 0, err)
        after_repair = self.snapshot()
        for ticket in ("RIV-092", "RIV-093"):
            code, err = self.run_mark_released(ticket, "0.32.0", short_commit)
            self.assertEqual(code, 0, err)
        self.assertEqual(self.snapshot(), after_repair)
        self.run_git(self.root, "commit", "--only", "-m", "docs: ticket snapshot after 0.32.0", "--", "TODOS.md")
        self.assert_release_complete("0.32.0", "Release order", tickets_expected=("RIV-092", "RIV-093"))
