"""Check acceptance records through the card summary."""
from dataclasses import replace
import unittest

from gates_test import record
from console.gates import Facts, describe, timestamp
from console.records import parse_comment


class OpenAcceptanceTest(unittest.TestCase):
    def form(self, *words):
        lines = [f"- [open: {word}] item {i} — test.py:4" for i, word in enumerate(words)]
        body = "\n".join(["Acceptor: codex (m)", *lines, "Acceptance: open"])
        return parse_comment(dict(createdAt="2026-12-23T20:00:00Z", body=body))

    def card(self, *rows, **fields):
        facts = replace(Facts(label=10, history=list(rows)), **fields)
        return describe({1: facts}, timestamp(self.form()) + 600)[1]

    def test_counts_and_actions(self):
        row = self.form("production", "test-env", "production")
        self.assertEqual(row["open"], [dict(reason="production", count=2),
                                       dict(reason="test-env", count=1)])
        card = self.card(row)
        self.assertEqual((card["gate"], card["state19"]), (10, "卡住"))
        self.assertEqual(card["why"], "12/24 驗過，3 條判不出來：要看正式站 2、測試站做不出來 1。"
                         "下一步：有正式站權限的人、準備測試資料的人")

    def test_priority(self):
        row = self.form("owner", "full-tests")
        card = self.card(row)
        self.assertEqual((card["gate"], card["state19"]), (10, "等你"))
        self.assertIn("下一步：你、跑測試的人", card["why"])
        self.assertEqual(self.card(row, hold=True)["state19"], "暫緩")
        row = self.form("owner", "not-built", "not-built")
        card = self.card(row)
        self.assertEqual((card["gate"], card["why"]), (6, "還有 2 條沒做，等待派工"))
        self.assertEqual(self.card(row, active=10)["state19"], "處理中")
        self.assertEqual(self.card(row, label=9)["gate"], 9)

    def test_current(self):
        row = self.form("production")
        self.assertEqual(self.card()["state19"], "排隊")
        for field in ("work", "moved"):
            card = self.card(row, **{field: timestamp(row) + 1})
            self.assertEqual((card["state19"], card["why"]), ("排隊", "等待逐條驗收"))
        passed = dict(record(10), at="2026-12-24T02:00:00Z")
        card = self.card(passed, row, merged=timestamp(row)-1)
        self.assertEqual((card["gate"], card["state19"]), (15, "排隊"))

    def test_table(self):
        body = """## 驗收紀錄
待看 3 退回 0
| 1 | a | 未判讀（要看正式站） | unknown |
| 2 | b | 未判讀 | 要你看過 |
| 3 | c | 未判讀（其他） | 還沒做 |
"""
        form = dict(head="## 驗收紀錄", gate=10, result="pass", pending="待看", failed="退回")
        row = parse_comment(dict(createdAt=self.form()["at"], body=body), [form])
        self.assertEqual(row["open"], [dict(reason="production", count=1),
                                       dict(reason="unknown", count=2)])
        card = self.card(row)
        self.assertEqual(card["state19"], "卡住")
        self.assertIn("沒有寫原因 2", card["why"])
        self.assertIn("重新驗收並寫原因", card["why"])

    def test_legacy(self):
        row = parse_comment(dict(createdAt=self.form()["at"],
                                 body="Acceptor: a\n- [open] old\nAcceptance: open"))
        self.assertEqual(row["note"], "old")
        self.assertIn("沒有寫原因 1。下一步：重新驗收並寫原因", self.card(row)["why"])
