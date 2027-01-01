"""Rule 1 (issue vs delivery version), strict mark-released verification, titles, and tree preservation tests."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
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

    def test_mark_released_requires_matching_tag_commit_and_delivery_record(self):
        code, stderr = self.run_release(env={"FAKE_GH_FAIL": "issue_write"})
        self.assertEqual(code, 3, stderr)
        release_full = self.run_git(self.root, "rev-parse", "v0.32.0^{commit}")
        release_short = self.run_git(self.root, "rev-parse", "--short", release_full)
        other_short = self.run_git(self.root, "rev-parse", "--short", self.base_sha)

        # 1. Tag on a different commit is refused and existing tag is never moved.
        with self.subTest(case="tag_on_different_commit"):
            self.run_git(self.root, "tag", "-f", "-a", "v0.32.0", "-m", "0.32.0 — Other", self.base_sha)
            before = self.snapshot()
            code, err = self.run_mark_released("RIV-092", "0.32.0", release_short)
            self.assertEqual(code, 1, err)
            self.assertIn("v0.32.0", err)
            self.assertEqual(self.run_git(self.root, "rev-parse", "v0.32.0^{commit}"), self.base_sha)
            self.assertEqual(self.snapshot(), before)
            self.run_git(self.root, "tag", "-f", "-a", "v0.32.0", "-m", "0.32.0 — Release order", release_full)

        # 2. Given commit differs from tagged commit is refused.
        with self.subTest(case="given_commit_differs_from_tag"):
            before = self.snapshot()
            code, err = self.run_mark_released("RIV-092", "0.32.0", other_short)
            self.assertEqual(code, 1, err)
            self.assertIn("v0.32.0", err)
            self.assertEqual(self.snapshot(), before)

        # 3. Missing tag is refused and mark-released never creates a tag.
        with self.subTest(case="missing_tag_never_created"):
            self.run_git(self.root, "tag", "-d", "v0.32.0")
            before = self.snapshot()
            code, err = self.run_mark_released("RIV-092", "0.32.0", release_short)
            self.assertEqual(code, 1, err)
            self.assertIn("v0.32.0", err)
            self.assertNotIn("v0.32.0", self.run_git(self.root, "tag", "--list").splitlines())
            self.assertEqual(self.snapshot(), before)

        # 4. Tagged commit whose delivery record does not name the ticket (or is not_shipped) is refused.
        for record_case, payload in (
            ("other_ticket", '{"version": "0.32.0", "work_ids": ["RIV-999"]}'),
            ("other_version", '{"version": "0.31.9", "work_ids": ["RIV-092"]}'),
            ("not_shipped", '{"version": "0.32.0", "work_ids": ["RIV-092"], "not_shipped": true}'),
        ):
            with self.subTest(case=record_case):
                bad_sha = self.commit_file(
                    "docs/development/deliveries.md",
                    f"# Deliveries\n\n```json\n{payload}\n```\n",
                    f"bad record {record_case}",
                )
                bad_short = self.run_git(self.root, "rev-parse", "--short", bad_sha)
                self.run_git(self.root, "tag", "-f", "-a", "v0.32.0", "-m", "0.32.0 — Bad", bad_sha)
                before = self.snapshot()
                code, err = self.run_mark_released("RIV-092", "0.32.0", bad_short)
                self.assertEqual(code, 1, err)
                self.assertIn("RIV-092", err)
                self.assertEqual(self.snapshot(), before)

        # 5. Valid tag + commit succeeds, and even when already in review a mismatched commit is still refused.
        self.run_git(self.root, "tag", "-f", "-a", "v0.32.0", "-m", "0.32.0 — Release order", release_full)
        code, err = self.run_mark_released("RIV-092", "0.32.0", release_short)
        self.assertEqual(code, 0, err)
        after_ok = self.snapshot()
        code, err = self.run_mark_released("RIV-092", "0.32.0", release_short)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.snapshot(), after_ok)
        code, err = self.run_mark_released("RIV-092", "0.32.0", other_short)
        self.assertEqual(code, 1, err)
        self.assertEqual(self.snapshot(), after_ok)

    def test_invalid_titles_refused_before_anything_including_dry_run(self):
        bad_titles = ("", "   ", "\t  ", "Line 1\nLine 2", "Trailing\n", "Line 1\rLine 2", "Line 1\r\nLine 2")
        for title in bad_titles:
            for dry_run in (False, True):
                with self.subTest(title=title, dry_run=dry_run):
                    before = self.snapshot()
                    self.safety.reset_mock()
                    extra = ["--title", title] + (["--dry-run"] if dry_run else [])
                    with patch.object(release, "git", side_effect=AssertionError("git must not run")), \
                            patch.object(tickets, "read_tickets", side_effect=AssertionError("tickets must not run")):
                        code, stderr = self.run_release(*extra)
                    self.assertEqual(code, 1, stderr)
                    self.assertIn("標題", stderr)
                    self.safety.assert_not_called()
                    self.assertEqual(self.snapshot(), before)

    def test_release_tree_preserves_file_mode_and_other_files(self):
        os.chmod(self.root / "VERSION", 0o755)
        tool = self.root / "scripts/tool.sh"
        tool.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
        os.chmod(tool, 0o755)
        keep = self.root / "docs/notes/keep.md"
        keep.parent.mkdir(parents=True, exist_ok=True)
        keep.write_text("unchanged note\n", encoding="utf-8")
        self.run_git(self.root, "add", "VERSION", "scripts/tool.sh", "docs/notes/keep.md")
        self.run_git(self.root, "commit", "-qm", "RIV-092 modes\n\nWritten by: claude (m)")
        reviewed_sha = self.run_git(self.root, "rev-parse", "HEAD")
        data = self.load_db()
        data["prs"][0]["headRefOid"] = reviewed_sha
        data["pr_commits"].append(self.pr_commit_entry(reviewed_sha, "2026-12-29T01:30:00Z"))
        data["pr_comments"] = [self.review_comment("codex", "2026-12-29T02:00:00Z")]
        self.save_db(data)
        scratch = self.root / "docs/scratch.md"
        scratch.write_text("staged unrelated\n", encoding="utf-8")
        self.run_git(self.root, "add", "docs/scratch.md")

        before_tree = dict(
            line.split("\t", 1)[::-1]
            for line in self.run_git(self.root, "ls-tree", "-r", reviewed_sha).splitlines()
        )
        code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)
        release_sha = self.run_git(self.root, "rev-parse", "v0.32.0^{commit}")
        after_tree = dict(
            line.split("\t", 1)[::-1]
            for line in self.run_git(self.root, "ls-tree", "-r", release_sha).splitlines()
        )
        self.assertEqual(set(after_tree), set(before_tree))
        for path, meta in before_tree.items():
            if path in release.FILES:
                self.assertEqual(after_tree[path].split()[0], meta.split()[0], path)
            else:
                self.assertEqual(after_tree[path], meta, path)
        self.assertEqual(after_tree["VERSION"].split()[0], "100755")
        self.assertEqual(stat.S_IMODE(os.lstat(self.root / "VERSION").st_mode), 0o755)
        self.assertIn("docs/scratch.md", self.run_git(self.root, "diff", "--cached", "--name-only").splitlines())

    def _add_second_worktree(self, branch_name, pr_number, file_rel, content):
        worktree = self.temp / branch_name.replace("/", "-")
        self.run_git(self.root, "worktree", "add", "-q", "-b", branch_name, str(worktree), "main")
        target = worktree / file_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        self.run_git(worktree, "add", file_rel)
        self.run_git(worktree, "commit", "-qm", "RIV-092 second worktree\n\nWritten by: claude (m)")
        sha = self.run_git(worktree, "rev-parse", "HEAD")
        data = self.load_db()
        data["prs"].append({
            "number": pr_number,
            "head": branch_name,
            "state": "OPEN",
            "body": "Ticket: RIV-092, refs #137.\n\n## Who wrote it\nclaude (m)\n",
            "headRefOid": sha,
        })
        data.setdefault("pr_commits_by_pr", {})[str(pr_number)] = [
            self.pr_commit_entry(sha, "2026-12-29T01:15:00Z"),
        ]
        self.save_db(data)
        return worktree, sha

    def _run_release_in(self, worktree, *extra, env=None):
        argv = ["release", "--ticket", "RIV-092", *extra]
        stdout, stderr = io.StringIO(), io.StringIO()
        env_ctx = patch.dict(os.environ, env) if env else contextmanager(lambda: (yield))()
        with env_ctx, \
                patch.object(release, "ROOT", worktree), \
                patch.object(tickets, "ROOT", worktree), \
                patch.object(tickets, "LEDGER", worktree / "docs/development/deliveries.md"), \
                patch.object(check_version, "ROOT", worktree), \
                patch.object(sys, "argv", argv), \
                redirect_stdout(stdout), \
                redirect_stderr(stderr):
            code = release.main()
        return code, stderr.getvalue()

    def test_other_worktree_tagged_before_issue_update_refuses_different_kind(self):
        cases = (
            ("feature_then_fix", "feature", "0.32.0", "fix", "0.31.1"),
            ("fix_then_feature", "fix", "0.31.1", "feature", "0.32.0"),
        )
        for label, first_kind, first_ver, second_kind, second_ver in cases:
            with self.subTest(case=label):
                self.setUp()
                wt2, _ = self._add_second_worktree("fix/riv-092-wt2", 139, "scripts/other.py", "other = 1\n")
                code, stderr = self._run_release_in(
                    self.root, "--kind", first_kind, "--title", "First wt",
                    env={"FAKE_GH_FAIL": "issue_write"},
                )
                self.assertEqual(code, 3, stderr)
                self.assertIn("version: -", self.load_db()["issues"][0]["body"])
                short_commit = self.run_git(self.root, "rev-parse", "--short", f"v{first_ver}^{{commit}}")
                self.safety.reset_mock()

                code2, stderr2 = self._run_release_in(
                    wt2, "--kind", second_kind, "--title", "Second wt",
                )
                self.assertEqual(code2, 1, stderr2)
                self.safety.assert_not_called()
                self.assertIn(first_ver, stderr2)
                self.assertIn(f"mark-released RIV-092 {first_ver} {short_commit}", stderr2)
                tags = self.run_git(self.root, "tag", "--list").splitlines()
                self.assertIn(f"v{first_ver}", tags)
                self.assertNotIn(f"v{second_ver}", tags)

    def test_two_worktrees_same_ticket_concurrent_feature_and_fix_creates_one_version(self):
        self.assertEqual(release_guard.LOCK_TIMEOUT_SECONDS, 60.0)
        wt2, _ = self._add_second_worktree("fix/riv-092-concurrent", 139, "scripts/other.py", "other = 1\n")
        repo_source = Path(__file__).resolve().parents[1]
        second_ready = self.temp / "second-ready.flag"
        first_in_issue = self.temp / "first-in-issue.flag"
        second_waiting = self.temp / "second-waiting.flag"
        allow_first_finish = self.temp / "allow-first.flag"
        worker_code = """
