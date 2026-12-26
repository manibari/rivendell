import json
import unittest
from subprocess import CompletedProcess
from unittest.mock import patch

from test_fixtures import NOW
from console.weekly import weekly


class WeeklyTest(unittest.TestCase):
    def read(self, total):
        active = dict(state="ACTIVE", ref=dict(prefix="refs/tags/", name="v3"))
        data = dict(opened=dict(issueCount=total), done=dict(issueCount=1), closed=dict(issueCount=298),
                    repository=dict(deployments=dict(nodes=[active])))
        proc = CompletedProcess([], 0, json.dumps(dict(data=data)))
        with patch("console.github._run_gh", return_value=(proc, {"ok": True})) as run:
            result = weekly("example/project", NOW.timestamp())
            run.assert_called_once()
            args = run.call_args.args[0]
            query = next(arg for arg in args if arg.startswith("query="))
            self.assertEqual(query.count("type:ISSUE_ADVANCED"), 3)
            self.assertEqual(query.count("{ issueCount }"), 3)
            end = "2026-12-18T12:00:00Z -has:sub-issue"
            repo = "repo:example/project is:issue "
            self.assertIn("opened=" + repo + "created:>=" + end, args)
            self.assertIn("done=" + repo + "is:closed reason:completed closed:>=" + end, args)
            self.assertIn("closed=" + repo + "is:closed closed:>=" + end, args)
            return result

    def test_counts_without_ticket_pages(self):
        stats, sources = self.read(2)
        self.assertTrue(sources["weekly"]["ok"])
        self.assertEqual(stats, dict(opened_7d=2, done_7d=1, closed_7d=298, live_version="v3"))

    def test_large_project(self):
        stats, sources = self.read(1146)
        self.assertTrue(sources["weekly"]["ok"])
        self.assertEqual(stats["opened_7d"], 1146)

    def test_missing_count(self):
        stats, sources = self.read(None)
        self.assertIsNone(stats["opened_7d"])
        self.assertFalse(sources["weekly"]["ok"])
        self.assertEqual(stats["done_7d"], 1)
