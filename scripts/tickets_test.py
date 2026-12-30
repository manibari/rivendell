"""Offline integration tests for ticket commands."""

from contextlib import redirect_stderr
from datetime import datetime
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1]
VALID_BODY = (
    "### 目的分類\n讓開發者在開票前由程式檢查格式。\n\n"
    "### 背景與目的\n老闆要求統一票單格式，缺漏不得開票。\n\n"
    "### 規格說明\n新增格式檢查模組。\n"
    "- 資料流：碰到（票單內文改為統一章節）\n"
    "- 權限：沒碰\n"
    "- 不做：不改 ChimesERP 現有票單\n\n"
    "### 驗收標準 (AC)\n"
    "- [ ] 缺少章節時拒絕開票且不寫入 GitHub\n"
)
NEW_BASE = ("new", "--slug", "TEST", "--title", "A ticket", "--zh", "測試",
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
    db.write_text(json.dumps(dict(issues=issues, labels=[], comments=[], writes=[], open_pages={})))
    return binary, db


def fake_gh():
    args = sys.argv[1:]
    path = Path(__file__).with_name("fake.json")
    data = json.loads(path.read_text())
    with path.with_name("calls.log").open("a") as log:
        print(json.dumps(args), file=log)
    issues = data["issues"]
    if args[:2] == ["issue", "list"]:
        print(json.dumps(issues))
        return
    if args[:2] == ["label", "list"]:
        print(json.dumps([dict(name=name) for name in data["labels"]]))
        return
    if args[:1] == ["api"] and "--paginate" in args:
        api_path = args[1]
        repo = "/".join(api_path.split("/")[1:3])
        open_pages = data.get("open_pages") or {}
        if repo not in open_pages:
            sys.exit(7)
        payload = open_pages[repo]
        if payload is None:
            sys.exit(7)
        if payload == "bad-json":
            print("{broken")
            return
        print(json.dumps(payload, ensure_ascii=False))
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
        shutil.copyfile(SOURCE / "scripts/ticket_form.py", self.cli.with_name("ticket_form.py"))
        shutil.copyfile(SOURCE / "scripts/tickets_check.py", self.cli.with_name("tickets_check.py"))
        shutil.copyfile(SOURCE / "scripts/release_guard.py", self.cli.with_name("release_guard.py"))
        self.valid_body = self.root / "valid-body.md"
        self.valid_body.write_text(VALID_BODY, encoding="utf-8")
        self.new_cmd = (*NEW_BASE, "--body-file", str(self.valid_body))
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
        for args in [("list", "--json"), self.new_cmd]:
            result = subprocess.run([sys.executable, self.cli, *args], cwd=self.root,
                                    env=dict(os.environ, SK_GH_BIN=str(self.binary)),
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr.count("#126 RIV-089"), 1)
            self.assertIn("zh、module、version", result.stderr)
            if args == self.new_cmd:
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
        self.assertIn("RIV-001 https://example.invalid/issues/11", self.command(*self.new_cmd))
        self.command("set-status", "RIV-001", "in-progress")
        self.command("set-status", "RIV-001", "review")
        self.ledger.write_text('```json\n{"work_ids":["RIV-001"],"delivered_on":"2026-12-01"}\n```')
        rows = json.loads(self.command("list", "--status", "review", "--json"))
        self.assertEqual(len(rows), 1)
        self.assertIsInstance(rows[0]["age_days"], int)
        self.assertEqual(rows[0]["labels"], ["module:test", "status:review"])
        self.assertEqual(
            json.loads(self.command("show", "RIV-001", "--json"))["note"],
            VALID_BODY.rstrip("\n") + "\n\nfirst\nsecond",
        )
        self.command("export")
        todos_text = self.todos.read_text()
        self.assertIn("- [r] **RIV-001 TEST: A ticket** — zh: 測試; module: test; version: -; ### 目的分類;", todos_text)
        self.assertIn("first; second", todos_text)
        self.command("set-status", "RIV-001", "open")
        self.assertIn("- [ ]", self.command("list"))
        self.assertIn("found 2", self.command(*self.new_cmd, code=1, FAKE_RACE="1"))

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
        self.assertIn("RIV-007", self.command(*self.new_cmd))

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
        short_sha = self.seed_release("1.0.0", ("RIV-002",))
        self.ledger.write_text("")
        for args in [("set-status", "RIV-001", "open"), ("mark-released", "RIV-002", "1.0.0", short_sha),
                     ("export",), ("sync-accepted",), self.new_cmd]:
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
        short_sha = self.seed_release("1.0.0", ("RIV-001", "RIV-002"))
        before = self.db.read_text()
        self.assertIn("is closed", self.command("mark-released", "RIV-001", "1.0.0", short_sha, code=1))
        self.assertEqual(self.db.read_text(), before)
        self.command("mark-released", "RIV-002", "1.0.0", short_sha)
        self.command("mark-released", "RIV-002", "1.0.0", short_sha)
        self.assertEqual(json.loads(self.db.read_text())["comments"], [f"released in 1.0.0 ({short_sha})"])
        self.assertIn("already has version", self.command("mark-released", "RIV-002", "2.0.0", short_sha, code=1))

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
        self.command(*self.new_cmd)
        short_sha = self.seed_release("1.2.3", ("RIV-001",))
        self.command("mark-released", "RIV-001", "1.2.3", short_sha)
        for status in ("open", "in-progress"):
            self.assertIn("only acceptance and a release",
                          self.command("set-status", "RIV-001", status, code=1))
        self.assertEqual(self.version("RIV-001"), ("1.2.3", "review"))

    def test_an_old_recovery_command_does_not_replace_a_newer_version(self):
        self.command(*self.new_cmd)
        self.returned("RIV-001", "1.10.0")
        before = self.db.read_text()
        for version in ("1.9.9", "1.10.0"):
            self.assertIn("needs a newer one", self.command("mark-released", "RIV-001", version, "abc1234", code=1))
        self.assertIn("only acceptance and a release", self.command("set-status", "RIV-001", "review", code=1))
        self.assertEqual(self.db.read_text(), before)

    def test_recovery_completes_a_new_and_a_returned_ticket(self):
        self.command(*self.new_cmd)
        self.command(*self.new_cmd)
        self.returned("RIV-002", "1.2.3")
        short_sha = self.seed_release("1.2.4", ("RIV-001", "RIV-002"))
        self.command("mark-released", "RIV-001", "1.2.4", short_sha)  # then the release stopped
        for ticket in ("RIV-001", "RIV-002"):
            self.command("mark-released", ticket, "1.2.4", short_sha)
            self.assertEqual(self.version(ticket), ("1.2.4", "review"))
        self.assertEqual(json.loads(self.db.read_text())["comments"], [f"released in 1.2.4 ({short_sha})"] * 2)

    def test_mark_released_sets_version_review_and_comment(self):
        self.command(*self.new_cmd)
        short_sha = self.seed_release("1.2.3", ("RIV-001",))
        self.command("mark-released", "RIV-001", "1.2.3", short_sha)
        row = json.loads(self.command("show", "RIV-001", "--json"))
        self.assertEqual((row["version"], row["status"]), ("1.2.3", "review"))
        self.assertIn(f"released in 1.2.3 ({short_sha})", json.loads(self.db.read_text())["comments"])

    def test_mark_released_posts_the_comment_after_a_failed_comment(self):
        self.seed(None)
        short_sha = self.seed_release("1.0.0", ("RIV-001",))
        self.command("mark-released", "RIV-001", "1.0.0", short_sha, code=2, FAKE_FAIL_COMMENT="1")
        self.assertEqual(json.loads(self.command("show", "RIV-001", "--json"))["status"], "open")
        self.command("mark-released", "RIV-001", "1.0.0", short_sha)
        row = json.loads(self.command("show", "RIV-001", "--json"))
        self.assertEqual((row["version"], row["status"]), ("1.0.0", "review"))
        self.assertEqual(json.loads(self.db.read_text())["comments"], [f"released in 1.0.0 ({short_sha})"])

    def test_mark_released_of_a_ticket_already_in_review_keeps_no_half_state(self):
        self.seed("review")
        short_sha = self.seed_release("1.0.0", ("RIV-001",))
        self.command("mark-released", "RIV-001", "1.0.0", short_sha, code=2, FAKE_FAIL_COMMENT="1")
        self.assertEqual(json.loads(self.command("show", "RIV-001", "--json"))["version"], "-")
        self.command("mark-released", "RIV-001", "1.0.0", short_sha)
        self.assertEqual(json.loads(self.command("show", "RIV-001", "--json"))["version"], "1.0.0")
        self.assertEqual(json.loads(self.db.read_text())["comments"], [f"released in 1.0.0 ({short_sha})"])

    def run_git(self, *args):
        result = subprocess.run(["git", *args], cwd=self.root, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def seed_release(self, version, ticket_ids=("RIV-001",)):
        if not (self.root / ".git").exists():
            self.init_release_repo()
        record = json.dumps({"version": version, "work_ids": list(ticket_ids)})
        _, short_sha = self.commit_ledger_tag(version, f"```json\n{record}\n```\n")
        return short_sha

    def init_release_repo(self, base_version="0.9.0"):
        self.run_git("init", "-q", "-b", "main")
        self.run_git("config", "user.name", "Test")
        self.run_git("config", "user.email", "test@example.org")
        self.run_git("config", "commit.gpgSign", "false")
        (self.root / "VERSION").write_text(f"{base_version}\n", encoding="utf-8")
        (self.root / "CHANGELOG.md").write_text(
            f"# Changelog\n\n## Unreleased\n\n## {base_version} — Base — 2026-12-28\n\n- RIV-000 base\n",
            encoding="utf-8",
        )
        self.ledger.write_text(
            f'```json\n{{"version": "{base_version}", "work_ids": ["RIV-000"]}}\n```\n',
            encoding="utf-8",
        )
        self.run_git("add", "VERSION", "CHANGELOG.md", "docs/development/deliveries.md")
        self.run_git("commit", "-qm", "base")
        base_sha = self.run_git("rev-parse", "HEAD")
        self.run_git("update-ref", "refs/remotes/origin/main", base_sha)
        self.run_git("checkout", "-qb", "feat/supersede")
        return base_sha

    def commit_ledger_tag(self, version, ledger_text, *, tag=True):
        (self.root / "VERSION").write_text(f"{version}\n", encoding="utf-8")
        self.ledger.write_text(ledger_text, encoding="utf-8")
        self.run_git("add", "VERSION", "docs/development/deliveries.md")
        self.run_git("commit", "-qm", f"release: {version}")
        full_sha = self.run_git("rev-parse", "HEAD")
        short_sha = self.run_git("rev-parse", "--short", full_sha)
        if tag:
            self.run_git("tag", "-f", "-a", f"v{version}", "-m", f"release {version}", full_sha)
        return full_sha, short_sha

    def test_mark_released_accepts_only_recorded_supersede(self):
        self.seed(None, "COMPLETED")
        self.init_release_repo()
        _, first_short = self.commit_ledger_tag(
            "1.0.0",
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"]}\n```\n',
        )
        self.command("mark-released", "RIV-001", "1.0.0", first_short)
        _, short_sha = self.commit_ledger_tag(
            "1.0.1",
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"], "not_shipped": true}\n```\n',
        )
        self.assertIn("already has version", self.command("mark-released", "RIV-001", "1.0.1", short_sha, code=1))

        _, short_sha = self.commit_ledger_tag(
            "1.0.1",
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"]}\n```\n\n'
            '```json\n{"version": "1.0.1", "work_ids": ["RIV-001"], "release": {"supersedes": "1.0.0"}}\n```\n',
        )
        self.assertIn("already has version", self.command("mark-released", "RIV-001", "1.0.1", short_sha, code=1))

        _, short_sha = self.commit_ledger_tag(
            "1.0.1",
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"], "not_shipped": true}\n```\n\n'
            '```json\n{"version": "1.0.1", "work_ids": ["RIV-002"], "release": {"supersedes": "1.0.0"}}\n```\n',
        )
        self.assertIn("already has version", self.command("mark-released", "RIV-001", "1.0.1", short_sha, code=1))

        _, short_sha = self.commit_ledger_tag(
            "1.0.1",
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"], "not_shipped": true}\n```\n\n'
            '```json\n{"version": "1.0.1", "work_ids": ["RIV-001"], "release": {"supersedes": "1.0.0"}}\n```\n',
        )
        self.command("mark-released", "RIV-001", "1.0.1", short_sha)
        row = json.loads(self.command("show", "RIV-001", "--json"))
        self.assertEqual((row["version"], row["status"]), ("1.0.1", "review"))
        self.assertEqual(json.loads(self.db.read_text())["comments"][-1], f"released in 1.0.1 ({short_sha})")

        self.assertIn("is closed", self.command("mark-released", "RIV-002", "1.0.1", short_sha, code=1))

    def test_mark_released_supersede_refuses_edited_disk_ledger_without_tag(self):
        self.seed(None)
        self.init_release_repo()
        _, first_short = self.commit_ledger_tag(
            "1.0.0",
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"]}\n```\n',
        )
        self.command("mark-released", "RIV-001", "1.0.0", first_short)
        before_db = self.db.read_text(encoding="utf-8")

        # Edit working-tree ledger on disk with no v1.0.1 tag at all.
        self.ledger.write_text(
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"], "not_shipped": true}\n```\n\n'
            '```json\n{"version": "1.0.1", "work_ids": ["RIV-001"], "release": {"supersedes": "1.0.0"}}\n```\n',
            encoding="utf-8",
        )
        stderr = self.command("mark-released", "RIV-001", "1.0.1", first_short, code=1)
        self.assertIn("v1.0.1", stderr)
        self.assertEqual(self.db.read_text(encoding="utf-8"), before_db)

        # Even if v1.0.1 exists on a commit without supersede in its ledger, an edited disk ledger is ignored.
        _, fake_short = self.commit_ledger_tag(
            "1.0.1",
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"]}\n```\n',
        )
        self.ledger.write_text(
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"], "not_shipped": true}\n```\n\n'
            '```json\n{"version": "1.0.1", "work_ids": ["RIV-001"], "release": {"supersedes": "1.0.0"}}\n```\n',
            encoding="utf-8",
        )
        stderr = self.command("mark-released", "RIV-001", "1.0.1", fake_short, code=1)
        self.assertIn("already has version", stderr)
        self.assertEqual(self.db.read_text(encoding="utf-8"), before_db)

    def test_mark_released_supersede_refuses_tag_with_different_commit(self):
        self.seed(None)
        self.init_release_repo()
        _, first_short = self.commit_ledger_tag(
            "1.0.0",
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"]}\n```\n',
        )
        self.command("mark-released", "RIV-001", "1.0.0", first_short)
        valid_ledger = (
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"], "not_shipped": true}\n```\n\n'
            '```json\n{"version": "1.0.1", "work_ids": ["RIV-001"], "release": {"supersedes": "1.0.0"}}\n```\n'
        )
        _, tag_short = self.commit_ledger_tag("1.0.1", valid_ledger, tag=True)
        _, other_short = self.commit_ledger_tag("1.0.1", valid_ledger + "\n", tag=False)
        before_db = self.db.read_text(encoding="utf-8")

        stderr = self.command("mark-released", "RIV-001", "1.0.1", other_short, code=1)
        self.assertIn("v1.0.1", stderr)
        self.assertIn(other_short, stderr)
        self.assertEqual(self.db.read_text(encoding="utf-8"), before_db)

        self.command("mark-released", "RIV-001", "1.0.1", tag_short)
        self.assertEqual(self.version("RIV-001"), ("1.0.1", "review"))

    def test_mark_released_supersede_refuses_old_version_in_origin_main(self):
        self.seed(None)
        base_sha = self.init_release_repo()
        old_full, old_short = self.commit_ledger_tag(
            "1.0.0",
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"]}\n```\n',
        )
        self.command("mark-released", "RIV-001", "1.0.0", old_short)
        valid_ledger = (
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"], "not_shipped": true}\n```\n\n'
            '```json\n{"version": "1.0.1", "work_ids": ["RIV-001"], "release": {"supersedes": "1.0.0"}}\n```\n'
        )
        _, new_short = self.commit_ledger_tag("1.0.1", valid_ledger)

        # Case A: old version commit is an ancestor of refs/remotes/origin/main.
        self.run_git("update-ref", "refs/remotes/origin/main", old_full)
        self.run_git("branch", "origin/main", base_sha)
        before_db = self.db.read_text(encoding="utf-8")
        stderr = self.command("mark-released", "RIV-001", "1.0.1", new_short, code=1)
        self.assertIn("origin/main", stderr)
        self.assertEqual(self.db.read_text(encoding="utf-8"), before_db)

        # Case B: squash merge into refs/remotes/origin/main (not ancestor, recorded in deliveries.md).
        self.run_git("checkout", "-qb", "squash-main", base_sha)
        self.ledger.write_text(
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"]}\n```\n',
            encoding="utf-8",
        )
        self.run_git("add", "docs/development/deliveries.md")
        self.run_git("commit", "-qm", "squash 1.0.0")
        squash_sha = self.run_git("rev-parse", "HEAD")
        self.run_git("update-ref", "refs/remotes/origin/main", squash_sha)
        self.run_git("checkout", "-q", "feat/supersede")

        stderr = self.command("mark-released", "RIV-001", "1.0.1", new_short, code=1)
        self.assertIn("docs/development/deliveries.md", stderr)
        self.assertEqual(self.db.read_text(encoding="utf-8"), before_db)

    def test_mark_released_delayed_recovery_after_merge_and_squash_merge(self):
        superseded_ledger = (
            '```json\n{"version": "0.9.0", "work_ids": ["RIV-000"]}\n```\n\n'
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"], "not_shipped": true}\n```\n\n'
            '```json\n{"version": "1.0.1", "work_ids": ["RIV-001"], "release": {"supersedes": "1.0.0"}}\n```\n'
        )
        superseded_changelog = (
            "# Changelog\n\n## Unreleased\n\n"
            "## 1.0.1 — Fix — 2026-12-29\n\n- RIV-001 fix\n\n"
            "## 1.0.0 — First — 2026-12-28\n\n此版本未上線，由 1.0.1 取代。\n\n- RIV-001 first\n\n"
            "## 0.9.0 — Base — 2026-12-28\n\n- RIV-000 base\n"
        )

        for merge_mode in ("merge_commit", "squash_merge"):
            with self.subTest(merge_mode=merge_mode):
                self.setUp()
                self.seed(None)
                base_sha = self.init_release_repo()
                old_full, old_short = self.commit_ledger_tag(
                    "1.0.0",
                    '```json\n{"version": "0.9.0", "work_ids": ["RIV-000"]}\n```\n\n'
                    '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"]}\n```\n',
                )
                self.command("mark-released", "RIV-001", "1.0.0", old_short)
                (self.root / "CHANGELOG.md").write_text(superseded_changelog, encoding="utf-8")
                self.run_git("add", "CHANGELOG.md")
                _, new_short = self.commit_ledger_tag("1.0.1", superseded_ledger)

                if merge_mode == "merge_commit":
                    self.run_git("checkout", "-q", "main")
                    self.run_git("merge", "--no-ff", "-qm", "Merge feat/supersede", "feat/supersede")
                    main_sha = self.run_git("rev-parse", "HEAD")
                    self.run_git("update-ref", "refs/remotes/origin/main", main_sha)
                    ancestry = subprocess.run(
                        ["git", "merge-base", "--is-ancestor", old_full, "refs/remotes/origin/main"],
                        cwd=self.root, text=True, capture_output=True,
                    )
                    self.assertEqual(ancestry.returncode, 0)
                else:
                    self.run_git("checkout", "-qb", "squash-main", base_sha)
                    (self.root / "VERSION").write_text("1.0.1\n", encoding="utf-8")
                    (self.root / "CHANGELOG.md").write_text(superseded_changelog, encoding="utf-8")
                    self.ledger.write_text(superseded_ledger, encoding="utf-8")
                    self.run_git("add", "VERSION", "CHANGELOG.md", "docs/development/deliveries.md")
                    self.run_git("commit", "-qm", "Squash feat/supersede")
                    main_sha = self.run_git("rev-parse", "HEAD")
                    self.run_git("update-ref", "refs/remotes/origin/main", main_sha)
                    ancestry = subprocess.run(
                        ["git", "merge-base", "--is-ancestor", old_full, "refs/remotes/origin/main"],
                        cwd=self.root, text=True, capture_output=True,
                    )
                    self.assertEqual(ancestry.returncode, 1)

                # First delayed recovery updates the issue to 1.0.1.
                self.command("mark-released", "RIV-001", "1.0.1", new_short)
                self.assertEqual(self.version("RIV-001"), ("1.0.1", "review"))
                after_first = json.loads(self.db.read_text(encoding="utf-8"))
                self.assertEqual(after_first["comments"][-1], f"released in 1.0.1 ({new_short})")

                # Second run is safe and makes no additional writes or comments.
                self.command("mark-released", "RIV-001", "1.0.1", new_short)
                after_second = json.loads(self.db.read_text(encoding="utf-8"))
                self.assertEqual(after_second["comments"], after_first["comments"])
                self.assertEqual(after_second["writes"], after_first["writes"])

        # Independently shipped old version (merge commit or squash merge, or wrong replacement in main) refuses.
        self.setUp()
        self.seed(None)
        base_sha = self.init_release_repo()
        old_full, old_short = self.commit_ledger_tag(
            "1.0.0",
            '```json\n{"version": "0.9.0", "work_ids": ["RIV-000"]}\n```\n\n'
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"]}\n```\n',
        )
        self.command("mark-released", "RIV-001", "1.0.0", old_short)
        _, new_short = self.commit_ledger_tag("1.0.1", superseded_ledger)
        before_db = self.db.read_text(encoding="utf-8")

        # Merge commit of 1.0.0 alone into main.
        self.run_git("update-ref", "refs/remotes/origin/main", old_full)
        stderr = self.command("mark-released", "RIV-001", "1.0.1", new_short, code=1)
        self.assertIn("origin/main", stderr)
        self.assertEqual(self.db.read_text(encoding="utf-8"), before_db)

        # Squash merge of 1.0.0 alone into main (even with a newer unrelated 1.0.2 on main).
        self.run_git("checkout", "-qb", "shipped-alone", base_sha)
        (self.root / "VERSION").write_text("1.0.2\n", encoding="utf-8")
        self.ledger.write_text(
            '```json\n{"version": "0.9.0", "work_ids": ["RIV-000"]}\n```\n\n'
            '```json\n{"version": "1.0.0", "work_ids": ["RIV-001"]}\n```\n\n'
            '```json\n{"version": "1.0.2", "work_ids": ["RIV-099"]}\n```\n',
            encoding="utf-8",
        )
        self.run_git("add", "VERSION", "docs/development/deliveries.md")
        self.run_git("commit", "-qm", "shipped 1.0.0 then 1.0.2")
        self.run_git("update-ref", "refs/remotes/origin/main", self.run_git("rev-parse", "HEAD"))
        stderr = self.command("mark-released", "RIV-001", "1.0.1", new_short, code=1)
        self.assertIn("origin/main", stderr)
        self.assertEqual(self.db.read_text(encoding="utf-8"), before_db)

    def test_set_status_rereads_and_keeps_concurrent_label_changes(self):
        from scripts import tickets as tickets_mod

        self.seed(None)
        data = json.loads(self.db.read_text(encoding="utf-8"))
        data["labels"] = ["module:test", "keep-me", "remove-me", "added-label", "status:in-progress"]
        target = next(item for item in data["issues"] if item["title"].startswith("RIV-001"))
        target["labels"] = [
            {"name": "module:test"},
            {"name": "keep-me"},
            {"name": "remove-me"},
        ]
        self.db.write_text(json.dumps(data), encoding="utf-8")

        with patch.dict(os.environ, SK_GH_BIN=str(self.binary)), \
                patch.object(tickets_mod, "ROOT", self.root):
            stale_row = tickets_mod.lookup(tickets_mod.read_tickets(), "RIV-001")
            # Simulate concurrent label edits before set_status writes.
            updated = json.loads(self.db.read_text(encoding="utf-8"))
            live = next(item for item in updated["issues"] if item["title"].startswith("RIV-001"))
            live["labels"] = [
                {"name": "module:test"},
                {"name": "keep-me"},
                {"name": "added-label"},
            ]
            self.db.write_text(json.dumps(updated), encoding="utf-8")

            tickets_mod.set_status(stale_row, "in-progress")

        final = json.loads(self.db.read_text(encoding="utf-8"))
        final_row = next(item for item in final["issues"] if item["title"].startswith("RIV-001"))
        final_labels = [item["name"] for item in final_row["labels"]]
        self.assertEqual(final_labels, ["module:test", "keep-me", "added-label", "status:in-progress"])
        self.assertNotIn("remove-me", final_labels)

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
        for args in [("list",), ("show", "RIV-001"), self.new_cmd, ("set-status", "RIV-001", "open"),
                     ("export",), ("sync-accepted",)]:
            self.assertIn("Tickets not readable", self.command(*args, code=2, SK_GH_BIN=str(self.root / "missing")))
        for script in ("exit 1", "echo invalid"):
            self.binary.write_text("#!/bin/sh\n" + script)
            self.assertIn("Tickets not readable", self.command("export", code=2))
        self.assertEqual(self.todos.read_text(), "sentinel")


    def test_form_prints_empty_form_without_calling_gh(self):
        out = self.command("form")
        for heading in ("### 目的分類", "### 背景與目的", "### 規格說明", "### 驗收標準 (AC)", "### 相依性"):
            self.assertIn(heading, out)
        self.assertFalse((self.root / "calls.log").exists())

    def test_new_without_body_file_refuses_with_empty_form_and_no_gh_call(self):
        before = self.db.read_text()
        err = self.command(*NEW_BASE, code=2)
        self.assertIn("### 目的分類", err)
        self.assertIn("### 驗收標準 (AC)", err)
        self.assertEqual(self.db.read_text(), before)
        self.assertFalse((self.root / "calls.log").exists())
        self.assertEqual(self.todos.read_text(), "sentinel")

    def test_new_with_invalid_body_file_refuses_with_all_findings_and_no_write(self):
        bad_file = self.root / "bad.md"
        bad_file.write_text("### 目的分類\n待補\n\n### 規格說明\n只寫一句\n", encoding="utf-8")
        before = self.db.read_text()
        err = self.command(
            "new", "--slug", "TEST", "--title", "A ticket", "--zh", "測試", "--module", "test",
            "--body-file", str(bad_file), code=2,
        )
        for expected in ("section-empty", "section-missing", "flow-data", "flow-permission", "non-goal"):
            self.assertIn(expected, err)
        self.assertEqual(self.db.read_text(), before)
        self.assertFalse((self.root / "calls.log").exists())
        self.assertEqual(self.todos.read_text(), "sentinel")

    def test_new_with_warning_only_body_creates_issue(self):
        eight = "\n".join(f"- [ ] 驗收項目 {idx}" for idx in range(1, 9))
        warn_file = self.root / "warn.md"
        warn_file.write_text(VALID_BODY.replace("- [ ] 缺少章節時拒絕開票且不寫入 GitHub", eight), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, self.cli, "new", "--slug", "TEST", "--title", "Warn ticket",
             "--zh", "警告票", "--module", "test", "--body-file", str(warn_file)],
            cwd=self.root, env={**os.environ, "SK_GH_BIN": str(self.binary)}, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("RIV-001 ", result.stdout)
        self.assertIn("too-many-criteria", result.stderr)

    def test_check_reads_all_open_pages_and_never_writes(self):
        data = json.loads(self.db.read_text())
        good = dict(number=1, title="RIV-001 [BE] 檢查格式", state="open",
                    type=dict(name="Feature"), labels=[], body=VALID_BODY)
        bad = dict(number=2, title="RIV-002 [BE] 缺章節", state="open",
                   type=dict(name="Bug"), labels=[], body="只有一行")
        pr = dict(number=3, title="PR ignored", state="open", pull_request={})
        data["open_pages"] = {"owner/demo": [[good, pr], [bad]]}
        self.db.write_text(json.dumps(data))

        text_result = subprocess.run(
            [sys.executable, self.cli, "check", "--repo", "owner/demo"],
            cwd=self.root, env={**os.environ, "SK_GH_BIN": str(self.binary)}, text=True, capture_output=True,
        )
        self.assertEqual(text_result.returncode, 1)
        self.assertIn("共讀 2 張，合格 1 張，不合格 1 張", text_result.stdout)
        self.assertIn("#2 RIV-002", text_result.stdout)

        json_result = subprocess.run(
            [sys.executable, self.cli, "check", "--repo", "owner/demo", "--json"],
            cwd=self.root, env={**os.environ, "SK_GH_BIN": str(self.binary)}, text=True, capture_output=True,
        )
        self.assertEqual(json_result.returncode, 1)
        payload = json.loads(json_result.stdout)
        self.assertEqual((payload["total"], payload["ok"], payload["invalid"]), (2, 1, 1))
        self.assertEqual(json.loads(self.db.read_text())["writes"], [])

        data = json.loads(self.db.read_text())
        data["open_pages"] = {"owner/clean": [[good]]}
        self.db.write_text(json.dumps(data))
        clean_out = self.command("check", "--repo", "owner/clean")
        self.assertIn("共讀 1 張，合格 1 張，不合格 0 張", clean_out)

    def test_check_summary_table_sorting_and_summary_option(self):
        from scripts import ticket_form, tickets_check

        form_src = Path(ticket_form.__file__).read_text(encoding="utf-8")
        codes = set(re.findall(r'Finding\("([a-z-]+)"', form_src))
        self.assertTrue(codes)
        for code in codes:
            self.assertIn(code, tickets_check.FINDING_NAMES)
            self.assertTrue(tickets_check.FINDING_NAMES[code].strip())

        good = dict(number=1, title="RIV-001 [BE] 合格票", state="open",
                    type=dict(name="Feature"), labels=[], body=VALID_BODY)
        missing_two_sections = dict(
            number=2,
            title="RIV-002 [BE] 缺兩個章節與三條固定行",
            state="open",
            type=dict(name="Feature"),
            labels=[],
            body="### 規格說明\n只寫規格沒有固定行\n\n### 驗收標準 (AC)\n- [ ] 驗證一項\n",
        )
        missing_three_lines = dict(
            number=3,
            title="RIV-003 [BE] 缺三條固定行",
            state="open",
            type=dict(name="Feature"),
            labels=[],
            body=(
                "### 目的分類\n目的說明。\n\n"
                "### 背景與目的\n背景說明。\n\n"
                "### 規格說明\n沒有回答固定行。\n\n"
                "### 驗收標準 (AC)\n- [ ] 驗證一項\n"
            ),
        )
        missing_flow_and_many_ac = dict(
            number=4,
            title="RIV-004 [BE] 缺資料流與權限且驗收過多",
            state="open",
            type=dict(name="Feature"),
            labels=[],
            body=(
                "### 目的分類\n目的說明。\n\n"
                "### 背景與目的\n背景說明。\n\n"
                "### 規格說明\n規格說明。\n- 不做：不改前端\n\n"
                "### 驗收標準 (AC)\n" + "\n".join(f"- [ ] 條件 {idx}" for idx in range(1, 9)) + "\n"
            ),
        )
        data = json.loads(self.db.read_text())
        data["open_pages"] = {
            "owner/summary": [[good, missing_two_sections, missing_three_lines, missing_flow_and_many_ac]],
            "owner/clean": [[good]],
        }
        self.db.write_text(json.dumps(data))

        full_res = subprocess.run(
            [sys.executable, self.cli, "check", "--repo", "owner/summary"],
            cwd=self.root, env={**os.environ, "SK_GH_BIN": str(self.binary)}, text=True, capture_output=True,
        )
        self.assertEqual(full_res.returncode, 1)
        full_lines = full_res.stdout.splitlines()
        self.assertEqual(full_lines[0], "owner/summary 共讀 4 張，合格 1 張，不合格 3 張，含警告 1 張")
        self.assertIn("代碼", full_lines[1])
        self.assertIn("項目", full_lines[1])
        self.assertIn("票數", full_lines[1])
        expected_rows = [
            ("flow-data", tickets_check.FINDING_NAMES["flow-data"], "3"),
            ("flow-permission", tickets_check.FINDING_NAMES["flow-permission"], "3"),
            ("non-goal", tickets_check.FINDING_NAMES["non-goal"], "2"),
            ("section-missing", tickets_check.FINDING_NAMES["section-missing"], "1"),
            ("too-many-criteria", tickets_check.FINDING_NAMES["too-many-criteria"], "1"),
        ]
        for offset, (code, zh_name, count_str) in enumerate(expected_rows, start=2):
            self.assertEqual(full_lines[offset].split(), [code, zh_name, count_str])
        self.assertTrue(full_lines[7].startswith("#2 "))
        self.assertIn("#3 ", full_res.stdout)
        self.assertIn("#4 ", full_res.stdout)

        summary_res = subprocess.run(
            [sys.executable, self.cli, "check", "--repo", "owner/summary", "--summary"],
            cwd=self.root, env={**os.environ, "SK_GH_BIN": str(self.binary)}, text=True, capture_output=True,
        )
        self.assertEqual(summary_res.returncode, 1)
        self.assertEqual(summary_res.stdout.splitlines(), full_lines[:7])
        self.assertNotIn("#2 ", summary_res.stdout)

        clean_summary = subprocess.run(
            [sys.executable, self.cli, "check", "--repo", "owner/clean", "--summary"],
            cwd=self.root, env={**os.environ, "SK_GH_BIN": str(self.binary)}, text=True, capture_output=True,
        )
        self.assertEqual(clean_summary.returncode, 0)
        self.assertEqual(clean_summary.stdout.splitlines(), ["owner/clean 共讀 1 張，合格 1 張，不合格 0 張"])

    def test_check_broken_pipe_has_no_python_error(self):
        many = [
            dict(number=idx, title=f"ERP-{idx} [BE] 缺少章節的測試票單 {idx}", state="open",
                 type=dict(name="Bug"), labels=[], body="只有一行內容")
            for idx in range(1, 251)
        ]
        data = json.loads(self.db.read_text())
        data["open_pages"] = {"owner/many": [many]}
        self.db.write_text(json.dumps(data))
        env = {**os.environ, "SK_GH_BIN": str(self.binary)}

        with subprocess.Popen(
            [sys.executable, self.cli, "check", "--repo", "owner/many"],
            cwd=self.root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) as producer:
            with subprocess.Popen(
                ["head", "-n", "3"],
                stdin=producer.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            ) as head:
                assert producer.stdout is not None
                producer.stdout.close()
                head_out, head_err = head.communicate(timeout=10)
                head_code = head.returncode
            assert producer.stderr is not None
            prod_err = producer.stderr.read()
            producer.stderr.close()
            producer.wait(timeout=10)
        self.assertEqual(head_code, 0)
        self.assertEqual(head_err, "")
        self.assertEqual(len(head_out.splitlines()), 3)
        self.assertEqual(prod_err, "")
        self.assertNotIn("BrokenPipeError", prod_err)
        self.assertNotIn("Traceback", prod_err)

    def test_check_unreadable_or_incomplete_reports_unreadable(self):
        for payload in (None, "bad-json", {"incomplete": True}, [[{"number": "bad", "title": "x"}]]):
            data = json.loads(self.db.read_text())
            data["open_pages"] = {"owner/fail": payload}
            self.db.write_text(json.dumps(data))
            err = self.command("check", "--repo", "owner/fail", code=2)
            self.assertIn("未判讀", err)
            res_json = subprocess.run(
                [sys.executable, self.cli, "check", "--repo", "owner/fail", "--json"],
                cwd=self.root, env={**os.environ, "SK_GH_BIN": str(self.binary)}, text=True, capture_output=True,
            )
            self.assertEqual(res_json.returncode, 2)
            self.assertEqual(json.loads(res_json.stdout)["status"], "未判讀")

    def test_export_reads_old_new_and_web_form_tickets(self):
        data = json.loads(self.db.read_text())
        old_ticket = issue(11, "RIV-001 OLD: Legacy note")
        new_cli_ticket = dict(
            issue(12, "RIV-002 NEW: Form body"),
            body="zh: 新格式\nmodule: dev.tickets\nversion: -\n\n" + VALID_BODY,
        )
        web_form_ticket = dict(
            issue(13, "RIV-003 [BE] 網頁表單開票"),
            body=VALID_BODY,
            labels=[dict(name="module:dev.tickets")],
        )
        data["issues"].extend([old_ticket, new_cli_ticket, web_form_ticket])
        self.db.write_text(json.dumps(data))

        self.command("export")
        ticket_lines = [line for line in self.todos.read_text().splitlines() if line.startswith("- [")]
        self.assertEqual(len(ticket_lines), 3)
        self.assertIn("RIV-001 OLD: Legacy note", ticket_lines[0])
        self.assertIn("RIV-002 NEW: Form body", ticket_lines[1])
        self.assertIn("RIV-003 [BE] 網頁表單開票", ticket_lines[2])

    def test_export_web_form_default_module_and_broken_header_rejected(self):
        data = json.loads(self.db.read_text())
        web_no_label = dict(
            issue(20, "RIV-020 [BE] 無模組標籤網頁票"),
            body=VALID_BODY,
            labels=[],
        )
        data["issues"].append(web_no_label)
        self.db.write_text(json.dumps(data))

        self.command("export")
        todos_text = self.todos.read_text()
        self.assertIn("RIV-020 [BE] 無模組標籤網頁票** — zh: 無模組標籤網頁票; module: -; version: -;", todos_text)

        broken_cases = [
            ("missing_zh", "module: dev.tickets\nversion: 1.2.3\n\n### 目的分類\n單一段落\n"),
            ("missing_module", "zh: 測試\nversion: 1.2.3\n\n### 目的分類\n單一段落\n"),
            ("missing_version", "zh: 測試\nmodule: dev.tickets\n\n### 目的分類\n單一段落\n"),
            ("wrong_order", "module: dev.tickets\nzh: 測試\nversion: 1.2.3\n\n### 目的分類\n單一段落\n"),
            ("no_blank_line", "zh: 測試\nmodule: dev.tickets\nversion: 1.2.3\n### 目的分類\n單一段落\n"),
            ("no_blank_line_full_form", "zh: 測試\nmodule: dev.tickets\nversion: 1.2.3\n" + VALID_BODY),
        ]
        for name, bad_body in broken_cases:
            with self.subTest(case=name):
                case_data = json.loads(self.db.read_text())
                case_data["issues"] = [dict(issue(21, "RIV-021 BROKEN: Header"), body=bad_body)]
                self.db.write_text(json.dumps(case_data))
                err = self.command("export", code=1)
                self.assertIn("#21 RIV-021", err)
                self.assertIn("zh、module、version", err)

        partial_data = json.loads(self.db.read_text())
        partial_data["issues"] = [dict(issue(22, "RIV-022 [BE] 缺章節網頁票"), body="### 目的分類\n只有一段\n", labels=[])]
        self.db.write_text(json.dumps(partial_data))
        partial_err = self.command("export", code=1)
        self.assertIn("#22 RIV-022", partial_err)

    def test_export_and_next_number_read_untidy_titles(self):
        data = json.loads(self.db.read_text())
        data["issues"].extend([
            issue(77, "RIV-077 FIX:  Fix export"),
            dict(issue(78, "RIV-078 [FE]  Extra space"), body=VALID_BODY, labels=[dict(name="module:dev.tickets")]),
            issue(79, "RIV-079 FIX: \tTab subject"),
            issue(80, "RIV-080 FIX:   "),
        ])
        self.db.write_text(json.dumps(data))

        self.command("export")
        todos_text = self.todos.read_text()
        self.assertIn("RIV-077 FIX:  Fix export", todos_text)
        self.assertIn("RIV-078 [FE]  Extra space", todos_text)
        self.assertIn("RIV-079 FIX: \tTab subject", todos_text)
        self.assertIn("RIV-080 FIX:   ", todos_text)
        self.assertIn("RIV-081 ", self.command(*self.new_cmd))

    def test_rivendell_title_check_read_and_export(self):
        from scripts import tickets_check

        for title, outcome in (
            ("RIV-099 讓使用者查詢", "invalid"),
            ("RIV-099 [BE]: 讓使用者查詢", "invalid"),
            ("RIV-099: 讓使用者查詢", "invalid"),
            ("RIV-099 FIX: 讓使用者查詢", "valid"),
            ("RIV-099 [BE] 讓使用者查詢", "valid"),
            ("討論 RIV-099 讓使用者查詢", "outside"),
            ("OTHER-099 讓使用者查詢", "outside"),
        ):
            with self.subTest(title=title):
                item = dict(issue(42, title), body=VALID_BODY, type=dict(name="Feature"))
                invalid = outcome == "invalid"
                for repo in ("owner/rivendell", "current-repo", "owner/other"):
                    report = tickets_check.check_issues(repo, [item])
                    errors = [f["code"] for f in report["tickets"][0]["findings"] if f["severity"] == "error"]
                    expected = invalid and repo != "owner/other"
                    self.assertEqual(errors, ["rivendell-title-format"] if expected else [])
                    self.assertEqual(report["invalid"], int(expected))

                data = json.loads(self.db.read_text())
                data["issues"] = [item]
                self.db.write_text(json.dumps(data))
                self.todos.write_text("sentinel")
                rows = json.loads(self.command("list", "--json"))
                self.assertEqual([r["id"] for r in rows], ["RIV-099"] if outcome == "valid" else [])
                if invalid:
                    for args in (("show", "RIV-099"), ("export",)):
                        error = self.command(*args, code=1)
                        self.assertIn("#42 RIV-099", error)
                        self.assertIn("標題格式", error)
                    self.assertEqual(self.todos.read_text(), "sentinel")
                else:
                    self.command("export")
                    self.assertEqual(title in self.todos.read_text(), outcome == "valid")

    def test_title_classification_through_export(self):
        from scripts import tickets, tickets_check

        template = (SOURCE / ".github/ISSUE_TEMPLATE/ticket.yml").read_text(encoding="utf-8")
        default_title = json.loads(re.search(r"^title: (.+)$", template, re.M).group(1))
        for title, key in (
            (default_title, "#42"),
            ("riv-099 A: x", "RIV-099"),
            (" RIV-099 A: x", "RIV-099"),
            ("RIV- A: x", "#42"),
            ("RIV-099", "RIV-099"),
            ("RIV-099 A:x", "RIV-099"),
            ("Bug in page", None),
        ):
            with self.subTest(title=title), patch.object(tickets, "ROOT", self.root):
                item = dict(issue(42, title), body=VALID_BODY if key else "", type=None)
                report = tickets_check.check_issues("owner/rivendell", [item])
                findings = report["tickets"][0]["findings"]
                self.assertEqual(report["invalid"], int(bool(key)))
                self.todos.write_text("sentinel")
                stderr = io.StringIO()
                with patch.object(tickets, "gh_json", return_value=[item]), redirect_stderr(stderr):
                    rows = tickets.read_tickets()
                    self.assertEqual(rows, [])
                    if key:
                        self.assertIn("rivendell-title-format", [f["code"] for f in findings])
                        self.assertEqual(list(rows.skipped), [key])
                        self.assertIn("#42", stderr.getvalue())
                        self.assertEqual(tickets.next_ticket_number(rows), 1 if key == "#42" else 100)
                        with self.assertRaises(tickets.InvalidForm):
                            tickets.export(rows)
                        self.assertEqual(self.todos.read_text(), "sentinel")
                    else:
                        self.assertEqual([f["severity"] for f in findings], ["warning"])
                        self.assertEqual(report["summary"][0]["name"], "非票單")
                        tickets.require_complete(rows)
                        tickets.export(rows)
                        self.assertRegex(stderr.getvalue(), r"非票單.*1.*#42")
                        self.assertNotIn(title, self.todos.read_text())

    def test_export_accounts_for_every_issue(self):
        from scripts import tickets

        items = [issue(1, "RIV-001 A: Good"), issue(2, "Bug"), issue(3, "Discussion")]
        self.todos.write_text("sentinel")
        for mixed in (False, True):
            answer = items + ([issue(4, "RIV-")] if mixed else [])
            stderr = io.StringIO()
            with self.subTest(mixed=mixed), patch.object(tickets, "ROOT", self.root), redirect_stderr(stderr):
                with patch.object(tickets, "gh_json", return_value=answer):
                    rows = tickets.read_tickets()
                self.assertEqual(rows.total, len(answer))
                self.assertEqual(len(rows) + len(rows.skipped) + len(rows.non_tickets), rows.total)
                self.assertEqual(tickets.lookup(rows, "RIV-001")["number"], 1)
                rows.pop()
                with self.assertRaisesRegex(tickets.TicketsUnreadable, "筆數不符"):
                    tickets.export(rows)
                self.assertEqual(self.todos.read_text(), "sentinel")
                summaries = [line for line in stderr.getvalue().splitlines() if "非票單" in line]
                self.assertEqual(len(summaries), 1)
                self.assertRegex(summaries[0], r"2 筆.*#2.*#3")

    def test_new_round_trip_or_no_write(self):
        from scripts import ticket_form

        initial = self.db.read_text()
        defaults = dict(slug="TEST", title="查詢資料", zh="查詢", module="test")
        for field in (*defaults, "body", "note"):
            for value in ("<!--", "-->", "\n", "", "   ", "### 目的分類", "```", " TEST", "TEST ", "A<!--x-->B"):
                with self.subTest(field=field, value=value):
                    self.db.write_text(initial)
                    fields = defaults.copy()
                    if field in fields:
                        fields[field] = value
                    content = VALID_BODY.rstrip("\n")
                    if field == "body":
                        content = value + "\n" + content
                    self.valid_body.write_text(content)
                    args = ["new", "--body-file", str(self.valid_body)]
                    args.extend(f"--{name}={text}" for name, text in fields.items())
                    if field == "note" and value:
                        args.append("--note=" + value)
                        content += "\n\n" + value
                    result = subprocess.run(
                        [sys.executable, self.cli, *args], cwd=self.root, text=True, capture_output=True,
                        env=dict(os.environ, SK_GH_BIN=str(self.binary)),
                    )
                    self.assertNotIn("Traceback", result.stderr)
                    if result.returncode:
                        self.assertIn(result.returncode, (1, 2))
                        self.assertEqual(self.db.read_text(), initial)
                        continue
                    created = json.loads(self.db.read_text())["issues"][-1]
                    findings = ticket_form.check_ticket(created["title"], created["body"])
                    self.assertFalse(ticket_form.has_errors(findings), findings)
                    row, = json.loads(self.command("list", "--json"))
                    expected = dict(fields, id="RIV-001", version="-", note=content)
                    self.assertEqual({key: row[key] for key in expected}, expected)

    def test_new_number_protects_against_unreadable_open_and_closed_titles(self):
        data = json.loads(self.db.read_text())
        data["issues"].extend([
            issue(11, "RIV-010 GOOD: Readable ticket"),
            issue(12, "RIV-095"),
            issue(13, "RIV-096 缺代碼的開放票"),
            dict(issue(14, "RIV-120: 關閉且標題不符格式"), state="CLOSED", stateReason="NOT_PLANNED"),
            dict(issue(15, "RIV-121 [BE]: 多冒號關閉票"), state="CLOSED", stateReason="COMPLETED"),
            issue(16, "Discuss RIV-999 later"),
            issue(17, "ERP-500 [BE] Other project"),
        ])
        self.db.write_text(json.dumps(data))

        listed = json.loads(self.command("list", "--json"))
        self.assertEqual([row["id"] for row in listed], ["RIV-010"])
        self.assertIn("RIV-122 ", self.command(*self.new_cmd))

        data = json.loads(self.db.read_text())
        data["issues"].append(issue(18, "RIV-130\nmultiline unreadable open title"))
        self.db.write_text(json.dumps(data))
        self.assertIn("RIV-131 ", self.command(*self.new_cmd))

    def test_check_and_tickets_readers_shape_matrix_and_non_list_responses(self):
        import contextlib
        import io
        from unittest.mock import patch
        from scripts import tickets

        missing = object()
        matrix_values = (
            ("missing", missing),
            ("null", None),
            ("number", 1),
            ("text", "text"),
            ("list", []),
            ("object", {}),
            ("true", True),
            ("empty text", ""),
            ("unknown text", "unknown"),
        )

        def run_main(argv, payload):
            out, err = io.StringIO(), io.StringIO()
            with (
                patch.object(sys, "argv", ["tickets.py", *argv]),
                patch.object(tickets, "gh_json", return_value=payload),
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
            ):
                code = tickets.main()
            return code, out.getvalue(), err.getvalue()

        def base_check_issue():
            return {
                "number": 1,
                "title": "RIV-001 [BE] 檢查票單格式",
                "body": VALID_BODY,
                "state": "open",
                "labels": [{"name": "module:dev.tickets"}],
                "type": {"name": "Feature"},
            }

        def base_read_issue():
            return issue(11, "RIV-001 TEST: Example")

        for value_name, bad_payload in (
            ("null", None),
            ("number", 1),
            ("text", "text"),
            ("object", {}),
            ("true", True),
            ("empty text", ""),
            ("unknown text", "unknown"),
        ):
            with self.subTest(target="tickets_check_non_list", value=value_name):
                code, out, err = run_main(["check", "--repo", "owner/demo", "--json"], bad_payload)
                self.assertEqual(code, 2)
                self.assertIn("未判讀", err)
                self.assertEqual(json.loads(out)["status"], "未判讀")
            with self.subTest(target="tickets_check_non_object_item", value=value_name):
                code, out, err = run_main(["check", "--repo", "owner/demo", "--json"], [[bad_payload]])
                self.assertEqual(code, 2)
                self.assertIn("未判讀", err)
                self.assertEqual(json.loads(out)["status"], "未判讀")
            with self.subTest(target="tickets_read_non_list", value=value_name):
                code, _, err = run_main(["list", "--json"], bad_payload)
                self.assertEqual(code, 2)
                self.assertIn("未判讀", err)
            with self.subTest(target="tickets_read_non_object_item", value=value_name):
                code, _, err = run_main(["list", "--json"], [bad_payload])
                self.assertEqual(code, 2)
                self.assertIn("未判讀", err)

        code, out, err = run_main(["check", "--repo", "owner/demo", "--json"], [[[]]])
        self.assertEqual(code, 2)
        self.assertIn("未判讀", err)
        self.assertEqual(json.loads(out)["status"], "未判讀")

        code, _, err = run_main(["list", "--json"], [[]])
        self.assertEqual(code, 2)
        self.assertIn("未判讀", err)

        check_expected_ok = {
            "number": {"number"},
            "title": {"text", "empty text", "unknown text"},
            "body": {"null", "text", "empty text", "unknown text"},
            "state": set(),
            "labels": {"list"},
            "labels[]": set(),
            "labels[].name": {"text", "unknown text"},
            "type": {"null"},
            "type.name": {"text", "unknown text"},
        }
        for field_name, allowed in check_expected_ok.items():
            for value_name, value in matrix_values:
                if field_name.endswith("[]") and value is missing:
                    continue
                with self.subTest(target="tickets_check", field=field_name, value=value_name):
                    row = base_check_issue()
                    if field_name == "labels[]":
                        row["labels"] = [value]
                    elif field_name == "labels[].name":
                        row["labels"] = [{} if value is missing else {"name": value}]
                    elif field_name == "type.name":
                        row["type"] = {} if value is missing else {"name": value}
                    elif value is missing:
                        del row[field_name]
                    else:
                        row[field_name] = value
                    code, out, err = run_main(["check", "--repo", "owner/demo", "--json"], [[row]])
                    parsed = json.loads(out)
                    if value_name in allowed:
                        self.assertIn(code, (0, 1))
                        self.assertEqual(parsed["status"], "checked")
                        self.assertEqual(parsed["total"], 1)
                    else:
                        self.assertEqual(code, 2)
                        self.assertIn("未判讀", err)
                        self.assertEqual(parsed["status"], "未判讀")

        for valid_state, expected_total in (("open", 1), ("OPEN", 1), ("closed", 0), ("CLOSED", 0)):
            row = base_check_issue()
            row["state"] = valid_state
            code, out, _ = run_main(["check", "--repo", "owner/demo", "--json"], [[row]])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["total"], expected_total)

        bad_closed = base_check_issue()
        bad_closed["state"] = "closed"
        bad_closed["labels"] = None
        code, out, err = run_main(["check", "--repo", "owner/demo", "--json"], [[bad_closed]])
        self.assertEqual(code, 2)
        self.assertIn("未判讀", err)
        self.assertEqual(json.loads(out)["status"], "未判讀")

        read_expected_ok = {
            "number": {"number"},
            "title": {"text", "empty text", "unknown text"},
            "body": {"null", "text", "empty text", "unknown text"},
            "state": set(),
            "labels": {"list"},
            "labels[]": set(),
            "labels[].name": {"text", "unknown text"},
            "stateReason": {"null", "empty text"},
            "closedAt": {"null"},
            "url": {"text", "unknown text"},
        }
        for field_name, allowed in read_expected_ok.items():
            for value_name, value in matrix_values:
                if field_name.endswith("[]") and value is missing:
                    continue
                with self.subTest(target="tickets_read", field=field_name, value=value_name):
                    row = base_read_issue()
                    if field_name == "labels[]":
                        row["labels"] = [value]
                    elif field_name == "labels[].name":
                        row["labels"] = [{} if value is missing else {"name": value}]
                    elif value is missing:
                        del row[field_name]
                    else:
                        row[field_name] = value
                    code, out, err = run_main(["list", "--json"], [row])
                    if value_name in allowed:
                        self.assertEqual(code, 0)
                        self.assertIsInstance(json.loads(out), list)
                    else:
                        self.assertEqual(code, 2)
                        self.assertIn("未判讀", err)

        for state_text, reason_text, expected_status in (
            ("open", None, "open"),
            ("OPEN", "", "open"),
            ("closed", "COMPLETED", "done"),
            ("CLOSED", "NOT_PLANNED", "dropped"),
        ):
            row = base_read_issue()
            row.update(state=state_text, stateReason=reason_text, closedAt="2026-12-23T20:00:00Z")
            code, out, _ = run_main(["list", "--json"], [row])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)[0]["status"], expected_status)

        non_riv_bad_state = issue(12, "Old specification")
        non_riv_bad_state["state"] = "unknown"
        code, _, err = run_main(["list", "--json"], [non_riv_bad_state])
        self.assertEqual(code, 2)
        self.assertIn("未判讀", err)

        data = json.loads(self.db.read_text())
        for bad_state in ("unknown", 1):
            data["open_pages"] = {"owner/state": [[dict(base_check_issue(), state=bad_state)]]}
            self.db.write_text(json.dumps(data))
            err = self.command("check", "--repo", "owner/state", code=2)
            self.assertIn("未判讀", err)

        data["issues"] = [
            dict(issue(126, "RIV-089 TEST: Null body"), body=None),
            issue(87, "RIV-086 TEST: Good"),
        ]
        self.db.write_text(json.dumps(data))
        res_list = subprocess.run(
            [sys.executable, self.cli, "list", "--json"],
            cwd=self.root,
            env={**os.environ, "SK_GH_BIN": str(self.binary)},
            text=True,
            capture_output=True,
        )
        self.assertEqual(res_list.returncode, 0, res_list.stderr)
        self.assertIn("#126 RIV-089", res_list.stderr)
        self.assertEqual([item["id"] for item in json.loads(res_list.stdout)], ["RIV-086"])
        export_err = self.command("export", code=1)
        self.assertIn("#126 RIV-089", export_err)

    def test_export_comments_around_old_header(self):
        from scripts import ticket_form, ticket_form_test

        data = json.loads(self.db.read_text())
        data["issues"] = []
        for line, body, note in ticket_form_test.commented_header_cases():
            title = f"RIV-{100 + line} [BE] 測試表頭註解"
            self.assertEqual(ticket_form.check_ticket(title, body, issue_type="Feature"), [])
            self.assertEqual(ticket_form.parse_rivendell_body(body)[3], note)
            data["issues"].append(dict(issue(100 + line, title), body=body))
        self.db.write_text(json.dumps(data))
        self.command("export")
        exported = self.todos.read_text()
        for line, _, note in ticket_form_test.commented_header_cases():
            with self.subTest(line=line):
                row = next(row for row in exported.splitlines() if f"**RIV-{100 + line} " in row)
                self.assertIn("module: dev.tickets; version: -; " + "; ".join(filter(None, note.splitlines())), row)

    def test_export_agrees_with_check_ticket_on_web_form_and_seeded_bodies(self):
        from scripts import ticket_form, ticket_form_test

        web_version_body = ticket_form_test.build_body({"目的分類": "version: 2.0 is visible to users"})
        self.assertFalse(
            ticket_form.has_errors(
                ticket_form.check_ticket(ticket_form_test.VALID_TITLE, web_version_body, issue_type="Feature")
            )
        )
        data = json.loads(self.db.read_text())
        data["issues"] = [
            dict(
                issue(90, "RIV-090 [BE] 顯示版本號給使用者"),
                body=web_version_body,
                labels=[dict(name="module:dev.tickets")],
            )
        ]
        self.db.write_text(json.dumps(data))
        self.command("export")
        self.assertIn("RIV-090 [BE] 顯示版本號給使用者", self.todos.read_text())

        for case_name, bad_body in (
            ("text_before_header", "前置說明\nmodule: dev.tickets\nzh: 舊票\nversion: 1.2.3\n\n" + VALID_BODY),
            ("empty_line_before_header", "\nzh: 舊票\nmodule: dev.tickets\nversion: 1.2.3\n\n" + VALID_BODY),
            ("fenced_heading_before_header", "```markdown\n### 目的分類\n```\nversion: 2\n\n" + VALID_BODY),
        ):
            with self.subTest(case=case_name):
                broken_data = json.loads(self.db.read_text())
                broken_data["issues"] = [dict(issue(91, "RIV-091 BROKEN: Header"), body=bad_body)]
                self.db.write_text(json.dumps(broken_data))
                err = self.command("export", code=1)
                self.assertIn("#91 RIV-091", err)
                self.assertIn("zh、module、version", err)

        seeded = ticket_form_test.generate_agreement_bodies(seed=76006, count=800)
        accepted_issues = []
        expected_ids = []
        for offset, (_, body) in enumerate(seeded):
            ticket_id = f"RIV-{100 + offset}"
            title = f"{ticket_id} [BE] 測試一致匯出 {offset}"
            if not ticket_form.has_errors(ticket_form.check_ticket(title, body, issue_type="Feature")):
                accepted_issues.append(
                    dict(
                        issue(100 + offset, title),
                        body=body,
                        labels=[dict(name="module:dev.tickets")],
                    )
                )
                expected_ids.append(ticket_id)

        self.assertGreaterEqual(len(accepted_issues), 200)
        batch_data = json.loads(self.db.read_text())
        batch_data["issues"] = accepted_issues
        self.db.write_text(json.dumps(batch_data))
        self.command("export")
        exported_lines = [line for line in self.todos.read_text().splitlines() if line.startswith("- [")]
        self.assertEqual(len(exported_lines), len(expected_ids))
        exported_text = "\n".join(exported_lines)
        for ticket_id in expected_ids:
            self.assertIn(f"**{ticket_id} ", exported_text)

    def test_released_keeps_body_edit_and_new_label_between_comment_and_last_write(self):
        from scripts import tickets as tickets_mod

        self.seed(None)
        data = json.loads(self.db.read_text(encoding="utf-8"))
        data["labels"] = [
            "module:test",
            "keep-label",
            "drop-label",
            "added-after-comment",
            "status:review",
        ]
        target = next(item for item in data["issues"] if item["title"].startswith("RIV-001"))
        target["body"] = "zh: 舊標題\nmodule: test\nversion: -\n\n舊說明\n"
        target["labels"] = [
            {"name": "module:test"},
            {"name": "keep-label"},
            {"name": "drop-label"},
        ]
        self.db.write_text(json.dumps(data), encoding="utf-8")

        real_write_issue = tickets_mod.write_issue

        def mutate_after_comment(path="", **fields):
            result = real_write_issue(path, **fields)
            if path.endswith("/comments"):
                live = json.loads(self.db.read_text(encoding="utf-8"))
                live_issue = next(item for item in live["issues"] if item["title"].startswith("RIV-001"))
                live_issue["body"] = "zh: 評論後新標題\nmodule: test\nversion: -\n\n舊說明\n評論後補充\n"
                live_issue["labels"] = [
                    {"name": "module:test"},
                    {"name": "keep-label"},
                    {"name": "added-after-comment"},
                ]
                self.db.write_text(json.dumps(live), encoding="utf-8")
            return result

        with patch.dict(os.environ, SK_GH_BIN=str(self.binary)), \
                patch.object(tickets_mod, "ROOT", self.root), \
                patch.object(tickets_mod, "write_issue", side_effect=mutate_after_comment):
            row = tickets_mod.lookup(tickets_mod.read_tickets(), "RIV-001")
            tickets_mod.released(row, "1.0.0", "abc1234")

        final = json.loads(self.db.read_text(encoding="utf-8"))
        final_issue = next(item for item in final["issues"] if item["title"].startswith("RIV-001"))
        self.assertEqual(
            final_issue["body"],
            "zh: 評論後新標題\nmodule: test\nversion: 1.0.0\n\n舊說明\n評論後補充\n",
        )
        final_labels = [item["name"] for item in final_issue["labels"]]
        self.assertEqual(final_labels, ["module:test", "keep-label", "added-after-comment", "status:review"])
        self.assertNotIn("drop-label", final_labels)
        self.assertEqual(final["comments"], ["released in 1.0.0 (abc1234)"])

    def test_released_refuses_when_newer_version_appears_between_comment_and_last_write(self):
        from scripts import tickets as tickets_mod

        for status_label, expected_error in (
            ("status:review", "already has version 2.0.0"),
            ("status:in-progress", "needs a newer one"),
        ):
            with self.subTest(status_label=status_label):
                self.setUp()
                self.seed(None)
                data = json.loads(self.db.read_text(encoding="utf-8"))
                data["labels"] = ["module:test", "status:review", "status:in-progress"]
                self.db.write_text(json.dumps(data), encoding="utf-8")

                real_write_issue = tickets_mod.write_issue
                patch_calls = []

                def mutate_to_newer_version(path="", **fields):
                    if path and not path.endswith("/comments"):
                        patch_calls.append((path, fields))
                    result = real_write_issue(path, **fields)
                    if path.endswith("/comments"):
                        live = json.loads(self.db.read_text(encoding="utf-8"))
                        live_issue = next(item for item in live["issues"] if item["title"].startswith("RIV-001"))
                        live_issue["body"] = live_issue["body"].replace("version: -", "version: 2.0.0")
                        live_issue["labels"] = [{"name": "module:test"}, {"name": status_label}]
                        self.db.write_text(json.dumps(live), encoding="utf-8")
                    return result

                with patch.dict(os.environ, SK_GH_BIN=str(self.binary)), \
                        patch.object(tickets_mod, "ROOT", self.root), \
                        patch.object(tickets_mod, "write_issue", side_effect=mutate_to_newer_version):
                    row = tickets_mod.lookup(tickets_mod.read_tickets(), "RIV-001")
                    with self.assertRaisesRegex(ValueError, expected_error):
                        tickets_mod.released(row, "1.0.0", "abc1234")

                self.assertEqual(patch_calls, [])
                final = json.loads(self.db.read_text(encoding="utf-8"))
                final_issue = next(item for item in final["issues"] if item["title"].startswith("RIV-001"))
                self.assertIn("version: 2.0.0", final_issue["body"])
                self.assertEqual([item["name"] for item in final_issue["labels"]], ["module:test", status_label])

    def test_released_second_run_repairs_after_failed_patch_write(self):
        from scripts import tickets as tickets_mod

        self.seed(None)
        real_write_issue = tickets_mod.write_issue
        failed = {"once": False}

        def fail_first_patch(path="", **fields):
            if path and not path.endswith("/comments") and not failed["once"]:
                failed["once"] = True
                raise tickets_mod.TicketsUnreadable("patch failed")
            return real_write_issue(path, **fields)

        with patch.dict(os.environ, SK_GH_BIN=str(self.binary)), \
                patch.object(tickets_mod, "ROOT", self.root), \
                patch.object(tickets_mod, "write_issue", side_effect=fail_first_patch):
            row = tickets_mod.lookup(tickets_mod.read_tickets(), "RIV-001")
            with self.assertRaises(tickets_mod.TicketsUnreadable):
                tickets_mod.released(row, "1.0.0", "abc1234")
            half = tickets_mod.lookup(tickets_mod.read_tickets(), "RIV-001")
            self.assertEqual((half["version"], half["status"]), ("-", "open"))
            tickets_mod.released(half, "1.0.0", "abc1234")
            repaired = tickets_mod.lookup(tickets_mod.read_tickets(), "RIV-001")
            self.assertEqual((repaired["version"], repaired["status"]), ("1.0.0", "review"))

    def test_replace_version_line_keeps_comments_and_rest_of_body_byte_for_byte(self):
        from scripts import ticket_form, tickets as tickets_mod

        header_cases = [
            ("before_after_space", "zh: 測試", "module: test", "version: <!--note-->-", "", ["<!--note-->"]),
            ("before_no_space", "zh: 測試", "module: test", "version:<!--note--> -", "", ["<!--note-->"]),
            ("before_two_comments", "zh: 測試", "module: test", "version: <!--a--> <!--b-->-", "", ["<!--a-->", "<!--b-->"]),
            ("before_fake_version_comment", "zh: 測試", "module: test", "version: <!-- version: 9.9.9 -->-", "", ["<!-- version: 9.9.9 -->"]),
            ("inside_single_comment", "zh: 測試", "module: test", "version: 1.<!--mid-->0.0", "", ["<!--mid-->"]),
            ("inside_two_comments", "zh: 測試", "module: test", "version: 1.<!--a-->2.<!--b-->3", "", ["<!--a-->", "<!--b-->"]),
            ("inside_nested_open_marker", "zh: 測試", "module: test", "version: 0.<!-- <!-- -->1.0", "", ["<!-- <!-- -->"]),
            ("after_direct", "zh: 測試", "module: test", "version: -<!--after-->", "", ["<!--after-->"]),
            ("after_with_space", "zh: 測試", "module: test", "version: - <!--after-->", "", ["<!--after-->"]),
            ("after_two_comments", "zh: 測試", "module: test", "version: -<!--a--><!--b-->", "", ["<!--a-->", "<!--b-->"]),
            ("after_multiline_to_blank", "zh: 測試", "module: test", "version: -<!-- multi", "closing comment -->", ["<!-- multi"]),
            ("around_simple", "zh: 測試", "module: test", "version: <!--before-->-<!--after-->", "", ["<!--before-->", "<!--after-->"]),
            ("around_and_inside", "zh: 測試", "module: test", "version: <!--before-->1.<!--inside-->0.0<!--after-->", "", ["<!--before-->", "<!--inside-->", "<!--after-->"]),
            ("around_with_spaces_and_trailing", "zh: 測試", "module: test", "version: <!--before--> - <!--after--> ", "", ["<!--before-->", "<!--after-->"]),
            ("header_comments_and_backticks", "zh: <!--z-->測試", "module: <!--m-->test", "version: <!--b-->`<!--`-<!--a-->", "<!--blank-->", ["<!--b-->", "<!--a-->"]),
        ]
        self.assertGreaterEqual(len(header_cases), 12)
        split_re = re.compile(r"((?:[^\r\n]*(?:\r\n|\r|\n)){2})([^\r\n]*)(\r\n|\r|\n)?(.*)", re.S)
        note_lines = ("第一行說明", "", "- 項目 A", "  保留縮排與尾端空白  ", "")

        for name, zh_line, module_line, version_line, blank_line, comments in header_cases:
            for eol_name, eol in (("LF", "\n"), ("CRLF", "\r\n")):
                with self.subTest(case=name, eol=eol_name):
                    raw_body = eol.join([zh_line, module_line, version_line, blank_line, *note_lines])
                    orig_zh, orig_module, _, orig_note = ticket_form.parse_rivendell_body(raw_body)
                    row = {
                        "id": "RIV-092",
                        "title": "RIV-092 TEST: Comments",
                        "labels": ["module:test"],
                        "zh": orig_zh,
                        "module": orig_module,
                        "version": "-",
                        "note": orig_note or "",
                    }
                    updated = tickets_mod.replace_version_line(raw_body, row, "1.2.3")
                    parsed_zh, parsed_module, parsed_version, parsed_note = ticket_form.parse_rivendell_body(updated)
                    self.assertEqual(parsed_version, "1.2.3")
                    self.assertEqual(parsed_zh, orig_zh)
                    self.assertEqual(parsed_module, orig_module)
                    self.assertEqual(parsed_note, orig_note)

                    before_orig, _, ending_orig, after_orig = split_re.fullmatch(raw_body).groups()
                    before_new, line2_new, ending_new, after_new = split_re.fullmatch(updated).groups()
                    self.assertEqual(before_new.encode("utf-8"), before_orig.encode("utf-8"))
                    self.assertEqual((ending_new or "").encode("utf-8"), (ending_orig or "").encode("utf-8"))
                    self.assertEqual(after_new.encode("utf-8"), after_orig.encode("utf-8"))
                    for comment in comments:
                        self.assertIn(comment, line2_new)

    def test_replace_version_line_refuses_mismatched_readback(self):
        from scripts import tickets as tickets_mod

        base_body = "zh: 標題\nmodule: test\nversion: -\n\n內文\n"
        base_row = {
            "id": "RIV-001",
            "title": "RIV-001 TEST: Check",
            "labels": ["module:test"],
            "zh": "標題",
            "module": "test",
            "version": "-",
            "note": "內文",
        }
        for bad_version in ("", " 1.2.3", "1.2.3<!--x-->", "1.2.3\nextra"):
            with self.subTest(bad_version=bad_version):
                with self.assertRaises(ValueError):
                    tickets_mod.replace_version_line(base_body, base_row, bad_version)

        for field, wrong_value in (("zh", "別的標題"), ("module", "other"), ("note", "別的內文")):
            with self.subTest(wrong_field=field):
                with self.assertRaises(ValueError):
                    tickets_mod.replace_version_line(base_body, dict(base_row, **{field: wrong_value}), "1.2.3")

        with self.assertRaises(ValueError):
            tickets_mod.replace_version_line("zh: 標題\nmodule: test\nnot-version: -\n\n內文\n", base_row, "1.2.3")

        self.seed(None)
        before = self.db.read_text(encoding="utf-8")
        with patch.dict(os.environ, SK_GH_BIN=str(self.binary)), \
                patch.object(tickets_mod, "ROOT", self.root):
            row = tickets_mod.lookup(tickets_mod.read_tickets(), "RIV-001")
            with self.assertRaises(ValueError):
                tickets_mod.released(row, "1.2.3<!--bad-->", "abc1234")
        self.assertEqual(self.db.read_text(encoding="utf-8"), before)

    def test_headerless_bodies_mark_released_twice_and_preserve_text(self):
        base_form = (
            "### 目的分類\n"
            "讓無標頭票單可以順利出版本\n\n"
            "### 背景與目的\n"
            "網頁開票不帶三行標頭\n\n"
            "### 規格說明\n"
            "- 資料流：沒碰\n"
            "- 權限：沒碰\n"
            "- 不做：不改寫原內文\n\n"
            "### 驗收標準\n"
            "- [ ] 驗證可重複標記版本\n"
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
                self.seed(None)
                data = json.loads(self.db.read_text(encoding="utf-8"))
                data["labels"] = ["module:test"]
                target = next(item for item in data["issues"] if item["title"].startswith("RIV-001"))
                target["body"] = raw_body
                target["labels"] = [{"name": "module:test"}]
                self.db.write_text(json.dumps(data), encoding="utf-8")
                short_100 = self.seed_release("1.0.0", ("RIV-001",))
                short_101 = self.seed_release("1.0.1", ("RIV-001",))

                self.command("mark-released", "RIV-001", "1.0.0", short_100)
                first_row = json.loads(self.command("show", "RIV-001", "--json"))
                self.assertEqual((first_row["version"], first_row["status"]), ("1.0.0", "review"))
                after_first = json.loads(self.db.read_text(encoding="utf-8"))
                first_target = next(item for item in after_first["issues"] if item["title"].startswith("RIV-001"))
                first_body = first_target["body"]
                self.assertTrue(first_body.endswith(raw_body))

                writes_after_first = len(after_first["writes"])
                self.command("mark-released", "RIV-001", "1.0.0", short_100)
                after_repeat = json.loads(self.db.read_text(encoding="utf-8"))
                self.assertEqual(len(after_repeat["writes"]), writes_after_first)
                repeat_target = next(item for item in after_repeat["issues"] if item["title"].startswith("RIV-001"))
                self.assertEqual(repeat_target["body"], first_body)

                repeat_target["labels"] = [{"name": "module:test"}, {"name": "status:in-progress"}]
                self.db.write_text(json.dumps(after_repeat), encoding="utf-8")
                self.command("mark-released", "RIV-001", "1.0.1", short_101)
                second_row = json.loads(self.command("show", "RIV-001", "--json"))
                self.assertEqual((second_row["version"], second_row["status"]), ("1.0.1", "review"))
                after_second = json.loads(self.db.read_text(encoding="utf-8"))
                second_body = next(item for item in after_second["issues"] if item["title"].startswith("RIV-001"))["body"]
                self.assertTrue(second_body.endswith(raw_body))
                self.assertIn("version: 1.0.1", second_body)

    def test_set_status_refuses_when_version_and_review_appear_between_reads(self):
        import argparse
        from scripts import tickets as tickets_mod

        self.seed(None)
        data = json.loads(self.db.read_text(encoding="utf-8"))
        data["labels"] = ["module:test"]
        self.db.write_text(json.dumps(data), encoding="utf-8")

        real_read = tickets_mod.read_tickets
        reads = {"count": 0}
        mutated_snapshot = {}

        def read_with_concurrent_release(*args, **kwargs):
            rows = real_read(*args, **kwargs)
            reads["count"] += 1
            if reads["count"] == 1:
                live = json.loads(self.db.read_text(encoding="utf-8"))
                target = next(item for item in live["issues"] if item["title"].startswith("RIV-001"))
                target["body"] = target["body"].replace("version: -", "version: 1.2.3", 1)
                target["labels"] = [{"name": "module:test"}, {"name": "status:review"}]
                self.db.write_text(json.dumps(live), encoding="utf-8")
                mutated_snapshot["text"] = self.db.read_text(encoding="utf-8")
            return rows

        with patch.dict(os.environ, SK_GH_BIN=str(self.binary)), \
                patch.object(tickets_mod, "ROOT", self.root), \
                patch.object(tickets_mod, "read_tickets", side_effect=read_with_concurrent_release):
            with self.assertRaisesRegex(ValueError, "only acceptance and a release"):
                tickets_mod.run(argparse.Namespace(command="set-status", ticket="RIV-001", status="in-progress"))

        self.assertEqual(reads["count"], 2)
        self.assertEqual(self.db.read_text(encoding="utf-8"), mutated_snapshot["text"])
        final = json.loads(self.db.read_text(encoding="utf-8"))
        self.assertEqual(final["writes"], [])
        self.assertEqual(final["labels"], ["module:test"])

    def test_acceptance_return_works_and_rechecks_last_read(self):
        from scripts import tickets as tickets_mod

        args = self.acceptance()
        failed = self.text.replace("pass", "fail")
        self.form.write_text(failed)
        self.command(*args, code=1)
        data = json.loads(self.db.read_text(encoding="utf-8"))
        self.assertEqual(data["comments"], [failed])
        self.assertEqual(data["issues"][-1]["labels"], [{"name": "status:in-progress"}])

        self.setUp()
        self.acceptance()
        with patch.dict(os.environ, SK_GH_BIN=str(self.binary)), \
                patch.object(tickets_mod, "ROOT", self.root):
            stale_row = tickets_mod.lookup(tickets_mod.read_tickets(), "RIV-001")
            live = json.loads(self.db.read_text(encoding="utf-8"))
            live["issues"][-1]["labels"] = [{"name": "status:in-progress"}]
            self.db.write_text(json.dumps(live), encoding="utf-8")
            before = self.db.read_text(encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Expected open review ticket with version"):
                tickets_mod.write_ticket_state(stale_row, "in-progress", from_acceptance=True)
        self.assertEqual(self.db.read_text(encoding="utf-8"), before)

if __name__ == "__main__":
    if Path(__file__).name == "fake-gh":
        fake_gh()
    else:
        unittest.main()