import fcntl, os, sys, time
from pathlib import Path
from unittest.mock import patch
repo_source, worktree, kind, role = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4]
ready_flag, first_flag, second_flag, go_flag = (
    Path(sys.argv[5]), Path(sys.argv[6]), Path(sys.argv[7]), Path(sys.argv[8])
)
sys.path.insert(0, str(repo_source))
from scripts import check_version, pr_flow, release, release_guard, tickets

lock_path = release_guard.resolve_lock_path(worktree)

def assert_lock_held():
    fd = os.open(lock_path, os.O_RDWR)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        fcntl.flock(fd, fcntl.LOCK_UN)
        raise AssertionError("expected release lock to be held during post-tag issue/snapshot steps")
    finally:
        os.close(fd)

real_released = tickets.released
real_export = tickets.export
real_acquire = release_guard.acquire_release_lock
real_git = release.git

def wait_for(flag_path, label):
    deadline = time.monotonic() + 15.0
    while not flag_path.exists():
        if time.monotonic() > deadline:
            raise RuntimeError(f"timed out waiting for {label}")
        time.sleep(0.01)

def synced_safety(*args, **kwargs):
    if role == "second":
        ready_flag.write_text("ready", encoding="utf-8")
    else:
        wait_for(ready_flag, "ready_flag")

