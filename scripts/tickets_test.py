"""Offline integration tests for ticket commands."""

from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1]
NEW = ("new", "--slug", "TEST", "--title", "A ticket", "--zh", "測試",
       "--module", "test", "--note", "first\nsecond")


def issue(number, title, module="test"):
    return dict(number=number, title=title, body=f"zh: \nmodule: {module}\nversion: -\n\nnote",
                state="OPEN", stateReason=None, closedAt=None, labels=[],
                url=f"https://example.invalid/issues/{number}")


def install_fake(root, issues):
    binary = root / "fake-gh"
    binary.write_text("#!/usr/bin/env python3\n" + Path(__file__).read_text())
    binary.chmod(0o755)
    db = root / "fake.json"
    db.write_text(json.dumps(dict(issues=issues, labels=[], comments=[], writes=[])))
    return binary, db


def fake_gh():
    args = sys.argv[1:]
    path = Path(__file__).with_name("fake.json")
    data = json.loads(path.read_text())
    issues = data["issues"]
    if args[:2] == ["issue", "list"]:
        print(json.dumps(issues))
        return
    if args[:2] == ["label", "list"]:
        print(json.dumps([dict(name=name) for name in data["labels"]]))
        return
    data["writes"].append(args)
    if os.environ.get("FAKE_FAIL_COMMENT") and args[-3].endswith("/comments"):
        sys.exit(1)
    if args[:2] == ["label", "create"]:
        assert args[2] not in data["labels"]
        data["labels"].append(args[2])
        path.write_text(json.dumps(data))
        return
    assert args[:2] == ["api", "--method"] and args[4:] == ["--input", "-"]
    fields = json.load(sys.stdin)
    suffix = args[3].split("repos/{owner}/{repo}/issues")[1]
    if "labels" in fields:
        assert set(fields["labels"]) <= set(data["labels"])
        fields["labels"] = [dict(name=name) for name in fields["labels"]]
    if not suffix:
        assert args[2] == "POST"
        row = issue(len(issues) + 10, fields["title"])
        issues.append(row)
        if os.environ.get("FAKE_RACE"):
            issues.append(issue(999, fields["title"]))
    else:
        row = next(i for i in issues if i["number"] == int(suffix.split("/")[1]))
    if suffix.endswith("/comments"):
        assert args[2] == "POST"
        data["comments"].append(fields["body"])
    elif fields.get("state") == "closed":
        row.update(state="CLOSED", stateReason=fields["state_reason"].upper(),
                   closedAt="2026-12-23T20:00:00Z")
    else:
        assert not suffix or args[2] == "PATCH"
        row.update(fields)
    path.write_text(json.dumps(data))
    print(json.dumps(row))


class TicketTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cli = self.root / "scripts/tickets.py"
        self.cli.parent.mkdir()
        shutil.copyfile(SOURCE / "scripts/tickets.py", self.cli)
        self.todos = self.root / "TODOS.md"
        self.todos.write_text("sentinel")
        self.ledger = self.root / "docs/development/deliveries.md"
        self.ledger.parent.mkdir(parents=True)
        self.binary, self.db = install_fake(self.root, [issue(1, "Old specification")])

    def command(self, *args, code=0, **env):
        result = subprocess.run([sys.executable, self.cli, *args], cwd=self.root,
                                env={**os.environ, "SK_GH_BIN": str(self.binary), **env},
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stdout if not code else result.stderr

    def test_lifecycle(self):
        self.assertIn("RIV-001 https://example.invalid/issues/11", self.command(*NEW))
        self.command("set-status", "RIV-001", "in-progress")
        self.command("set-status", "RIV-001", "review")
        self.ledger.write_text('```json\n{"work_ids":["RIV-001"],"delivered_on":"2026-12-01"}\n```')
        rows = json.loads(self.command("list", "--status", "review", "--json"))
        self.assertEqual(len(rows), 1)
        self.assertIsInstance(rows[0]["age_days"], int)
        self.assertEqual(rows[0]["labels"], ["module:test", "status:review"])
        self.assertEqual(json.loads(self.command("show", "RIV-001", "--json"))["note"], "first\nsecond")
        self.command("export")
        self.assertIn("- [r] **RIV-001 TEST: A ticket** — zh: 測試; module: test; version: -; first; second",
                      self.todos.read_text())
        self.command("set-status", "RIV-001", "open")
        self.assertIn("- [ ]", self.command("list"))
        self.assertIn("found 2", self.command(*NEW, code=1, FAKE_RACE="1"))

    def seed(self, *states):
        data = json.loads(self.db.read_text())
        for number, state in enumerate(states, 11):
            row = issue(number, f"RIV-{number - 10:03} TEST: Example")
            if state in ("COMPLETED", "NOT_PLANNED"):
                row.update(state="CLOSED", stateReason=state, closedAt="2026-12-23T20:00:00Z")
            elif state:
                row["labels"] = [dict(name="status:" + state)]
            data["issues"].append(row)
        self.db.write_text(json.dumps(data))

    def test_sync_accepted_sets_the_close_date_once(self):
        self.seed("COMPLETED", "COMPLETED", "NOT_PLANNED", "review", "in-progress", None)
        self.assertEqual([r["status"] for r in json.loads(self.command("list", "--json"))],
                         ["done", "done", "dropped", "review", "in-progress", "open"])
        original = "".join('```json\r\n{"verified_on" : null, "work_ids":["RIV-001","RIV-00'
                           + str(i) + '"]}\r\n```\r\n' for i in (2, 3, 4, 9))
        self.ledger.write_bytes(original.encode())
        self.assertIn("Updated 1", self.command("sync-accepted"))
        latest = datetime.fromisoformat("2026-12-23T20:00:00+00:00").astimezone().date()
        self.assertEqual(self.ledger.read_bytes(), original.replace("null", f'"{latest}"', 1).encode())
        self.assertIn("Updated 0", self.command("sync-accepted"))
        self.assertIn("RIV-007", self.command(*NEW))

    def test_no_command_closes_an_issue(self):
        self.seed("review", None)
        self.ledger.write_text("")
        for args in [("set-status", "RIV-001", "open"), ("mark-released", "RIV-002", "1.0.0", "abc1234"),
                     ("export",), ("sync-accepted",), NEW]:
            self.command(*args)
        data = json.loads(self.db.read_text())
        self.assertTrue(all(row["state"] == "OPEN" for row in data["issues"]))
        self.assertNotIn("state_reason", Path(self.cli).read_text())

    def test_export_keeps_the_file_when_only_the_time_would_change(self):
        self.seed(None)
        self.command("export")
        first = self.todos.read_text()
        self.command("export")
        self.assertEqual(self.todos.read_text(), first)

    def test_duplicate_ids_stop_every_read(self):
        self.seed(None)
        data = json.loads(self.db.read_text())
        data["issues"].append(issue(99, "RIV-001 TEST: Example"))
        self.db.write_text(json.dumps(data))
        self.assertIn("two issues have the ID RIV-001", self.command("list", code=2))

    def test_mark_released_checks_before_it_writes_and_runs_twice_safely(self):
        self.seed("COMPLETED", None)
        before = self.db.read_text()
        self.assertIn("is closed", self.command("mark-released", "RIV-001", "1.0.0", "abc1234", code=1))
        self.assertEqual(self.db.read_text(), before)
        self.command("mark-released", "RIV-002", "1.0.0", "abc1234")
        self.command("mark-released", "RIV-002", "1.0.0", "abc1234")
        self.assertEqual(json.loads(self.db.read_text())["comments"], ["released in 1.0.0 (abc1234)"])
        self.assertIn("already has version", self.command("mark-released", "RIV-002", "2.0.0", "abc1234", code=1))

    def test_mark_released_sets_version_review_and_comment(self):
        self.command(*NEW)
        self.command("mark-released", "RIV-001", "1.2.3", "abc1234")
        row = json.loads(self.command("show", "RIV-001", "--json"))
        self.assertEqual((row["version"], row["status"]), ("1.2.3", "review"))
        self.assertIn("released in 1.2.3 (abc1234)", json.loads(self.db.read_text())["comments"])

    def test_mark_released_posts_the_comment_after_a_failed_comment(self):
        self.seed(None)
        self.command("mark-released", "RIV-001", "1.0.0", "abc1234", code=2, FAKE_FAIL_COMMENT="1")
        self.assertEqual(json.loads(self.command("show", "RIV-001", "--json"))["status"], "open")
        self.command("mark-released", "RIV-001", "1.0.0", "abc1234")
        row = json.loads(self.command("show", "RIV-001", "--json"))
        self.assertEqual((row["version"], row["status"]), ("1.0.0", "review"))
        self.assertEqual(json.loads(self.db.read_text())["comments"], ["released in 1.0.0 (abc1234)"])

    def test_mark_released_of_a_ticket_already_in_review_keeps_no_half_state(self):
        self.seed("review")
        self.command("mark-released", "RIV-001", "1.0.0", "abc1234", code=2, FAKE_FAIL_COMMENT="1")
        self.assertEqual(json.loads(self.command("show", "RIV-001", "--json"))["version"], "-")
        self.command("mark-released", "RIV-001", "1.0.0", "abc1234")
        self.assertEqual(json.loads(self.command("show", "RIV-001", "--json"))["version"], "1.0.0")
        self.assertEqual(json.loads(self.db.read_text())["comments"], ["released in 1.0.0 (abc1234)"])

    def test_unreadable(self):
        for args in [("list",), ("show", "RIV-001"), NEW, ("set-status", "RIV-001", "open"),
                     ("export",), ("sync-accepted",)]:
            self.assertIn("Tickets not readable", self.command(*args, code=2, SK_GH_BIN=str(self.root / "missing")))
        for script in ("exit 1", "echo invalid"):
            self.binary.write_text("#!/bin/sh\n" + script)
            self.assertIn("Tickets not readable", self.command("export", code=2))
        self.assertEqual(self.todos.read_text(), "sentinel")


if __name__ == "__main__":
    if Path(__file__).name == "fake-gh":
        fake_gh()
    else:
        unittest.main()
