"""Flow and helper tests for RIV-066 fix round using fake gh and claude."""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import ticket_gate_select  # noqa: E402
from ticket_gate_test import FAKE_CLAUDE  # noqa: E402
from ticket_gate_test import SCRIPT  # noqa: E402
from ticket_gate_test import claude_ok  # noqa: E402
from ticket_gate_test import make_comment  # noqa: E402
from ticket_gate_test import make_court  # noqa: E402
from ticket_gate_test import make_issue  # noqa: E402
from ticket_gate_test import valid_items  # noqa: E402

FAKE_GH_FLOW = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

root = Path(os.environ["FAKE_GH_DIR"])
state_file, calls_file = root / "gh_state.json", root / "gh_calls.json"
state = json.loads(state_file.read_text(encoding="utf-8"))
calls = json.loads(calls_file.read_text(encoding="utf-8"))
args = sys.argv[1:]
stdin_text = sys.stdin.read() if not sys.stdin.isatty() else ""
calls.append({"args": args, "stdin": stdin_text})
calls_file.write_text(json.dumps(calls, ensure_ascii=False), encoding="utf-8")
if state.get("fail"):
    print("network down", file=sys.stderr)
    sys.exit(1)
if not args or args[0] != "api":
    sys.exit(9)
method, rest = ("GET", args[1:])
if rest and rest[0] == "--method":
    method, rest = rest[1], rest[2:]
endpoint = rest[0]
issue_num = endpoint.split("/issues/")[1].split("/")[0] if "/issues/" in endpoint else ""
if method == "GET" and "/issues?" in endpoint:
    print(json.dumps([state.get("issues", [])], ensure_ascii=False))
    sys.exit(0)
if method == "GET" and "/comments" in endpoint:
    if issue_num in set(state.get("fail_comments_get", [])):
        print(f"cannot read comments {issue_num}", file=sys.stderr)
        sys.exit(1)
    print(json.dumps([state.get("comments", {}).get(issue_num, [])], ensure_ascii=False))
    sys.exit(0)
if method == "GET" and "/labels" in endpoint:
    print(json.dumps([state.get("labels", [])], ensure_ascii=False))
    sys.exit(0)
if method == "POST" and endpoint.endswith("/comments"):
    if issue_num in set(state.get("fail_comments_post", [])):
        print(f"comment write failed {issue_num}", file=sys.stderr)
        sys.exit(1)
if method == "DELETE" and "/labels/" in endpoint:
    state.setdefault("delete_attempts", []).append(endpoint)
    state_file.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    if issue_num in set(state.get("fail_delete", [])):
        print(f"delete failed {issue_num}", file=sys.stderr)
        sys.exit(1)
if method in ("POST", "DELETE"):
    entry = {"method": method, "endpoint": endpoint}
    if method == "POST":
        body = json.loads(stdin_text) if stdin_text.strip() else {}
        entry["body"] = body
        if endpoint.endswith("/labels") and "/issues/" not in endpoint:
            state.setdefault("labels", []).append({"name": body["name"]})
    state.setdefault("writes", []).append(entry)
    state_file.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    if method == "POST":
        print(json.dumps({"ok": True}))
    sys.exit(0)