def wrapped_released(row, version, commit):
    assert_lock_held()
    if role == "first":
        first_flag.write_text("in-released", encoding="utf-8")
        wait_for(go_flag, "go_flag")
    return real_released(row, version, commit)

def wrapped_export(*args, **kwargs):
    assert_lock_held()
    return real_export(*args, **kwargs)

def wrapped_git(*args, **kwargs):
    if args[:2] == ("commit", "--only") and "TODOS.md" in args:
        assert_lock_held()
    return real_git(*args, **kwargs)

def wrapped_acquire(*args, **kwargs):
    if role == "second":
        wait_for(first_flag, "first_flag")
        second_flag.write_text("waiting", encoding="utf-8")
    return real_acquire(*args, **kwargs)

argv = ["release", "--ticket", "RIV-092", "--kind", kind, "--title", f"Concurrent {kind}"]
with patch.object(release, "ROOT", worktree), \\
        patch.object(tickets, "ROOT", worktree), \\
        patch.object(tickets, "LEDGER", worktree / "docs/development/deliveries.md"), \\
        patch.object(check_version, "ROOT", worktree), \\
        patch.object(pr_flow, "current_repo", return_value=pr_flow.RIVENDELL), \\
        patch.object(release.release_safety, "require_pass", side_effect=synced_safety), \\
        patch.object(release, "git", side_effect=wrapped_git), \\
        patch.object(tickets, "released", side_effect=wrapped_released), \\
        patch.object(tickets, "export", side_effect=wrapped_export), \\
        patch.object(release_guard, "acquire_release_lock", side_effect=wrapped_acquire), \\
        patch("sys.argv", argv):
    raise SystemExit(release.main())
