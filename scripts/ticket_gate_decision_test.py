"""Tests for owner:decide decision-comment gate rules (RIV-066)."""

from __future__ import annotations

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

import ticket_gate_core  # noqa: E402
import ticket_gate_select  # noqa: E402
from ticket_gate_test import FAKE_CLAUDE  # noqa: E402
from ticket_gate_test import FAKE_GH  # noqa: E402
from ticket_gate_test import SCRIPT  # noqa: E402
from ticket_gate_test import claude_ok  # noqa: E402
from ticket_gate_test import make_comment  # noqa: E402
from ticket_gate_test import make_court  # noqa: E402
from ticket_gate_test import make_issue  # noqa: E402
from ticket_gate_test import valid_items  # noqa: E402

GATE_RETURN_1 = "門下省：退回（第 1 次）\n- asked（不通過）：缺理由"
GATE_RETURN_2 = "門下省：退回（第 2 次）\n- asked（不通過）：缺理由"


class OwnerDecisionHelperTests(unittest.TestCase):
    def test_is_owner_decision_comment_matches_both_languages_and_colons(self) -> None:
        accepted = [
            "老闆決定：照這個範圍做",
            "老闆決定：  照這個範圍做",
            "老闆決定:同意",
            "老闆決定: 同意",
            "Owner decision: proceed with scope",
            "Owner decision:proceed",
            "Owner decision：proceed with full-width colon",
            "\n老闆決定：保留第二行說明\n補充細節",
        ]
        for body in accepted:
            with self.subTest(body=body):
                self.assertTrue(ticket_gate_select.is_owner_decision_comment({"body": body}))

        rejected = [
            "",
            "同意照此實作",
            "老闆決定：",
            "老闆決定：   ",
            "老闆決定：\n第二行才有字",
            "老闆決定:",
            "Owner decision:",
            "Owner decision:   ",
            "Owner decision:\nText on second line",
            "說明背景\n老闆決定：寫在第二行不算",
            "Background\nOwner decision: not first line",
        ]
        for body in rejected:
            with self.subTest(body=body):
                self.assertFalse(ticket_gate_select.is_owner_decision_comment({"body": body}))

    def test_has_owner_decision_checks_position_trust_and_manual_label(self) -> None:
        gate = make_comment("OWNER", "2026-12-25T10:00:00Z", GATE_RETURN_2)
        earlier = make_comment("OWNER", "2026-12-25T09:00:00Z", "老闆決定：舊決定")
        untrusted = make_comment("NONE", "2026-12-25T10:30:00Z", "老闆決定：外部留言")
        valid = make_comment("OWNER", "2026-12-25T10:30:00Z", "Owner decision: ship it")

        check = lambda comments: ticket_gate_select.has_owner_decision(
            comments, ticket_gate_core.is_trusted, ticket_gate_core.is_gate_comment
        )
        self.assertFalse(check([earlier, gate]))
        self.assertFalse(check([gate, untrusted]))
        self.assertTrue(check([gate, valid]))
        self.assertTrue(check([earlier]))
        self.assertFalse(check([make_comment("OWNER", "2026-12-25T09:00:00Z", "一般留言")]))


