"""Recovery tests for every step of release.main (normal and superseding)."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shlex
import stat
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
        real_git = release.git
        real_open = os.open
        real_build = release._build_release_objects
        real_publish = release._publish_release_refs
        real_write_issue = tickets.write_issue
        real_released = tickets.released
        real_export = tickets.export
        counts = {"worktree_writes": 0}
        state = {}

        def stop_build(*args, **kwargs):
            result = real_build(*args, **kwargs)
            if step == "after_a":
                raise _SimulatedKill(step)
            return result

        def stop_publish(ticket_ids, plan, title, release_commit, tag_object):
            if step == "in_c_tag_exists":
                state["race_target"] = self.run_git(self.root, "rev-parse", "main")
                self.run_git(self.root, "tag", "-a", f"v{plan.version}", "-m", "race", state["race_target"])
            elif step == "in_c_branch_moved":
                state["moved_sha"] = self.commit_file("docs/moved.md", "moved\n", "moved branch")
            result = real_publish(ticket_ids, plan, title, release_commit, tag_object)
            if step == "after_c":
                raise _SimulatedKill(step)
            return result

        def stop_git(*args, **kwargs):
            result = real_git(*args, **kwargs)
            if step == "after_todos_commit" and args[:2] == ("commit", "--only") and "TODOS.md" in args:
                raise _SimulatedKill(step)
            return result

        def stop_open(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            if step == "in_d" and Path(path) in {self.root / name for name in release.FILES}:
                counts["worktree_writes"] += 1
                if counts["worktree_writes"] == 2:
                    os.close(fd)
                    raise _SimulatedKill(step)
            return fd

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

        with patch.object(release, "_build_release_objects", side_effect=stop_build), \
                patch.object(release, "_publish_release_refs", side_effect=stop_publish), \
                patch.object(os, "open", side_effect=stop_open), \
                patch.object(release, "git", side_effect=stop_git), \
                patch.object(tickets, "write_issue", side_effect=stop_write_issue), \
                patch.object(tickets, "released", side_effect=stop_released), \
                patch.object(tickets, "export", side_effect=stop_export):
            if step in ("in_c_tag_exists", "in_c_branch_moved"):
                code, stderr = self.run_release(*extra_args)
                state["code"] = code
                state["stderr"] = stderr
            else:
                with self.assertRaises(_SimulatedKill):
                    self.run_release(*extra_args)
        return state

    def test_every_main_step_blocks_next_release_and_recovers_cleanly(self):
        steps = (
            "after_a",
            "in_c_tag_exists",
            "in_c_branch_moved",
            "after_c",
            "in_d",
            "after_issue_comment",
            "after_issue_update",
            "after_export",
            "after_todos_commit",
        )
        modes = (
            ("normal", (), "0.32.0", "Release order", None),
            ("supersede", ("--kind", "fix", "--title", "Supersede fix"), "0.32.1", "Supersede fix", "0.32.0"),
        )
        restore_cmd = "git restore --source=HEAD --staged --worktree -- VERSION CHANGELOG.md docs/development/deliveries.md"
        for mode, extra_args, version, title, superseded in modes:
            for step in steps:
                with self.subTest(mode=mode, step=step):
                    self.setUp()
                    if mode == "supersede":
                        self.prepare_supersede()
                    before_head = self.run_git(self.root, "rev-parse", "HEAD")
                    before_tags = self.run_git(self.root, "tag", "--list").splitlines()
                    step_state = self._stop_at_step(step, extra_args)
                    stopped_snapshot = self.snapshot()

                    if step == "after_a":
                        self.assertEqual(self.run_git(self.root, "rev-parse", "HEAD"), before_head)
                        self.assertEqual(self.run_git(self.root, "tag", "--list").splitlines(), before_tags)
                        self.assertEqual(
                            self.run_git(self.root, "status", "--porcelain", "--", *release.FILES, "TODOS.md"),
                            "",
                        )
                        code, stderr = self.run_release(*extra_args)
                        self.assertEqual(code, 0, stderr)
                        after_complete = self.snapshot()
                        short_commit = self.run_git(self.root, "rev-parse", "--short", f"v{version}^{{commit}}")
                        code, err = self.run_mark_released("RIV-092", version, short_commit)
                        self.assertEqual(code, 0, err)
                        self.assertEqual(self.snapshot(), after_complete)
                        self.assert_release_complete(version, title, superseded=superseded)
                        continue

                    if step in ("in_c_tag_exists", "in_c_branch_moved"):
                        self.assertEqual(step_state["code"], 1, step_state["stderr"])
                        if step == "in_c_tag_exists":
                            self.assertEqual(self.run_git(self.root, "rev-parse", "HEAD"), before_head)
                            self.assertEqual(
                                self.run_git(self.root, "rev-parse", f"v{version}^{{commit}}"),
                                step_state["race_target"],
                            )
                        else:
                            self.assertEqual(self.run_git(self.root, "rev-parse", "HEAD"), step_state["moved_sha"])
                            self.assertNotIn(f"v{version}", self.run_git(self.root, "tag", "--list").splitlines())
                        self.assertEqual(
                            self.run_git(self.root, "status", "--porcelain", "--", *release.FILES, "TODOS.md"),
                            "",
                        )
                        code, stderr = self.run_release(*extra_args)
                        self.assertEqual(code, 1, stderr)
                        self.assertEqual(self.snapshot(), stopped_snapshot)
                        if step == "in_c_tag_exists":
                            self.run_git(self.root, "tag", "-d", f"v{version}")
                        else:
                            self.run_git(self.root, "reset", "--hard", "-q", before_head)
                        code, stderr = self.run_release(*extra_args)
                        self.assertEqual(code, 0, stderr)
                        after_complete = self.snapshot()
                        short_commit = self.run_git(self.root, "rev-parse", "--short", f"v{version}^{{commit}}")
                        code, err = self.run_mark_released("RIV-092", version, short_commit)
                        self.assertEqual(code, 0, err)
                        self.assertEqual(self.snapshot(), after_complete)
                        self.assert_release_complete(version, title, superseded=superseded)
                        continue

                    code, stderr = self.run_release(*extra_args)
                    self.assertEqual(code, 1, stderr)
                    self.assertEqual(self.snapshot(), stopped_snapshot)

                    if step in ("after_c", "in_d"):
                        self.assertIn(f"v{version}", self.run_git(self.root, "tag", "--list").splitlines())
                        self.assertEqual(
                            self.run_git(self.root, "rev-parse", f"v{version}^{{commit}}"),
                            self.run_git(self.root, "rev-parse", "HEAD"),
                        )
                        self.assertIn(restore_cmd, stderr)
                        self.run_git(self.root, "restore", "--source=HEAD", "--staged", "--worktree", "--", *release.FILES)
                        after_restore = self.snapshot()
                        self.run_git(self.root, "restore", "--source=HEAD", "--staged", "--worktree", "--", *release.FILES)
                        self.assertEqual(self.snapshot(), after_restore)
                        short_commit = self.run_git(self.root, "rev-parse", "--short", "HEAD")
                        code, stderr = self.run_release(*extra_args)
                        self.assertEqual(code, 1, stderr)
                        self.assertIn(f"mark-released RIV-092 {version} {short_commit}", stderr)
                        code, err = self.run_mark_released("RIV-092", version, short_commit)
                        self.assertEqual(code, 0, err)
                        after_first_repair = self.snapshot()
                        code, err = self.run_mark_released("RIV-092", version, short_commit)
                        self.assertEqual(code, 0, err)
                        self.assertEqual(self.snapshot(), after_first_repair)
                        self.run_git(
                            self.root, "commit", "--only", "-m",
                            f"docs: ticket snapshot after {version}", "--", "TODOS.md",
                        )
                    elif step in ("after_issue_comment", "after_issue_update"):
                        short_commit = self.run_git(self.root, "rev-parse", "--short", "HEAD")
                        if step != "after_issue_update":
                            self.assertIn(version, stderr)
                            self.assertIn(f"mark-released RIV-092 {version} {short_commit}", stderr)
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

    def test_step_d_keeps_person_edit_and_symlink_and_exits_3_with_recovery(self):
        # Case 1: person edits VERSION after local checks (before step d).
        real_publish = release._publish_release_refs
        edited_version = "9.9.9\n"

        def edit_after_c(*args, **kwargs):
            result = real_publish(*args, **kwargs)
            (self.root / "VERSION").write_text(edited_version, encoding="utf-8")
            return result

        with patch.object(release, "_publish_release_refs", side_effect=edit_after_c):
            code, stderr = self.run_release()
        short_commit = self.run_git(self.root, "rev-parse", "--short", "v0.32.0^{commit}")
        self.assertEqual(code, 3, stderr)
        self.assertIn("VERSION", stderr)
        self.assertIn(f"mark-released RIV-NNN 0.32.0 {short_commit}", stderr)
        self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8"), edited_version)
        self.assertIn("## 0.32.0 — Release order", (self.root / "CHANGELOG.md").read_text(encoding="utf-8"))
        self.assertEqual(self.run_git(self.root, "diff", "--cached", "--name-only", "--", *release.FILES), "")
        code, err = self.run_mark_released("RIV-092", "0.32.0", short_commit)
        self.assertEqual(code, 0, err)
        after_repair = self.snapshot()
        code, err = self.run_mark_released("RIV-092", "0.32.0", short_commit)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.snapshot(), after_repair)
        self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8"), edited_version)

        # Case 2: person replaces CHANGELOG.md with a symlink after local checks (before step d).
        self.setUp()
        external = self.temp / "external-changelog.md"
        external.write_text("keep external\n", encoding="utf-8")

        def symlink_after_c(*args, **kwargs):
            result = real_publish(*args, **kwargs)
            target = self.root / "CHANGELOG.md"
            target.unlink()
            target.symlink_to(external)
            return result

        with patch.object(release, "_publish_release_refs", side_effect=symlink_after_c):
            code, stderr = self.run_release()
        self.assertEqual(code, 3, stderr)
        self.assertIn("CHANGELOG.md", stderr)
        self.assertEqual(external.read_text(encoding="utf-8"), "keep external\n")
        self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8"), "0.32.0\n")

    def _run_printed_recovery(self, stderr, ticket_ids=("RIV-092",)):
        ran = []
        for line in stderr.splitlines():
            _, sep, command = line.partition(": ")
            if not sep:
                continue
            if command.startswith("git restore ") or command.startswith("git commit "):
                result = subprocess.run(
                    shlex.split(command), cwd=self.root, text=True, capture_output=True,
                )
                self.assertEqual(result.returncode, 0, f"{command}\n{result.stderr}")
                ran.append(command)
            elif command.startswith("python3 scripts/tickets.py mark-released "):
                parts = shlex.split(command)
                self.assertEqual(len(parts), 6, command)
                _, _, _, placeholder, version, commit = parts
                self.assertEqual(placeholder, "RIV-NNN")
                for ticket in ticket_ids:
                    code, err = self.run_mark_released(ticket, version, commit)
                    self.assertEqual(code, 0, err)
                ran.append(command)
        return ran

    def test_worktree_sync_failure_recovery_commands_restore_cleanly_and_keep_person_edit(self):
        all_files = " ".join(release.FILES)
        # 1. Injected failure in each file (both update-index and atomic write), no person edit.
        for stage in ("update-index", "replace"):
            for target_file in release.FILES:
                with self.subTest(stage=stage, target_file=target_file):
                    self.setUp()
                    real_git = release.git
                    real_replace = os.replace

                    def fail_git(*args, **kwargs):
                        if (
                            stage == "update-index"
                            and not kwargs.get("env")
                            and args[:2] == ("update-index", "--cacheinfo")
                            and args[2].endswith(f",{target_file}")
                        ):
                            raise ValueError(f"injected update-index failure on {target_file}")
                        return real_git(*args, **kwargs)

                    def fail_replace(src, dst):
                        if stage == "replace" and Path(dst) == self.root / target_file:
                            raise OSError(f"injected replace failure on {target_file}")
                        return real_replace(src, dst)

                    with patch.object(release, "git", side_effect=fail_git), \
                            patch.object(os, "replace", side_effect=fail_replace):
                        code, stderr = self.run_release()
                    self.assertEqual(code, 3, stderr)
                    self.assertIn(
                        f"git restore --source=HEAD --staged --worktree -- {all_files}",
                        stderr,
                    )
                    self.assertNotIn("git restore --source=HEAD --staged -- ", stderr)
                    self.assertNotIn("保留副本", stderr)
                    ran = self._run_printed_recovery(stderr)
                    self.assertEqual(len(ran), 3, stderr)
                    status_lines = [
                        line for line in self.run_git(self.root, "status", "--porcelain").splitlines()
                        if not line.endswith(("fake-gh", "fake.json"))
                    ]
                    self.assertEqual(status_lines, [])
                    self.assert_release_complete("0.32.0", "Release order")

        # 2. Person edits each file + injected failure: safe files restored, changed file index-only, edit kept.
        edits = {
            "VERSION": "9.9.9\n",
            "CHANGELOG.md": "# Person changelog edit\n",
            "docs/development/deliveries.md": "# Person deliveries edit\n",
        }
        for edited_file, edited_text in edits.items():
            with self.subTest(edited_file=edited_file):
                self.setUp()
                real_publish = release._publish_release_refs
                real_git = release.git
                other_files = [name for name in release.FILES if name != edited_file]
                fail_target = other_files[-1]

                def edit_after_publish(*args, **kwargs):
                    result = real_publish(*args, **kwargs)
                    (self.root / edited_file).write_text(edited_text, encoding="utf-8")
                    return result

                def fail_index(*args, **kwargs):
                    if (
                        not kwargs.get("env")
                        and args[:2] == ("update-index", "--cacheinfo")
                        and args[2].endswith(f",{fail_target}")
                    ):
                        raise ValueError(f"injected failure on {fail_target}")
                    return real_git(*args, **kwargs)

                with patch.object(release, "_publish_release_refs", side_effect=edit_after_publish), \
                        patch.object(release, "git", side_effect=fail_index):
                    code, stderr = self.run_release()
                self.assertEqual(code, 3, stderr)
                self.assertIn(edited_file, stderr)
                self.assertIn("保留副本", stderr)
                self.assertIn(
                    f"git restore --source=HEAD --staged --worktree -- {' '.join(other_files)}",
                    stderr,
                )
                self.assertIn(f"git restore --source=HEAD --staged -- {edited_file}", stderr)
                ran = self._run_printed_recovery(stderr)
                self.assertEqual(len(ran), 4, stderr)
                self.assertEqual(self.run_git(self.root, "diff", "--cached", "--name-only"), "")
                self.assertEqual(
                    self.run_git(self.root, "status", "--porcelain", "--", *other_files, "TODOS.md"),
                    "",
                )
                self.assertEqual((self.root / edited_file).read_text(encoding="utf-8"), edited_text)

        # 3. Other failures (after worktree sync) keep the present recovery text without git restore.
        self.setUp()
        with patch.object(tickets, "released", side_effect=ValueError("issue write failed")):
            code, stderr = self.run_release()
        self.assertEqual(code, 3, stderr)
        self.assertNotIn("git restore", stderr)
        self.assertIn("mark-released RIV-NNN 0.32.0", stderr)

    def test_sync_worktree_hard_link_mode_and_interrupted_write(self):
        # 1. Hard link keeps old content of other name and mode is preserved with no temp files left.
        os.chmod(self.root / "VERSION", 0o640)
        hardlink_copy = self.temp / "VERSION.hardlink"
        os.link(self.root / "VERSION", hardlink_copy)
        code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)
        self.assertEqual((self.root / "VERSION").read_text(encoding="utf-8"), "0.32.0\n")
        self.assertEqual(hardlink_copy.read_text(encoding="utf-8"), "0.31.0\n")
        self.assertEqual(stat.S_IMODE((self.root / "VERSION").stat().st_mode), 0o640)
        leftovers = [
            entry.name for directory in (self.root, self.root / "docs/development")
            for entry in directory.iterdir() if entry.name.endswith(".tmp")
        ]
        self.assertEqual(leftovers, [])

    def test_plan_release_restore_command_only_for_stopped_release_leftover(self):
        restore_cmd = (
            "git restore --source=HEAD --staged --worktree -- "
            "VERSION CHANGELOG.md docs/development/deliveries.md"
        )
        for step in ("after_c", "in_d"):
            with self.subTest(leftover_step=step):
                self.setUp()
                self._stop_at_step(step, ())
                code, stderr = self.run_release()
                self.assertEqual(code, 1, stderr)
                self.assertIn(restore_cmd, stderr)
                self.run_git(self.root, *restore_cmd.split()[1:])
                self.assertEqual(self.run_git(self.root, "status", "--porcelain", "--untracked-files=no"), "")

        for head_kind in ("branch", "release_commit"):
            for name in release.FILES:
                for staged in (False, True):
                    with self.subTest(head_kind=head_kind, file=name, staged=staged):
                        self.setUp()
                        if head_kind == "release_commit":
                            self._stop_at_step("after_c", ())
                            self.run_git(
                                self.root, "restore", "--source=HEAD", "--staged", "--worktree",
                                "--", *release.FILES,
                            )
                        path = self.root / name
                        original = path.read_text(encoding="utf-8")
                        edited = "9.9.9\n" if name == "VERSION" else original + "\n# unrelated edit\n"
                        path.write_text(edited, encoding="utf-8")
                        if staged:
                            self.run_git(self.root, "add", name)
                        before = self.snapshot()
                        code, stderr = self.run_release()
                        self.assertEqual(code, 1, stderr)
                        self.assertIn(name, stderr)
                        self.assertNotIn("git restore", stderr)
                        self.assertNotIn("git checkout", stderr)
                        self.assertNotIn("git reset", stderr)
                        self.assertEqual(self.snapshot(), before)
                        self.assertEqual(path.read_text(encoding="utf-8"), edited)

                        if head_kind == "release_commit" and staged:
                            self.run_git(self.root, "restore", "--source=HEAD", "--worktree", "--", name)
                            code, stderr = self.run_release()
                            self.assertEqual(code, 1, stderr)
                            self.assertIn(name, stderr)
                            self.assertNotIn("git restore", stderr)

        # 2. Interrupted write during temp file write leaves old complete file and no temp file.
        self.setUp()
        old_changelog = (self.root / "CHANGELOG.md").read_text(encoding="utf-8")
        real_fdopen = os.fdopen
        write_state = {"count": 0}

        class _InterruptingWriter:
            def __init__(self, inner):
                self._inner = inner

            def __enter__(self):
                self._inner.__enter__()
                return self

            def __exit__(self, exc_type, exc, tb):
                return self._inner.__exit__(exc_type, exc, tb)

            def write(self, text):
                self._inner.write(text[:10])
                self._inner.flush()
                raise OSError("interrupted write")

        def interrupting_fdopen(fd, mode="r", *args, **kwargs):
            handle = real_fdopen(fd, mode, *args, **kwargs)
            if "w" in mode:
                write_state["count"] += 1
                if write_state["count"] == 2:
                    return _InterruptingWriter(handle)
            return handle

        with patch.object(os, "fdopen", side_effect=interrupting_fdopen):
            code, stderr = self.run_release()
        self.assertEqual(code, 3, stderr)
        self.assertEqual((self.root / "CHANGELOG.md").read_text(encoding="utf-8"), old_changelog)
        leftovers = [
            entry.name for directory in (self.root, self.root / "docs/development")
            for entry in directory.iterdir() if entry.name.endswith(".tmp")
        ]
        self.assertEqual(leftovers, [])

    def test_plan_release_refuses_duplicate_proposed_version_in_ledger_or_changelog(self):
        cases = (
            (
                "ledger_other_ticket",
                "docs/development/deliveries.md",
                '# Deliveries\n\n'
                '```json\n{"version": "0.31.0", "delivered_on": "2026-12-28", '
                '"verified_on": null, "work_ids": ["RIV-067"]}\n```\n\n'
                '```json\n{"version": "0.32.0", "delivered_on": "2026-12-29", '
                '"verified_on": null, "work_ids": ["RIV-999"]}\n```\n',
                "deliveries.md",
            ),
            (
                "ledger_not_shipped",
                "docs/development/deliveries.md",
                '# Deliveries\n\n'
                '```json\n{"version": "0.31.0", "delivered_on": "2026-12-28", '
                '"verified_on": null, "work_ids": ["RIV-067"]}\n```\n\n'
                '```json\n{"version": "0.32.0", "not_shipped": true, '
                '"work_ids": ["RIV-092"]}\n```\n',
                "deliveries.md",
            ),
            (
                "changelog_heading",
                "CHANGELOG.md",
                "# Changelog\n\n## Unreleased\n\n## 0.32.0 — Existing — 2026-12-29\n\n"
                "- RIV-999 existing\n\n## 0.31.0 — Base — 2026-12-28\n\n- RIV-067 BASE: Base\n",
                "CHANGELOG.md",
            ),
        )
        for case_name, relative, content, expected_token in cases:
            with self.subTest(case=case_name):
                self.setUp()
                new_sha = self.commit_file(relative, content, f"RIV-092 {case_name}\n\nWritten by: claude (m)")
                db = self.load_db()
                db["prs"][0]["headRefOid"] = new_sha
                db["pr_commits"].append(self.pr_commit_entry(new_sha, "2026-12-29T01:30:00Z"))
                self.save_db(db)
                before = self.snapshot()
                code, stderr = self.run_release()
                self.assertEqual(code, 1, stderr)
                self.assertIn("0.32.0", stderr)
                self.assertIn(expected_token, stderr)
                self.assertEqual(self.snapshot(), before)
