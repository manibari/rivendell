import json
from pathlib import Path
import tempfile
import unittest

from test_fixtures import NOW
from console.usage import account_summary, accounts, projects, read_usage


class UsageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / ".local/state/sk/code-runs"

    def run_file(self, name, ticket, summary, at="2026-12-20T16:00:00Z"):
        folder = self.root / name
        folder.mkdir(parents=True)
        (folder / "run.json").write_text(json.dumps(dict(ticket=ticket, started_at=at)))
        (folder / "summary.json").write_text(json.dumps(dict(summary, repo="example/demo")))

    def read(self):
        card = dict(id="ABC-3", number=41, title="整理流程", gate=7)
        return read_usage(self.home, NOW, lambda: {"accounts": []}, lambda *_: ({}, 0),
                          lambda _: {"example/demo": ("demo", [card])})

    def test_week_and_runs(self):
        self.run_file("write", "ABC-3", dict(used_tokens=28, executor="codex",
                                           usage=dict(input_tokens=23, output_tokens=5)))
        self.run_file("review", "ABC-3", dict(usage=dict(input_tokens=12, output_tokens=5,
                                                        cached_input_tokens=9)))
        self.run_file("previous", "ABC-3", dict(used_tokens=1), "2026-12-20T15:59:59Z")
        self.run_file("future", "ABC-3", dict(used_tokens=1), "2026-12-26T15:59:59Z")
        self.run_file("ABC-3", "", dict(used_tokens=3))
        self.run_file("broken", "ABC-3", {})
        (self.root / "broken/summary.json").write_text("{")
        result = self.read()
        self.assertEqual(result["start"], "2026-12-21")
        self.assertEqual(result["tickets"], dict(missing=1, broken=1, rows=[
            dict(id="ABC-3", tokens=36, runs=2, title="整理流程", gate=7,
                 href="/dev/console/demo/card/41")]))

    def test_missing_count_and_external_link(self):
        self.run_file("accept", "#17", {})
        row = self.read()["tickets"]["rows"][0]
        self.assertIsNone(row["tokens"])
        self.assertEqual(row["href"], "/dev/console/demo/card/17")
        (self.root / "accept/summary.json").write_text('{"repo":"example/elsewhere"}')
        self.assertEqual(self.read()["tickets"]["rows"][0]["href"],
                         "https://github.com/example/elsewhere/issues/17")

    def test_ticket_links(self):
        self.run_file("write", "ABC-3", {})

        def link(catalog):
            result = read_usage(self.home, NOW, lambda: {"accounts": []}, lambda *_: ({}, 0),
                                lambda _: catalog)
            return result["tickets"]["rows"][0]["href"]

        cards = []
        catalog = {"example/demo": ("demo", cards)}
        self.assertEqual(link(catalog), "/dev/console/demo/card/ABC-3")
        cards.append(dict(id="ABC-3", number=41))
        self.assertEqual(link(catalog), "/dev/console/demo/card/41")
        cards.append(dict(id="ABC-3", number=42))
        self.assertEqual(link(catalog), "/dev/console/demo/card/ABC-3")
        self.assertEqual(link({}), "https://github.com/example/demo/issues?q=is%3Aissue+ABC-3")

    def test_stable_names_and_reset(self):
        a = dict(source="codex", account_id="test-a", first_seen=1,
                 quota={"10080": dict(remaining_percent=32, resets_at=60)},
                 advice=dict(exhaust_at=61, rank=1))
        b = dict(source="codex", account_id="test-b", first_seen=2, quota={})
        c = dict(source="claude", account_id="test-c", quota={})
        rows = accounts(dict(accounts=[b, c, a]), NOW.timestamp())
        self.assertEqual(rows[0]["name"], "Codex 帳號 A")
        self.assertIsNone(rows[0]["end"])
        self.assertEqual(rows[1]["name"], "Claude 帳號 1")
        self.assertIsNone(rows[2]["left"])
        b.update(quota={"10080": dict(remaining_percent=9, resets_at=60)},
                 advice=dict(exhaust_at=45))
        self.assertEqual(accounts(dict(accounts=[a, b, c]), NOW.timestamp())[0]["name"], "Codex 帳號 B")

    def test_small_projects_and_other_sources(self):
        data = {str(i): dict(claude=i, qwen=1) for i in range(8)}
        rows = projects((data, 0), str)["rows"]
        self.assertEqual(len(rows), 7)
        self.assertEqual(rows[-1]["name"], "其他專案")
        self.assertEqual(rows[-1]["other"], 2)
        self.assertEqual(sum(r["total"] for r in rows), 36)

    def test_split_tokens(self):
        self.run_file("write", "ABC-3", dict(used_tokens=105, usage=dict(
            input_tokens=100, cached_input_tokens=80, cache_write_input_tokens=10, output_tokens=5)))
        self.run_file("review", "ABC-3", dict(usage=dict(
            input_tokens=2, cached_input_tokens=4, output_tokens=3)))
        self.run_file("old", "ABC-3", dict(used_tokens=500))
        self.run_file("other", "ABC-4", dict(used_tokens=600))
        tickets = self.read()["tickets"]
        self.assertEqual(tickets["unsplit"], 2)
        self.assertEqual(len(tickets["rows"]), 1)
        self.assertEqual(tickets["rows"][0]["tokens"], 18)
        self.assertEqual(tickets["rows"][0]["runs"], 2)

    def quota_row(self, left, hours, reset=False, blocked=False):
        now = NOW.timestamp()
        window = dict(remaining_percent=left, resets_at=now + 7 * 86400, reset_since_read=reset)
        advice = dict(exhaust_at=now + hours * 3600, effective_reset=window["resets_at"],
                      status="blocked" if blocked else "ready")
        entry = dict(source="codex", quota={"10080": window}, advice=advice)
        return accounts(dict(accounts=[entry]), now)[0]

    def test_urgency(self):
        later = self.quota_row(87, 120)
        self.assertFalse(later["urgent"])
        self.assertEqual(later["end"], NOW.timestamp() + 5 * 86400)
        self.assertEqual(account_summary([later]), "目前沒有帳號快用完")
        for left, hours in [(4, 5), (9, 72), (10, 24), (87, 23)]:
            with self.subTest(left=left, hours=hours):
                row = self.quota_row(left, hours)
                self.assertTrue(row["urgent"])
                self.assertEqual(account_summary([later, row]), "1 個帳號快用完")
        self.assertFalse(self.quota_row(11, 24)["urgent"])
        self.assertTrue(self.quota_row(0, 200, blocked=True)["urgent"])

    def test_readable_accounts(self):
        rows = [self.quota_row(55, 168), self.quota_row(9, 200)]
        self.assertEqual(account_summary(rows), "額度都夠")
        self.assertEqual(account_summary(rows + [self.quota_row(None, 200)]), "部分帳號額度讀不到")

    def test_reset_since_read(self):
        row = self.quota_row(100, 5, reset=True)
        self.assertTrue(row["reset_since_read"])
        self.assertIsNone(row["reset"])
        self.assertIsNone(row["end"])
        self.assertFalse(row["urgent"])
