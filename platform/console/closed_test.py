"""Closed issue paging, date boundaries and records."""
from datetime import datetime
import json
from subprocess import CompletedProcess
import unittest
from unittest.mock import patch

import test_fixtures  # noqa: F401  # Set the console import path.
from console.closed import join_history, read_closed
from console.sources import OK

NOW = datetime.fromisoformat("2026-12-27T05:00:00+00:00").timestamp()


def issue(number, at="2026-12-26T16:00:00Z", **fields):
    return dict(dict(number=number, title=f"ABC-{number} TEST: Original", body="zh: 測試",
                     url=f"https://github.com/example/demo/issues/{number}",
                     closedAt=at, createdAt="2026-12-21T01:00:00Z", stateReason="COMPLETED",
                     subIssues={"totalCount": 0}, comments={"nodes": []}), **fields)


def page(nodes, total=None, cursor=None):
    data = dict(nodes=nodes, totalCount=len(nodes) if total is None else total,
                pageInfo=dict(hasNextPage=bool(cursor), endCursor=cursor))
    return CompletedProcess([], 0, json.dumps(dict(data=dict(repository=dict(issues=data))))), OK


class ClosedTest(unittest.TestCase):
    def read(self, *pages):
        with patch("console.github._run_gh", side_effect=pages) as run:
            result = read_closed("example/demo", NOW, [])
            self.assertIn("since=2026-12-20T16:00:00Z", run.call_args_list[0].args[0])
            return result

    def test_midnight_and_exclusions(self):
        cards, source = self.read(page([
            issue(1, "2026-12-20T15:59:00Z"), issue(2, "2026-12-20T16:00:00Z"),
            issue(3, "2026-12-26T15:59:00Z"), issue(4, body=""),
            issue(5, stateReason="NOT_PLANNED"), issue(6, stateReason="DUPLICATE"),
            issue(7, title="每日重點"), issue(8, subIssues={"totalCount": 1}),
        ]))
        self.assertTrue(source["ok"])
        self.assertEqual([c["number"] for c in cards], [4, 3, 2])
        self.assertEqual([c["title"] for c in cards], ["Original", "測試", "測試"])

    def test_all_pages(self):
        nodes = [issue(n) for n in range(1, 121)]
        nodes[-1]["closedAt"] = "2026-12-27T01:00:00Z"
        cards, source = self.read(page(nodes[:100], 120, "next"), page(nodes[100:], 120))
        self.assertTrue(source["ok"])
        self.assertEqual(cards[0]["number"], 120)
        self.assertEqual({c["number"] for c in cards}, set(range(1, 121)))

    def test_failed_pages_discard_everything(self):
        failure = CompletedProcess([], 1, ""), OK
        partial = CompletedProcess([], 0, '{"errors":[{}]}'), OK
        for pages in [(failure,), (page([issue(1)], 2, "next"), partial), (page([], 1),)]:
            with self.subTest(pages=len(pages)):
                cards, source = self.read(*pages)
                self.assertIsNone(cards)
                self.assertFalse(source["ok"])
        self.assertEqual(self.read(page([])), ([], OK))

    def test_history(self):
        comment = dict(createdAt="2026-12-21T02:00:00Z", body="Rewrite: done")
        cards, _ = self.read(page([issue(1, comments=dict(nodes=[comment]))]))
        join_history(cards, {"ABC-1": [dict(at="2026-12-21T03:00:00Z", gate=7)]}, {})
        self.assertEqual([(r["gate"], r["elapsed_minutes"]) for r in cards[0]["history"]],
                         [(2, 60), (7, 60)])
