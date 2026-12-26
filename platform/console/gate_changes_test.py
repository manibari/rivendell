"""Examples for the second revision of the placement rules."""
from dataclasses import replace
import unittest
from unittest.mock import patch

from gates_test import T, record
from test_fixtures import OrgFixtureTestCase
from console.card_facts import activity, build_facts, move_time
from console.cards_source import pulls
from console.gates import Facts, describe, gate, state, timestamp, times
from console.git_facts import history, iso
from console.records import parse_comment, settings
from console.stations import DEFAULT_STATIONS


def parse(body, forms=()):
    return parse_comment(dict(body=body, createdAt=iso(T+180)), forms)


class RevisionTest(unittest.TestCase):
    def test_newest_and_rewrite(self):
        drawing = record(5, "sent")
        design = record(4, minutes=2, note="無畫面")
        self.assertEqual(gate(Facts(history=[design, drawing]))[0], 6)
        rewrite = parse("Rewrite: updated")
        for g in (3, 4):
            f = Facts(history=[drawing, record(g, "fail", 2), rewrite], label=2)
            self.assertEqual(gate(f)[0], 3)
        self.assertIsNone(parse("Details\nRewrite: updated"))

    def test_merge_pass_expires(self):
        f = Facts(pr=1, history=[record(9), record(10), record(12)])
        self.assertEqual(gate(f)[0], 13)
        for change in (dict(main=T+61), dict(branch=T+61), dict(stopped=(13,))):
            self.assertEqual(gate(replace(f, **change))[0], 12)
        self.assertEqual(gate(replace(f, waiting=True))[0], 11)

    def test_branch_failure(self):
        forms = [dict(head="Check:", gate=12, result="fail")]
        ready = Facts(pr=1, history=[record(9), record(10)], main=T+300, branch=T+300)
        for names, expected in (("", [6, 6, 6]), ("\nCards: RIV-1, RIV-2", [6, 6, 11])):
            cards = {i: replace(ready, ticket=f"RIV-{i}") for i in range(1, 4)}
            cards[3].history = ready.history + [parse("Check: failed"+names, forms)]
            result = describe(cards, T+360)
            self.assertEqual([c["gate"] for c in result.values()], expected)
            self.assertEqual(result[3]["round"], 1 if names else 2)
            cards[1].work = T+310
            after = describe(cards, T+360)
            self.assertEqual(after[1]["gate"], 9)
            self.assertEqual(after[2]["gate"], 6 if names else 11)
            self.assertEqual(after[3]["gate"], 11)

    def test_review_started(self):
        f = Facts(pr=1, history=[record(9), record(10)], reviews={"b": T+90})
        self.assertEqual(gate(f)[0], 9)
        f.history.append(record(9, minutes=2, model="b"))
        self.assertEqual(gate(f)[0], 12)
        f.history.append(record(9, "open", minutes=3, model="a"))
        self.assertEqual(gate(f)[0], 9)

    def test_branch_move_needs_proof(self):
        def pr(n):
            commit = dict(committedDate=iso(T), messageHeadline="Merge main", parents=dict(totalCount=2))
            return dict(number=n, title="RIV-1", headRefName=f"topic{n}", body="", isDraft=False,
                        createdAt=iso(T+n*120), updatedAt=iso(T+600),
                        commits=dict(nodes=[dict(commit=commit)]))

        court = dict(teams=[], records=[8], stations=DEFAULT_STATIONS, hold_label="")
        issues = [dict(number=1, id="RIV-1", labels=[])]
        for g in (8, 9, 10, 12):
            node = dict(history=[record(g, "fail", 3)])
            for items, expected in (([pr(2)], 6), ([pr(2), pr(1)], 8)):
                with patch("console.cards_source.pages", return_value=items):
                    snapshot = ({1: node}, pulls("local"))
                result = build_facts(issues, snapshot, ({}, {}, 0, {}), court,
                                     {}, None, None, set(), T+600)
                self.assertEqual(result[1]["gate"], expected)
                self.assertEqual(result[1]["history"], node["history"])

    def test_mention_is_not_a_move(self):
        current = dict(number=2, createdAt=iso(T+300), headRefName="new")
        old = dict(number=1, createdAt=iso(T), headRefName="old", title="RIV-10")
        node = dict(previous=[old])
        self.assertEqual(move_time(current, [], node, "RIV-1"), 0)
        old["title"] = "RIV-1"
        self.assertEqual(move_time(current, [], node, "RIV-1"), T+300)
        old["headRefName"] = "new"
        self.assertEqual(move_time(current, [], node, "RIV-1"), 0)

    def test_label_order(self):
        self.assertEqual(gate(Facts(label=2))[0], 2)
        self.assertEqual(gate(Facts(label=10, history=[record(3)]))[0], 10)
        self.assertEqual(gate(Facts(label=10, history=[record(10)]))[0], 10)
        self.assertEqual(gate(Facts(label=10, history=[record(5, "sent")]))[0], 5)
        self.assertEqual(gate(Facts(label=15, pr=1))[0], 9)

    def test_contains(self):
        forms = settings(dict(record_forms=[
            dict(contains=["草圖", "同意"], gate=5, result="pass"),
            dict(contains=["草圖"], gate=5, result="sent"),
            dict(head="草圖", gate=5, result="fail"),
            dict(head="草圖確認", gate=5, result="open"),
        ]))["record_forms"]
        for body, expected in (("已同意草圖", "pass"), ("看草圖\n同意", "sent"),
                               ("草圖同意", "fail"), ("草圖確認同意", "open")):
            self.assertEqual(parse(body, forms)["result"], expected)
        self.assertIsNone(parse("其他\n草圖", forms))
        for words in ("文字", [], [" "], [1], ["a"]*6, None):
            with self.assertRaises(ValueError):
                settings(dict(record_forms=[dict(contains=words, gate=5, result="pass")]))
        with self.assertRaises(ValueError):
            settings(dict(record_forms=[dict(head="x", contains=["x"], gate=5, result="pass")]))

    def test_first_release_on_main(self):
        log = "\n".join("\x1f".join(parts) for parts in (
            ("f", "e", "60", "release: v2.0.0"), ("e", "m", "50", "chore(release): v1.0.0"),
            ("m", "a b", "40", "Merge pull request #4"), ("b", "a", "30", "test: RIV-1"),
            ("a", "", "10", "initial")))
        rows, _, _ = history(log)
        self.assertEqual([(r["note"], timestamp(r)) for r in rows["RIV-1"] if r["gate"] == 15],
                         [("v1.0.0", 50)])

    def test_pull_request_title_names_the_tickets(self):
        commits = ["m\x1fa c\x1f40\x1fMerge pull request #4 from x/topic\n"
                   "fix: three gaps (RIV-1, RIV-2)\n\nfound with RIV-9\n",
                   "c\x1fb\x1f30\x1ffix: own work (RIV-3)\nrefs #8, RIV-8\nx\x1fy\x1fz\x1fw\n",
                   "b\x1fa\x1f20\x1ffix: work that names no ticket\n\n", "a\x1f\x1f10\x1finitial\n"]
        rows, merged, _ = history("".join("\0" + text for text in commits))
        self.assertEqual(merged, {"RIV-1": 40, "RIV-2": 40, "RIV-3": 40})
        self.assertEqual({r["pr"] for key in merged for r in rows[key] if r["gate"] == 13}, {4})
        self.assertEqual([timestamp(r) for r in rows["RIV-1"] if r["gate"] == 7], [20])
        # Each commit names its ticket: the title adds nothing.
        commits[1:3] = ["c\x1fa\x1f30\x1ffix: own work (RIV-3)\n"]
        _, merged, _ = history("".join("\0" + text for text in commits))
        self.assertEqual(merged, {"RIV-3": 40})

    def test_closed_time(self):
        f = Facts(created=T, closed=T+180, history=[record(3)])
        self.assertEqual(times(f, T+600)["open_minutes"], 3)


class RunTest(OrgFixtureTestCase):
    def test_stop_reset(self):
        def run(n, purpose, ok):
            data = dict(purpose=purpose, started_at=iso(T+n*60), ended_at=iso(T+n*60+30), exit=int(not ok))
            self.write_run(str(n), data, data)
            return dict(folder=str(n), executor="dev", live=False, finished=True, started_ts=T+n*60)

        stops = [run(1, "writer", False), run(2, "writer", False)]
        for extra, work, expected in (([], 0, "卡住"), ([run(3, "review", True)], 0, "卡住"),
                                      ([run(4, "writer", True)], 0, "排隊"), ([], T+160, "排隊")):
            f = Facts(pr=1, updated=T, work=work)
            activity(f, stops+extra, None, 0, self.home, dict(teams=[]), [])
            g = gate(f)[0]
            self.assertEqual(g, 6 if expected == "卡住" else 9)
            self.assertEqual(state(f, g, T+500), expected)
