"""Check one branch release without external writes."""

import json
import os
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
        git = self.enterContext(patch.object(release, "git", side_effect=lambda op, *a:
                                            "abc1234" if op == "rev-parse" else ""))
        self.assertEqual(release.main(), 0)
        self.assertEqual((root / "VERSION").read_text(), "1.3.0\n")
        ledger = (root / release.FILES[2]).read_text()
        self.assertEqual(ledger.count("```json"), 1)
        delivery = json.loads(ledger.split("```json")[1].split("```")[0])
        self.assertEqual(delivery["work_ids"], ids)
        self.assertEqual(delivery["version"], "1.3.0")
        self.assertEqual([c for c in git.call_args_list if c.args[0] == "tag"],
                         [call("tag", "-a", "v1.3.0", "-m", "1.3.0 — Together")])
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
              patch.object(release.tickets, "set_status") as label,
              patch.object(release.subprocess, "run") as run,
              patch.object(release, "git", side_effect=lambda op, *a:
                           "abc1234" if op == "rev-parse" else "") as git):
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
        write.assert_called_once()  # the comment
        self.assertIn("version: 1.2.4", label.call_args.kwargs["body"])
        self.assertEqual(label.call_args.args[1], "review")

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
        self.enterContext(patch.object(release, "prepare", return_value=(
            "1.0.0", "", "", self.old, dict.fromkeys(release.FILES, "after"), [])))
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
