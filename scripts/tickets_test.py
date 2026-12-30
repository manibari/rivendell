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

    def mixed(self):
        args = self.acceptance()
        data = json.loads(self.db.read_text())
        data["issues"].extend([dict(issue(126, "RIV-089 TEST: Bad"), body="bad"),
                               issue(87, "RIV-086 TEST: Good")])
        self.db.write_text(json.dumps(data))
        return args

    def test_mixed_list_show_new(self):
        self.mixed()
        for args in [("list", "--json"), NEW]:
            result = subprocess.run([sys.executable, self.cli, *args], cwd=self.root,
                                    env=dict(os.environ, SK_GH_BIN=str(self.binary)),
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr.count("#126 RIV-089"), 1)
            self.assertIn("zh、module、version", result.stderr)
            if args == NEW:
                self.assertIn("RIV-090 ", result.stdout)
            else:
                self.assertEqual([r["id"] for r in json.loads(result.stdout)], ["RIV-001", "RIV-086"])
        self.assertIn("Good", self.command("show", "RIV-086"))

    def test_lookup_distinguishes_invalid_from_missing(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from unittest.mock import patch
        from scripts import tickets

        self.mixed()
        with patch.dict(os.environ, SK_GH_BIN=str(self.binary)), redirect_stderr(StringIO()):
            rows = tickets.read_tickets()
        with self.assertRaisesRegex(ValueError, "#126 RIV-089.*zh、module、version"):
            tickets.lookup(rows, "RIV-089")
        with self.assertRaisesRegex(ValueError, "found 0"):
            tickets.lookup(rows, "RIV-090")

    def test_mixed_accept_and_writes(self):
        args = self.mixed()
        before = self.ledger.read_bytes()
        for command in [("show", "RIV-089"), ("accept", "RIV-089", *args[2:]),
                        ("set-status", "RIV-089", "review"), ("export",), ("sync-accepted",),
                        ("list", "--status", "review", "--json", "--require-complete"),
                        ("mark-released", "RIV-086", "1.2.3", "abc1234")]:
            error = self.command(*command, code=1)
            self.assertEqual(error.count("#126 RIV-089"), 1)
            self.assertIn("zh、module、version", error)
            self.assertNotIn("found 0", error)
        self.assertEqual(self.todos.read_text(), "sentinel")
        self.assertEqual(self.ledger.read_bytes(), before)
        self.assertFalse(json.loads(self.db.read_text())["writes"])
        self.command(*args)
        self.assertEqual(json.loads(self.db.read_text())["comments"], [self.text])

    def test_mixed_duplicate_and_truncation(self):
        self.mixed()
        data = json.loads(self.db.read_text())
        data["issues"].append(issue(127, "RIV-089 TEST: Duplicate"))
        self.db.write_text(json.dumps(data))
        self.assertIn("two issues have the ID RIV-089", self.command("list", code=2))
        data["issues"] = [issue(1, "Other")] * 1000
        self.db.write_text(json.dumps(data))
        self.assertIn("截斷", self.command("list", code=2))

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

    def test_sync_accepted_leaves_the_version_that_failed(self):
        self.seed("COMPLETED")
        data = json.loads(self.db.read_text())
        data["issues"][-1]["body"] = "zh: a\nmodule: test\nversion: 1.2.4\n\nnote"
        self.db.write_text(json.dumps(data))
        block = '```json\n{"version": "%s", "verified_on": null, "work_ids": ["RIV-001"]}\n```\n'
        self.ledger.write_text(block % "1.2.3" + block % "1.2.4")
        self.assertIn("Updated 1", self.command("sync-accepted"))
        failed, passed = self.ledger.read_text().split("```json")[1:]
        self.assertIn('"verified_on": null', failed)
        self.assertNotIn("null", passed)

    def test_no_command_except_accept_closes_an_issue(self):
        self.seed("review", None)
        self.ledger.write_text("")
        for args in [("set-status", "RIV-001", "open"), ("mark-released", "RIV-002", "1.0.0", "abc1234"),
                     ("export",), ("sync-accepted",), NEW]:
            self.command(*args)
        data = json.loads(self.db.read_text())
        self.assertTrue(all(row["state"] == "OPEN" for row in data["issues"]))
        source = self.cli.read_text()
        self.assertNotIn("state_reason", source.split("def accept(")[0] + source.split("def run(")[1])

    def acceptance(self):
        shutil.copyfile(SOURCE / "scripts/pr_flow.py", self.cli.with_name("pr_flow.py"))
        self.seed("review")
        data = json.loads(self.db.read_text())
        data["issues"][-1]["body"] = "zh: a\nmodule: test\nversion: 1\n\n## 驗收條件\n- [x] a\n## Other\n- [ ] b"
        self.db.write_text(json.dumps(data))
        self.ledger.write_text('```json\n{"work_ids":["RIV-001"],"writers":["claude (m)"]}\n```\n')
        self.form = self.root / "acceptance"
        self.text = "Acceptor: codex (m)\n- [pass] a — test.py:4\nAcceptance: pass"
        self.form.write_text(self.text)
        return ("accept", "RIV-001", "--file", str(self.form))

    def test_accept_closes_completed(self):
        self.command(*self.acceptance())
        data = json.loads(self.db.read_text())
        self.assertEqual(data["comments"], [self.text])
        self.assertEqual(data["issues"][-1]["stateReason"], "COMPLETED")
        self.assertEqual(data["issues"][-1]["state"], "CLOSED")

    def test_accept_open(self):
        args = self.acceptance()
        before = json.loads(self.db.read_text())["issues"]
        form = self.text.replace("Acceptance: pass", (
            "- [open: full-tests] b — suite / pending / test.py:5\n"
            "- [open: owner] c — approval / pending / test.py:6\nAcceptance: open"))
        self.form.write_text(form)
        self.assertIn("2 條未判讀", self.command(*args))
        data = json.loads(self.db.read_text())
        self.assertEqual(data["comments"], [form])
        self.assertEqual(data["issues"], before)

    def test_accept_failed(self):
        args = self.acceptance()
        failed = self.text.replace("pass", "fail")
        self.form.write_text(failed)
        self.command(*args, code=1)
        data = json.loads(self.db.read_text())
        self.assertEqual(data["comments"], [failed])
        self.assertEqual(data["issues"][-1]["state"], "OPEN")
        self.assertEqual(data["issues"][-1]["labels"], [dict(name="status:in-progress")])

    def test_accept_invalid_ticket(self):
        args = self.acceptance()
        data = json.loads(self.db.read_text())
        row = data["issues"][-1]
        for change in (dict(state="CLOSED"), dict(labels=[]),
                       dict(body=row["body"].replace("version: 1", "version: -")),
                       dict(body=row["body"].replace("## Other", "### Cases"))):
            with self.subTest(change=change):
                data["issues"][-1] = dict(row, **change)
                self.db.write_text(json.dumps(data))
                self.command(*args, code=1)
                self.assertFalse(json.loads(self.db.read_text())["writes"])

    def test_accept_invalid_form(self):
        args = self.acceptance()
        for old, new in (("codex", "claude"), ("Acceptor", "Reviewer"), ("Acceptance", "Verdict"),
                         ("[pass]", "[fail]"), ("test.py:4", ""), ("- [pass] a — test.py:4", "")):
            with self.subTest(old=old):
                self.form.write_text(self.text.replace(old, new))
                self.command(*args, code=1)
                self.assertFalse(json.loads(self.db.read_text())["writes"])

    def test_accept_evidence_and_duplicates(self):
        args = self.acceptance()
        for evidence, error in (("whatever", "evidence for item a"),
                                ("test.py:4\n- [pass] a — other.png", "Duplicate item a")):
            with self.subTest(evidence=evidence):
                self.form.write_text(self.text.replace("test.py:4", evidence))
                self.assertIn(error, self.command(*args, code=1))
                self.assertFalse(json.loads(self.db.read_text())["writes"])

    def test_accept_ticket_line(self):
        args = self.acceptance()
        self.form.write_text(self.text.replace("\n-", "\nTicket: RIV-002\n-"))
        self.assertIn("RIV-001", self.command(*args, code=1))
        self.assertFalse(json.loads(self.db.read_text())["writes"])
        self.form.write_text(self.text.replace("\n-", "\nTicket: RIV-001\n-"))
        self.command(*args)

    def test_accept_pr(self):
        args = self.acceptance()
        self.ledger.write_text("")
        self.assertIn("--pr", self.command(*args, code=1))
        wrapper = self.root / "pr-reader"
        wrapper.write_text("""#!/usr/bin/env python3
import json, os, sys
if sys.argv[1:3] == ["pr", "view"]:
    print(json.dumps(dict(body=os.environ.get("PR_BODY", "Ticket: RIV-001, refs #68."), headRefOid="abc")))
elif sys.argv[2].endswith("/commits"):
    print(json.dumps([[dict(sha="abc", commit=dict(message="Written by: claude (m)"))]]))
else:
    os.execv("./fake-gh", ["./fake-gh", *sys.argv[1:]])
""")
        wrapper.chmod(0o755)
        self.assertIn("PR does not name this ticket", self.command(
            *args, "--pr", "8", code=1, SK_GH_BIN=str(wrapper), PR_BODY="depends on RIV-001"))
        self.assertFalse(json.loads(self.db.read_text())["writes"])
        self.form.write_text(self.text.replace("codex", "claude"))
        self.command(*args, "--pr", "8", code=1, SK_GH_BIN=str(wrapper))
        self.assertFalse(json.loads(self.db.read_text())["writes"])
        self.form.write_text(self.text)
        self.command(*args, "--pr", "8", SK_GH_BIN=str(wrapper))
        self.assertEqual(json.loads(self.db.read_text())["issues"][-1]["state"], "CLOSED")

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

    def returned(self, ticket, version):
        """Change the stored issue as a failed acceptance does."""
        data = json.loads(self.db.read_text())
        row = next(item for item in data["issues"] if item["title"].startswith(ticket))
        row["body"] = row["body"].replace("version: -", f"version: {version}")
        row["labels"] = [dict(name="module:test"), dict(name="status:in-progress")]
        data["labels"] = sorted({*data["labels"], "module:test", "status:in-progress"})
        self.db.write_text(json.dumps(data))

    def version(self, ticket):
        row = json.loads(self.command("show", ticket, "--json"))
        return row["version"], row["status"]

    def test_only_acceptance_returns_a_released_ticket(self):
        self.command(*NEW)
        self.command("mark-released", "RIV-001", "1.2.3", "abc1234")
        for status in ("open", "in-progress"):
            self.assertIn("only acceptance and a release",
                          self.command("set-status", "RIV-001", status, code=1))
        self.assertEqual(self.version("RIV-001"), ("1.2.3", "review"))

    def test_an_old_recovery_command_does_not_replace_a_newer_version(self):
        self.command(*NEW)
        self.returned("RIV-001", "1.10.0")
        before = self.db.read_text()
        for version in ("1.9.9", "1.10.0"):
            self.assertIn("needs a newer one", self.command("mark-released", "RIV-001", version, "abc1234", code=1))
        self.assertIn("only acceptance and a release", self.command("set-status", "RIV-001", "review", code=1))
        self.assertEqual(self.db.read_text(), before)

    def test_recovery_completes_a_new_and_a_returned_ticket(self):
        self.command(*NEW)
        self.command(*NEW)
        self.returned("RIV-002", "1.2.3")
        self.command("mark-released", "RIV-001", "1.2.4", "abc1234")  # then the release stopped
        for ticket in ("RIV-001", "RIV-002"):
            self.command("mark-released", ticket, "1.2.4", "abc1234")
            self.assertEqual(self.version(ticket), ("1.2.4", "review"))
        self.assertEqual(json.loads(self.db.read_text())["comments"], ["released in 1.2.4 (abc1234)"] * 2)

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

    def test_mark_released_accepts_only_recorded_supersede(self):
        self.seed(None, "COMPLETED")
        self.command("mark-released", "RIV-001", "1.0.0", "abc1234")
        self.ledger.write_text('```json\n{"version": "1.0.0", "work_ids": ["RIV-001"], "not_shipped": true}\n```\n')
        self.assertIn("already has version", self.command("mark-released", "RIV-001", "1.0.1", "def5678", code=1))

        self.ledger.write_text(
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"]}\n```\n\n'
            '```json\n{"version": "1.0.1", "work_ids": ["RIV-001"], "release": {"supersedes": "1.0.0"}}\n```\n'
        )
        self.assertIn("already has version", self.command("mark-released", "RIV-001", "1.0.1", "def5678", code=1))

        self.ledger.write_text(
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"], "not_shipped": true}\n```\n\n'
            '```json\n{"version": "1.0.1", "work_ids": ["RIV-002"], "release": {"supersedes": "1.0.0"}}\n```\n'
        )
        self.assertIn("already has version", self.command("mark-released", "RIV-001", "1.0.1", "def5678", code=1))

        self.ledger.write_text(
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"], "not_shipped": true}\n```\n\n'
            '```json\n{"version": "1.0.1", "work_ids": ["RIV-001"], "release": {"supersedes": "1.0.0"}}\n```\n'
        )
        self.command("mark-released", "RIV-001", "1.0.1", "def5678")
        row = json.loads(self.command("show", "RIV-001", "--json"))
        self.assertEqual((row["version"], row["status"]), ("1.0.1", "review"))
        self.assertEqual(json.loads(self.db.read_text())["comments"][-1], "released in 1.0.1 (def5678)")

        self.assertIn("is closed", self.command("mark-released", "RIV-002", "1.0.1", "def5678", code=1))

    def test_check_released_validates_against_ledger_text_without_writing(self):
        from scripts import tickets as tickets_mod

        before_db = self.db.read_text(encoding="utf-8")
        self.assertFalse(self.ledger.exists())
        closed_row = {"id": "RIV-001", "status": "done", "version": "-"}
        with self.assertRaisesRegex(ValueError, "is closed"):
            tickets_mod.check_released(closed_row, "1.0.0", "")

        fresh_row = {"id": "RIV-001", "status": "open", "version": "-"}
        self.assertTrue(tickets_mod.check_released(fresh_row, "1.0.0", ""))

        already_row = {"id": "RIV-001", "status": "review", "version": "1.0.0"}
        self.assertFalse(tickets_mod.check_released(already_row, "1.0.0", ""))

        returned_row = {"id": "RIV-001", "status": "in-progress", "version": "1.0.0"}
        with self.assertRaisesRegex(ValueError, "needs a newer one"):
            tickets_mod.check_released(returned_row, "1.0.0", "")
        self.assertTrue(tickets_mod.check_released(returned_row, "1.0.1", ""))

        review_row = {"id": "RIV-001", "status": "review", "version": "1.0.0"}
        other_ticket_ledger = (
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-002"], "not_shipped": true}\n```\n\n'
            '```json\n{"version": "1.0.1", "work_ids": ["RIV-001"], "release": {"supersedes": "1.0.0"}}\n```\n'
        )
        with self.assertRaisesRegex(ValueError, "already has version 1.0.0"):
            tickets_mod.check_released(review_row, "1.0.1", other_ticket_ledger)

        valid_ledger = (
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"], "not_shipped": true}\n```\n\n'
            '```json\n{"version": "1.0.1", "work_ids": ["RIV-001"], "release": {"supersedes": "1.0.0"}}\n```\n'
        )
        self.assertTrue(tickets_mod.check_released(review_row, "1.0.1", valid_ledger))
        self.assertEqual(self.db.read_text(encoding="utf-8"), before_db)
        self.assertFalse(self.ledger.exists())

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