sys.exit(8)
"""


class TicketGateSelectTests(unittest.TestCase):
    def test_select_other_tickets_ranks_by_words_and_chinese_bigrams_then_newest(self) -> None:
        target = make_issue(50, "RIV-050", title_suffix="門下省審票系統 auth cache")
        issues = [target]
        for num in range(1, 121):
            if num == 50:
                continue
            issues.append(make_issue(num, f"RIV-{num:03d}", title_suffix=f"雜項任務 {num}"))
        issues = [item for item in issues if item["number"] not in (2, 3, 4, 5)] + [
            make_issue(2, "RIV-002", title_suffix="門下省審票規則 auth cache"),
            make_issue(3, "RIV-003", title_suffix="門下省規則"),
            make_issue(4, "RIV-004", title_suffix="Improve AUTH handling"),
            make_issue(5, "RIV-005", title_suffix="Improve auth handling"),
        ]
        selected = ticket_gate_select.select_other_tickets(target, issues)
        nums = [item["number"] for item in selected]
        self.assertEqual(len(selected), 60)
        self.assertNotIn(50, nums)
        self.assertEqual(nums[0], 2)
        self.assertEqual(nums[1], 3)
        self.assertEqual(nums[2:4], [5, 4])
        self.assertEqual(nums[4:8], [120, 119, 118, 117])

    def test_select_other_tickets_caps_878_and_respects_created_at(self) -> None:
        target = make_issue(1, "RIV-001", title_suffix="進貨單匯出")
        issues = [target] + [
            make_issue(num, f"RIV-{num:04d}", title_suffix=f"無關工單 {num}")
            for num in range(2, 879)
        ]
        issues[10]["created_at"] = "2026-12-26T23:59:59Z"
        selected = ticket_gate_select.select_other_tickets(target, issues)
        self.assertEqual(len(selected), 60)
        self.assertEqual(selected[0]["number"], issues[10]["number"])
        self.assertEqual(selected[1]["number"], 878)

    def test_select_module_has_no_shell_true(self) -> None:
        source = (SCRIPTS / "ticket_gate_select.py").read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "shell":
                        self.assertIsInstance(kw.value, ast.Constant)
                        self.assertFalse(kw.value.value)


class TicketGateFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project_dir = self.root / "proj"
        self.project_dir.mkdir()
        make_court(self.project_dir)
        self.state_dir = self.root / "state"
        self.fake_gh = self.root / "fake_gh.py"
        self.fake_claude = self.root / "fake_claude.py"
        for path, text in ((self.fake_gh, FAKE_GH_FLOW), (self.fake_claude, FAKE_CLAUDE)):
            path.write_text(text, encoding="utf-8")
            path.chmod(path.stat().st_mode | stat.S_IXUSR)
        self.set_gh([])
        self.set_claude([claude_ok(valid_items())])

    def set_gh(
        self,
        issues: list[dict],
        comments: dict[str, list[dict]] | None = None,
        labels: list[dict] | None = None,
        *,
        fail: bool = False,
        fail_comments_post: list[str] | None = None,
        fail_delete: list[str] | None = None,
        fail_comments_get: list[str] | None = None,
    ) -> None:
        payload = {
            "issues": issues,
            "comments": comments or {},
            "labels": labels or [],
            "fail": fail,
            "fail_comments_post": fail_comments_post or [],
            "fail_delete": fail_delete or [],
            "fail_comments_get": fail_comments_get or [],
        }
        (self.root / "gh_state.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        (self.root / "gh_calls.json").write_text("[]", encoding="utf-8")

    def set_claude(self, responses: list) -> None:
        (self.root / "claude_responses.json").write_text(
            json.dumps(responses, ensure_ascii=False), encoding="utf-8"
        )
        (self.root / "claude_calls.json").write_text("[]", encoding="utf-8")

    def gh_state(self) -> dict:
        return json.loads((self.root / "gh_state.json").read_text(encoding="utf-8"))

    def gh_calls(self) -> list[dict]:
        return json.loads((self.root / "gh_calls.json").read_text(encoding="utf-8"))

    def claude_calls(self) -> list[dict]:
        return json.loads((self.root / "claude_calls.json").read_text(encoding="utf-8"))

    def run_gate(self, *args: str) -> subprocess.CompletedProcess:
        env = {
            **os.environ,
            "SK_GH_BIN": str(self.fake_gh),
            "SK_CLAUDE_BIN": str(self.fake_claude),
            "SK_GATE_STATE": str(self.state_dir),
            "FAKE_GH_DIR": str(self.root),
            "FAKE_CLAUDE_DIR": str(self.root),
        }
        cmd = [sys.executable, str(SCRIPT), *args, "--dir", str(self.project_dir)]
        return subprocess.run(cmd, env=env, text=True, capture_output=True, check=False)

    def test_pass_removes_owner_decide_and_returned_labels(self) -> None:
        gate_note = make_comment("OWNER", "2026-12-25T10:00:00Z", "門下省：退回（第 2 次）\n- asked（不通過）：缺理由")
        owner_reply = make_comment("OWNER", "2026-12-25T10:30:00Z", "老闆決定：已補充需求，同意放行")
        self.set_gh(
            [make_issue(66, "RIV-066", labels=["gate:returned", "owner:decide"])],
            {"66": [gate_note, owner_reply]},
        )
        proc = self.run_gate("review", "RIV-066", "--json")
        self.assertEqual((proc.returncode, json.loads(proc.stdout)["verdict"]), (0, "passed"))
        deleted = [
            entry["endpoint"]
            for entry in self.gh_state().get("writes", [])
            if entry["method"] == "DELETE"
        ]
        self.assertTrue(any("gate%3Areturned" in ep for ep in deleted))
        self.assertTrue(any("owner%3Adecide" in ep for ep in deleted))

    def test_next_owner_decide_skips_plain_or_body_change_and_rereviews_on_decision(self) -> None:
        gate_note = make_comment("OWNER", "2026-12-25T10:00:00Z", "門下省：退回（第 2 次）\n- asked（不通過）：缺理由")
        self.set_gh(
            [
                make_issue(
                    10, "RIV-010", labels=["gate:returned", "owner:decide"],
                    updated_at="2026-12-25T10:00:00Z",
                ),
                make_issue(
                    20, "RIV-020", body="zh: 已由負責人改寫\nmodule: tickets\nversion: -",
                    labels=["gate:returned", "owner:decide"],
                    updated_at="2026-12-25T11:00:00Z",
                ),
            ],
            {
                "10": [gate_note, make_comment("OWNER", "2026-12-25T10:30:00Z", "同意照此實作")],
                "20": [gate_note],
            },
        )
        proc_skip = self.run_gate("next", "--max", "5", "--json")
        self.assertEqual((proc_skip.returncode, json.loads(proc_skip.stdout)["results"]), (0, []))
        self.assertEqual(self.claude_calls(), [])

        self.set_gh(
            [
                make_issue(
                    10, "RIV-010", labels=["gate:returned", "owner:decide"],
                    updated_at="2026-12-25T10:30:00Z",
                ),
                make_issue(
                    20, "RIV-020", body="zh: 已由負責人改寫\nmodule: tickets\nversion: -",
                    labels=["gate:returned", "owner:decide"],
                    updated_at="2026-12-25T11:00:00Z",
                ),
            ],
            {
                "10": [gate_note, make_comment("OWNER", "2026-12-25T10:30:00Z", "老闆決定：同意照此實作")],
                "20": [gate_note, make_comment("OWNER", "2026-12-25T11:10:00Z", "Owner decision: proceed with updated body")],
            },
        )
        self.set_claude([claude_ok(valid_items()), claude_ok(valid_items())])
        proc_run = self.run_gate("next", "--max", "5", "--json")
        results = json.loads(proc_run.stdout)["results"]
        tickets = [item["ticket"] for item in results]
        self.assertEqual((proc_run.returncode, tickets), (0, ["RIV-010", "RIV-020"]))
        self.assertEqual(len(self.claude_calls()), 2)
        deletes = [
            item["endpoint"] for item in self.gh_state().get("writes", []) if item["method"] == "DELETE"
        ]
        self.assertTrue(any("/issues/10/labels/owner%3Adecide" in ep for ep in deletes))
        self.assertTrue(any("/issues/20/labels/owner%3Adecide" in ep for ep in deletes))

    def test_prompt_caps_other_tickets_at_60_and_writes_count_line(self) -> None:
        target = make_issue(10, "RIV-010", title_suffix="報表匯出 CSV 權限")
        others = [
            make_issue(num, f"RIV-{num:03d}", title_suffix=f"其他一般事項 {num}")
            for num in range(11, 95)
        ]
        others[0] = make_issue(11, "RIV-011", title_suffix="報表匯出 CSV 設定")
        self.set_gh([target, *others])
        proc = self.run_gate("review", "RIV-010", "--dry-run", "--json")
        self.assertEqual(proc.returncode, 0)
        prompt = self.claude_calls()[0]["stdin"]
        self.assertIn("Showing 60 of 84 other open tickets:", prompt)
        start = prompt.index("<<<OTHER_OPEN_TICKETS_START>>>")
        end = prompt.index("<<<OTHER_OPEN_TICKETS_END>>>")
        other_lines = [line for line in prompt[start:end].splitlines() if line.startswith("- ")]
        self.assertEqual(len(other_lines), 60)
        self.assertTrue(other_lines[0].startswith("- RIV-011:"))
        self.assertIn("RIV-094", prompt[start:end])
        self.assertNotIn("RIV-012", prompt[start:end])

        self.set_gh([target, others[0]])
        self.set_claude([claude_ok(valid_items())])
        proc_small = self.run_gate("review", "RIV-010", "--dry-run", "--json")
        self.assertEqual(proc_small.returncode, 0)
        self.assertNotIn("Showing ", self.claude_calls()[0]["stdin"])

    def test_comment_failure_rolls_back_newly_added_label_exits_2_no_state(self) -> None:
        self.set_gh([make_issue(66, "RIV-066")], fail_comments_post=["66"])
        proc = self.run_gate("review", "RIV-066")
        self.assertEqual(proc.returncode, 2)
        self.assertFalse((self.state_dir / "rivendell.jsonl").exists())
        deletes = self.gh_state().get("delete_attempts", [])
        self.assertEqual(deletes, ["repos/manibari/rivendell/issues/66/labels/gate%3Apassed"])

        gate_note = make_comment("OWNER", "2026-12-25T08:00:00Z", "門下省：退回（第 1 次）\n- asked（不通過）：缺理由")
        reply = make_comment("MEMBER", "2026-12-25T09:00:00Z", "補充")
        self.set_gh(
            [make_issue(67, "RIV-067", labels=["gate:returned"])],
            {"67": [gate_note, reply]},
            fail_comments_post=["67"],
            fail_delete=["67"],
        )
        self.set_claude([claude_ok(valid_items(fail_ids={"asked"}))])
        proc_ret = self.run_gate("review", "RIV-067")
        self.assertEqual(proc_ret.returncode, 2)
        self.assertFalse((self.state_dir / "rivendell.jsonl").exists())
        self.assertEqual(
            self.gh_state().get("delete_attempts", []),
            ["repos/manibari/rivendell/issues/67/labels/owner%3Adecide"],
        )

    def test_next_continues_on_errors_and_exits_highest_code(self) -> None:
        issues = [
            make_issue(10, "RIV-010"),
            make_issue(20, "RIV-020"),
            make_issue(30, "RIV-030"),
            make_issue(40, "RIV-040"),
        ]
        self.set_gh(issues, fail_comments_post=["30"])
        self.set_claude([
            claude_ok("not json"),
            claude_ok("still not json"),
            claude_ok(valid_items()),
            claude_ok(valid_items()),
            claude_ok(valid_items()),
        ])
        proc = self.run_gate("next", "--max", "5", "--json")
        self.assertEqual(proc.returncode, 3)
        results = json.loads(proc.stdout)["results"]
        self.assertEqual([item["ticket"] for item in results], ["RIV-010", "RIV-020", "RIV-030", "RIV-040"])
        self.assertEqual([item["verdict"] for item in results], ["error", "passed", "error", "passed"])
        self.assertTrue(results[0]["message"] and results[2]["message"])

        self.set_gh([make_issue(30, "RIV-030"), make_issue(40, "RIV-040")], fail_comments_post=["30"])
        self.set_claude([claude_ok(valid_items()), claude_ok(valid_items())])
        proc_text = self.run_gate("next", "--max", "5")
        self.assertEqual(proc_text.returncode, 2)
        self.assertIn("錯誤 / error RIV-030", proc_text.stdout)
        self.assertIn("RIV-040：放行 / passed", proc_text.stdout)

    def test_next_stops_after_two_consecutive_github_read_failures(self) -> None:
        issues = [
            make_issue(10, "RIV-010"),
            make_issue(20, "RIV-020"),
            make_issue(30, "RIV-030"),
            make_issue(40, "RIV-040"),
        ]
        self.set_gh(issues, fail_comments_get=["10", "20"])
        self.set_claude([claude_ok(valid_items())])
        proc = self.run_gate("next", "--max", "5", "--json")
        self.assertEqual(proc.returncode, 2)
        results = json.loads(proc.stdout)["results"]
        pairs = [(item["ticket"], item["verdict"]) for item in results]
        self.assertEqual(pairs, [("RIV-010", "error"), ("RIV-020", "error")])
        self.assertEqual(self.claude_calls(), [])
        all_args = [" ".join(call["args"]) for call in self.gh_calls()]
        self.assertFalse(any("/issues/30/" in item or "/issues/40/" in item for item in all_args))

        self.set_gh(issues, fail_comments_get=["10", "30"])
        self.set_claude([claude_ok(valid_items()), claude_ok(valid_items())])
        proc_nonconsec = self.run_gate("next", "--max", "5", "--json")
        self.assertEqual(proc_nonconsec.returncode, 2)
        nc_results = json.loads(proc_nonconsec.stdout)["results"]
        self.assertEqual([item["verdict"] for item in nc_results], ["error", "passed", "error", "passed"])


if __name__ == "__main__":
    unittest.main()