class OwnerDecisionCliTests(unittest.TestCase):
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
        for path, text in ((self.fake_gh, FAKE_GH), (self.fake_claude, FAKE_CLAUDE)):
            path.write_text(text, encoding="utf-8")
            path.chmod(path.stat().st_mode | stat.S_IXUSR)
        self.set_gh([])
        self.set_claude([claude_ok(valid_items())])

    def set_gh(self, issues: list[dict], comments: dict[str, list[dict]] | None = None) -> None:
        payload = {"issues": issues, "comments": comments or {}, "labels": [], "fail": False}
        (self.root / "gh_state.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        (self.root / "gh_calls.json").write_text("[]", encoding="utf-8")

    def set_claude(self, responses: list) -> None:
        (self.root / "claude_responses.json").write_text(
            json.dumps(responses, ensure_ascii=False), encoding="utf-8"
        )
        (self.root / "claude_calls.json").write_text("[]", encoding="utf-8")

    def gh_state(self) -> dict:
        return json.loads((self.root / "gh_state.json").read_text(encoding="utf-8"))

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

    def assert_unchanged_needs_decision(self, proc: subprocess.CompletedProcess) -> None:
        self.assertEqual(proc.returncode, 0)
        data = json.loads(proc.stdout)
        self.assertEqual(data["verdict"], "unchanged")
        self.assertIn("老闆決定：", data["message"])
        self.assertIn("Owner decision:", data["message"])
        self.assertIn(" / ", data["message"])
        self.assertEqual(self.claude_calls(), [])
        self.assertEqual(self.gh_state().get("writes", []), [])

    def test_decision_comment_both_languages_reviews_and_removes_owner_decide(self) -> None:
        gate_note = make_comment("OWNER", "2026-12-25T10:00:00Z", GATE_RETURN_2)
        cases = ["老闆決定：照此設計執行", "Owner decision: approve scope"]
        for decision_body in cases:
            with self.subTest(decision_body=decision_body):
                self.set_gh(
                    [make_issue(66, "RIV-066", labels=["gate:returned", "owner:decide"])],
                    {"66": [gate_note, make_comment("OWNER", "2026-12-25T10:30:00Z", decision_body)]},
                )
                self.set_claude([claude_ok(valid_items())])
                proc = self.run_gate("review", "RIV-066", "--json")
                self.assertEqual((proc.returncode, json.loads(proc.stdout)["verdict"]), (0, "passed"))
                self.assertEqual(len(self.claude_calls()), 1)
                deleted = [
                    entry["endpoint"]
                    for entry in self.gh_state().get("writes", [])
                    if entry["method"] == "DELETE"
                ]
                self.assertTrue(any("owner%3Adecide" in ep for ep in deleted))
                self.assertTrue(any("gate%3Areturned" in ep for ep in deleted))

    def test_plain_owner_comment_and_changed_body_are_unchanged_without_model(self) -> None:
        gate_note = make_comment("OWNER", "2026-12-25T10:00:00Z", GATE_RETURN_2)
        self.set_gh(
            [make_issue(66, "RIV-066", labels=["gate:returned", "owner:decide"], updated_at="2026-12-25T10:30:00Z")],
            {"66": [gate_note, make_comment("OWNER", "2026-12-25T10:30:00Z", "AI 帳號留的一般回覆")]},
        )
        self.assert_unchanged_needs_decision(self.run_gate("review", "RIV-066", "--json"))

        self.set_gh(
            [make_issue(
                66, "RIV-066", body="zh: 改過的內文\nmodule: tickets\nversion: -",
                labels=["gate:returned", "owner:decide"], updated_at="2026-12-25T12:00:00Z",
            )],
            {"66": [gate_note]},
        )
        self.assert_unchanged_needs_decision(self.run_gate("review", "RIV-066", "--json"))

        self.set_gh(
            [
                make_issue(66, "RIV-066", labels=["gate:returned", "owner:decide"], updated_at="2026-12-25T10:30:00Z"),
                make_issue(
                    67, "RIV-067", body="zh: 改過的內文\nmodule: tickets\nversion: -",
                    labels=["gate:returned", "owner:decide"], updated_at="2026-12-25T12:00:00Z",
                ),
            ],
            {
                "66": [gate_note, make_comment("OWNER", "2026-12-25T10:30:00Z", "AI 帳號留的一般回覆")],
                "67": [gate_note],
            },
        )
        proc_next = self.run_gate("next", "--max", "5", "--json")
        self.assertEqual((proc_next.returncode, json.loads(proc_next.stdout)["results"]), (0, []))
        self.assertEqual(self.claude_calls(), [])

    def test_empty_decision_and_decision_before_last_gate_comment_are_unchanged(self) -> None:
        gate_1 = make_comment("OWNER", "2026-12-25T08:00:00Z", GATE_RETURN_1)
        gate_2 = make_comment("OWNER", "2026-12-25T10:00:00Z", GATE_RETURN_2)
        self.set_gh(
            [make_issue(66, "RIV-066", labels=["gate:returned", "owner:decide"])],
            {"66": [gate_2, make_comment("OWNER", "2026-12-25T10:30:00Z", "老闆決定：   ")]},
        )
        self.assert_unchanged_needs_decision(self.run_gate("review", "RIV-066", "--json"))

        old_decision = make_comment("OWNER", "2026-12-25T09:00:00Z", "老闆決定：先前的決定")
        self.set_gh(
            [make_issue(66, "RIV-066", labels=["gate:returned", "owner:decide"])],
            {"66": [gate_1, old_decision, gate_2]},
        )
        self.assert_unchanged_needs_decision(self.run_gate("review", "RIV-066", "--json"))
        self.set_gh(
            [
                make_issue(66, "RIV-066", labels=["gate:returned", "owner:decide"]),
                make_issue(67, "RIV-067", labels=["gate:returned", "owner:decide"]),
            ],
            {
                "66": [gate_2, make_comment("OWNER", "2026-12-25T10:30:00Z", "Owner decision:   ")],
                "67": [gate_1, old_decision, gate_2],
            },
        )
        proc_next = self.run_gate("next", "--max", "5", "--json")
        self.assertEqual((proc_next.returncode, json.loads(proc_next.stdout)["results"]), (0, []))
        self.assertEqual(self.claude_calls(), [])

    def test_manual_owner_decide_without_gate_comment_counts_any_trusted_decision(self) -> None:
        self.set_gh(
            [make_issue(66, "RIV-066", labels=["owner:decide"], body="edited manually")],
            {"66": [make_comment("OWNER", "2026-12-25T09:00:00Z", "普通補充")]},
        )
        self.assert_unchanged_needs_decision(self.run_gate("review", "RIV-066", "--json"))
        proc_next_skip = self.run_gate("next", "--max", "5", "--json")
        self.assertEqual((proc_next_skip.returncode, json.loads(proc_next_skip.stdout)["results"]), (0, []))

        self.set_gh(
            [make_issue(66, "RIV-066", labels=["owner:decide"])],
            {"66": [
                make_comment("OWNER", "2026-12-25T09:00:00Z", "Owner decision: keep this ticket"),
                make_comment("MEMBER", "2026-12-25T09:30:00Z", "收到"),
            ]},
        )
        self.set_claude([claude_ok(valid_items())])
        proc_next_run = self.run_gate("next", "--max", "5", "--json")
        results = json.loads(proc_next_run.stdout)["results"]
        self.assertEqual((proc_next_run.returncode, [item["ticket"] for item in results]), (0, ["RIV-066"]))
        self.assertEqual(results[0]["verdict"], "passed")
        deleted = [
            entry["endpoint"] for entry in self.gh_state().get("writes", []) if entry["method"] == "DELETE"
        ]
        self.assertTrue(any("owner%3Adecide" in ep for ep in deleted))

    def test_returned_only_keeps_present_behavior_and_gate_comment_explains_answer_line(self) -> None:
        gate_1 = make_comment("OWNER", "2026-12-25T08:00:00Z", GATE_RETURN_1)
        self.set_gh(
            [make_issue(66, "RIV-066", labels=["gate:returned"])],
            {"66": [gate_1, make_comment("OWNER", "2026-12-25T09:00:00Z", "一般補充就能重審")]},
        )
        self.set_claude([claude_ok(valid_items(fail_ids={"asked"}))])
        proc = self.run_gate("review", "RIV-066", "--json")
        result = json.loads(proc.stdout)
        self.assertEqual((proc.returncode, result["verdict"], result["owner_decide"]), (0, "returned", True))
        comment = result["comment"]
        hint_lines = [line for line in comment.splitlines() if "老闆決定：" in line and "Owner decision:" in line]
        self.assertEqual(len(hint_lines), 1)

        self.set_gh([make_issue(67, "RIV-067")])
        self.set_claude([claude_ok(valid_items(fail_ids={"asked"}))])
        proc_first = self.run_gate("review", "RIV-067", "--json")
        first_result = json.loads(proc_first.stdout)
        self.assertEqual((proc_first.returncode, first_result["owner_decide"]), (0, False))
        self.assertNotIn("老闆決定：", first_result["comment"])


if __name__ == "__main__":
    unittest.main()