"""
        env = {**os.environ, "SK_GH_BIN": str(self.binary), "FAKE_GH_DB": str(self.db)}
        proc1 = subprocess.Popen(
            [sys.executable, "-c", worker_code, str(repo_source), str(self.root), "feature", "first",
             str(second_ready), str(first_in_issue), str(second_waiting), str(allow_first_finish)],
            env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        proc2 = subprocess.Popen(
            [sys.executable, "-c", worker_code, str(repo_source), str(wt2), "fix", "second",
             str(second_ready), str(first_in_issue), str(second_waiting), str(allow_first_finish)],
            env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 15.0
            while not second_waiting.exists():
                self.assertLess(time.monotonic(), deadline, "second worker did not reach lock wait")
                time.sleep(0.01)
            time.sleep(0.1)
            self.assertIsNone(proc2.poll(), "second worker must remain blocked while first holds lock")
            allow_first_finish.write_text("go", encoding="utf-8")
            out1, err1 = proc1.communicate(timeout=20)
            out2, err2 = proc2.communicate(timeout=20)
        finally:
            for proc in (proc1, proc2):
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
        self.assertEqual(proc1.returncode, 0, f"proc1 failed: {out1}\n{err1}")
        self.assertEqual(proc2.returncode, 1, f"proc2 should be refused: {out2}\n{err2}")
        new_tags = sorted(set(self.run_git(self.root, "tag", "--list").splitlines()) - {"v0.31.0"})
        self.assertEqual(new_tags, ["v0.32.0"])

    def test_superseded_and_returned_cases_work_with_newer_local_tags(self):
        # 1. Superseded: v0.32.0 -> v0.32.1 -> v0.32.2 (old tags stay, newer tag marks old not_shipped).
        code, stderr = self.run_release()
        self.assertEqual(code, 0, stderr)
        for idx, ver in enumerate(("0.32.1", "0.32.2"), start=1):
            sha = self.commit_file(
                "scripts/feature.py", f"value = {idx + 10}\n", f"RIV-092 sup {idx}\n\nWritten by: claude (m)",
            )
            data = self.load_db()
            data["prs"][0]["headRefOid"] = sha
            data["pr_commits"].append(self.pr_commit_entry(sha, f"2026-12-29T0{idx + 2}:00:00Z"))
            data["pr_comments"].append(self.review_comment("codex", f"2026-12-29T0{idx + 2}:30:00Z"))
            self.save_db(data)
            code, stderr = self.run_release("--kind", "fix", "--title", f"Supersede {ver}")
            self.assertEqual(code, 0, stderr)
            self.assertIn(f"v{ver}", self.run_git(self.root, "tag", "--list").splitlines())

        # 2. Returned: two consecutive returned releases while origin/main stays at 0.31.0.
        self.setUp()
        code, stderr = self.run_release("--kind", "fix", "--title", "First returned")
        self.assertEqual(code, 0, stderr)
        for idx, expected_ver in enumerate(("0.32.0", "0.32.1"), start=1):
            data = self.load_db()
            data["issues"][0]["labels"] = [{"name": "status:in-progress"}]
            self.save_db(data)
            sha = self.commit_file(
                "scripts/feature.py", f"value = {idx + 20}\n", f"RIV-092 ret {idx}\n\nWritten by: claude (m)",
            )
            data = self.load_db()
            data["prs"][0]["headRefOid"] = sha
            data["pr_commits"].append(self.pr_commit_entry(sha, f"2026-12-29T0{idx + 3}:00:00Z"))
            data["pr_comments"].append(self.review_comment("codex", f"2026-12-29T0{idx + 3}:30:00Z"))
            self.save_db(data)
            kind = "feature" if idx == 1 else "fix"
            code, stderr = self.run_release("--kind", kind, "--title", f"Returned {expected_ver}")
            self.assertEqual(code, 0, stderr)
            self.assertIn(f"v{expected_ver}", self.run_git(self.root, "tag", "--list").splitlines())

    def test_newer_tag_reader_uses_two_git_calls_handles_utf8_and_respects_timeout(self):
        base = self.run_git(self.root, "rev-parse", "main")
        for ver in ("0.32.0", "0.33.0", "0.34.0"):
            self.run_git(self.root, "checkout", "-q", "--detach", base)
            (self.root / "docs/development/deliveries.md").write_text(
                '# 交付紀錄\n\n```json\n'
                f'{{"version": "{ver}", "title": "繁體中文測試", "work_ids": ["RIV-999"]}}\n```\n',
                encoding="utf-8",
            )
            self.run_git(self.root, "add", "docs/development/deliveries.md")
            self.run_git(self.root, "commit", "-qm", f"tag {ver}")
            self.run_git(self.root, "tag", "-a", f"v{ver}", "-m", f"{ver} — 繁體中文")
        self.run_git(self.root, "checkout", "-q", "feat/riv-092")

        git_calls = []
        bytes_calls = []
        real_git = release.git
        real_git_bytes = release.git_bytes

        def spy_git(*args, **kwargs):
            git_calls.append(args[0] if args else "")
            return real_git(*args, **kwargs)

        def spy_git_bytes(*args, **kwargs):
            bytes_calls.append(args[:2])
            return real_git_bytes(*args, **kwargs)

        records, _ = release_guard.read_tag_deliveries(
            self.root, "RIV-092", git_fn=spy_git, git_bytes_fn=spy_git_bytes,
        )
        self.assertEqual(git_calls, ["for-each-ref"])
        self.assertEqual(bytes_calls, [("cat-file", "--batch")])
        self.assertEqual(
            {rec["version"] for _, rec in records},
            {"0.31.0", "0.32.0", "0.33.0", "0.34.0"},
        )

        real_subproc_run = subprocess.run

        def wrapped_run(cmd, *run_args, **run_kwargs):
            if isinstance(cmd, list) and cmd[:3] == ["git", "cat-file", "--batch"]:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=0.05)
            return real_subproc_run(cmd, *run_args, **run_kwargs)

        with patch.object(release.subprocess, "run", side_effect=wrapped_run):
            args = type("Args", (), {
                "ticket": ["RIV-092"], "kind": "feature", "title": "Timeout test", "deployed": None,
            })()
            with self.assertRaises(tickets.TicketsUnreadable) as ctx:
                release.plan_release_in_lock(args, timeout=0.05)
        self.assertIn("逾時", str(ctx.exception))

    def test_older_patch_tag_after_main_minor_release_refuses_and_not_shipped_excluded(self):
        base = self.run_git(self.root, "rev-parse", "main")
        self.run_git(self.root, "checkout", "-q", "--detach", base)
        (self.root / "VERSION").write_text("0.31.1\n", encoding="utf-8")
        (self.root / "docs/development/deliveries.md").write_text(
            '# Deliveries\n\n'
            '```json\n{"version": "0.31.0", "delivered_on": "2026-12-28", '
            '"verified_on": null, "work_ids": ["RIV-067"]}\n```\n\n'
            '```json\n{"version": "0.31.1", "delivered_on": "2026-12-29", '
            '"verified_on": null, "work_ids": ["RIV-092"]}\n```\n',
            encoding="utf-8",
        )
        self.run_git(self.root, "add", "VERSION", "docs/development/deliveries.md")
        self.run_git(self.root, "commit", "-qm", "release: 0.31.1 — Stopped patch")
        patch_short = self.run_git(self.root, "rev-parse", "--short", "HEAD")
        self.run_git(self.root, "tag", "-a", "v0.31.1", "-m", "0.31.1 — Stopped patch")

        self.run_git(self.root, "checkout", "-q", "main")
        (self.root / "VERSION").write_text("0.32.0\n", encoding="utf-8")
        (self.root / "CHANGELOG.md").write_text(
            "# Changelog\n\n## Unreleased\n\n"
            "## 0.32.0 — Other feature — 2026-12-29\n\n- RIV-099 OTHER: Other\n\n"
            "## 0.31.0 — Base — 2026-12-28\n\n- RIV-067 BASE: Base\n",
            encoding="utf-8",
        )
        (self.root / "docs/development/deliveries.md").write_text(
            '# Deliveries\n\n'
            '```json\n{"version": "0.31.0", "delivered_on": "2026-12-28", '
            '"verified_on": null, "work_ids": ["RIV-067"]}\n```\n\n'
            '```json\n{"version": "0.32.0", "delivered_on": "2026-12-29", '
            '"verified_on": null, "work_ids": ["RIV-099"]}\n```\n',
            encoding="utf-8",
        )
        self.run_git(self.root, "add", "VERSION", "CHANGELOG.md", "docs/development/deliveries.md")
        self.run_git(self.root, "commit", "-qm", "release: 0.32.0 — Other feature")
        self.run_git(self.root, "tag", "-a", "v0.32.0", "-m", "0.32.0 — Other feature")
        self.run_git(self.root, "push", "-q", "origin", "main", "refs/tags/v0.32.0")

        self.run_git(self.root, "checkout", "-qB", "feat/riv-092", "main")
        new_head = self.commit_file(
            "scripts/feature.py", "value = 3\n", "RIV-092 work\n\nWritten by: claude (m)",
        )
        db = self.load_db()
        db["prs"][0]["headRefOid"] = new_head
        db["pr_commits"] = [self.pr_commit_entry(new_head, "2026-12-29T03:00:00Z")]
        db["pr_comments"] = [self.review_comment("codex", "2026-12-29T04:00:00Z")]
        self.save_db(db)

        code, stderr = self.run_release()
        self.assertEqual(code, 1, stderr)
        self.assertIn("RIV-092", stderr)
        self.assertIn("0.31.1", stderr)
        self.assertIn(f"mark-released RIV-092 0.31.1 {patch_short}", stderr)
        self.assertNotIn("v0.33.0", self.run_git(self.root, "tag", "--list").splitlines())

        self.run_git(self.root, "checkout", "-q", "--detach", base)
        (self.root / "docs/development/deliveries.md").write_text(
            '# Deliveries\n\n'
            '```json\n{"version": "0.31.1", "not_shipped": true, "work_ids": ["RIV-092"]}\n```\n\n'
            '```json\n{"version": "0.31.2", "work_ids": ["RIV-092"], '
            '"release": {"supersedes": "0.31.1"}}\n```\n\n'
            '```json\n{"version": "0.31.3", "work_ids": ["RIV-998"]}\n```\n',
            encoding="utf-8",
        )
        self.run_git(self.root, "add", "docs/development/deliveries.md")
        self.run_git(self.root, "commit", "-qm", "release: 0.31.3 — Mark 0.31.1 not shipped")
        self.run_git(self.root, "tag", "-a", "v0.31.3", "-m", "0.31.3 — Mark 0.31.1 not shipped")
        self.run_git(self.root, "checkout", "-q", "feat/riv-092")

        code, stderr = self.run_release("--dry-run")
        self.assertEqual(code, 0, stderr)

    def test_branch_with_same_name_as_tag_does_not_hide_tag_delivery(self):
        base = self.run_git(self.root, "rev-parse", "main")
        self.run_git(self.root, "checkout", "-q", "--detach", base)
        (self.root / "docs/development/deliveries.md").write_text(
            '# Deliveries\n\n'
            '```json\n{"version": "0.32.0", "delivered_on": "2026-12-29", '
            '"verified_on": null, "work_ids": ["RIV-092"]}\n```\n',
            encoding="utf-8",
        )
        self.run_git(self.root, "add", "docs/development/deliveries.md")
        self.run_git(self.root, "commit", "-qm", "release: 0.32.0 — Stopped release")
        tag_short = self.run_git(self.root, "rev-parse", "--short", "HEAD")
        self.run_git(self.root, "tag", "-a", "v0.32.0", "-m", "0.32.0 — Stopped release")
        self.run_git(self.root, "branch", "v0.32.0", "main")
        self.run_git(self.root, "checkout", "-q", "feat/riv-092")

        code, stderr = self.run_release("--kind", "fix", "--title", "Same name branch")
        self.assertEqual(code, 1, stderr)
        self.assertIn("RIV-092", stderr)
        self.assertIn("0.32.0", stderr)
        self.assertIn(f"mark-released RIV-092 0.32.0 {tag_short}", stderr)
        self.assertNotIn("v0.31.1", self.run_git(self.root, "tag", "--list").splitlines())

    def test_lightweight_last_tag_not_skipped_and_malformed_for_each_ref_refused(self):
        base = self.run_git(self.root, "rev-parse", "main")
        self.run_git(self.root, "checkout", "-q", "--detach", base)
        (self.root / "docs/development/deliveries.md").write_text(
            '# Deliveries\n\n'
            '```json\n{"version": "0.32.0", "delivered_on": "2026-12-29", '
            '"verified_on": null, "work_ids": ["RIV-092"]}\n```\n',
            encoding="utf-8",
        )
        self.run_git(self.root, "add", "docs/development/deliveries.md")
        self.run_git(self.root, "commit", "-qm", "release: 0.32.0 — Lightweight tag")
        tag_short = self.run_git(self.root, "rev-parse", "--short", "HEAD")
        self.run_git(self.root, "tag", "v0.32.0")
        self.run_git(self.root, "checkout", "-q", "feat/riv-092")

        records, _ = release_guard.read_tag_deliveries(
            self.root, "RIV-092", git_fn=release.git, git_bytes_fn=release.git_bytes,
        )
        self.assertIn("0.32.0", {rec["version"] for _, rec in records})

        code, stderr = self.run_release("--kind", "fix", "--title", "Lightweight tag check")
        self.assertEqual(code, 1, stderr)
        self.assertIn("0.32.0", stderr)
        self.assertIn(f"mark-released RIV-092 0.32.0 {tag_short}", stderr)
        self.assertNotIn("v0.31.1", self.run_git(self.root, "tag", "--list").splitlines())

        with self.assertRaises(ValueError):
            release_guard.read_tag_deliveries(
                self.root,
                "RIV-092",
                git_fn=lambda *args: "refs/tags/v0.32.0\tcommit\t" + "a" * 40,
            )
