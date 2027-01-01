"""Check each row of the three design tables."""
from dataclasses import replace
from datetime import datetime, timezone
import unittest

from test_fixtures import NOW
from console.gates import Facts, describe, gate, label_gate, state, times
from console.records import row, parse_comment, settings
from console.stations import DEFAULT_STATIONS

T = NOW.timestamp()


def record(g, result="pass", minutes=1, model="a", note=""):
    at = datetime.fromtimestamp(T + minutes * 60, timezone.utc).isoformat()
    return row(at, g, "QA", model, result, note)


class GateTest(unittest.TestCase):
    def test_order(self):
        review, accept = record(9), record(10)
        ready = [review, accept]
        for index, (f, expected) in enumerate([
            (Facts(active=7, stopped=(7,)), 7),
            (Facts(history=[record(9, "fail")], pr=1, draft=True), 6),
            (Facts(stopped=(7,), pr=1), 6),
            (Facts(pr=1, draft=True), 6),
            (Facts(pr=1, recorded=(8,)), 8),
            (Facts(pr=1, merged=T), 9),
            (Facts(pr=1, history=[review, record(10, "open")]), 10),
            (Facts(pr=1, history=ready, waiting=True), 11),
            (Facts(pr=1, history=ready+[record(12)]), 13),
            (Facts(pr=1, history=ready), 12),
            (Facts(work=T, merged=T-1), 6),
            (Facts(merged=T), 10),
            (Facts(merged=T, history=ready), 15),
            (Facts(history=[record(5), record(4, "fail")]), 2),
            (Facts(history=[record(3, "fail"), record(2, minutes=2)]), 3),
            (Facts(history=[record(5, "sent")]), 5),
            (Facts(history=[record(5, "fail")], label=6), 4),
            (Facts(history=[record(5)]), 6),
            (Facts(label=12), 12),
            (Facts(history=[record(3)], label=2), 4),
            (Facts(), 3),
        ], 1):
            with self.subTest(rule=index):
                self.assertEqual(gate(f)[0], expected)
                if index == 2:
                    self.assertIn("退回重做", gate(f)[1])
        self.assertEqual(gate(Facts(history=[record(4, note="無畫面")]))[0], 6)
        self.assertEqual(gate(Facts(history=[record(3, "fail")], label=4))[0], 2)

    def test_new_gate_review_after_design_return(self):
        history = [record(3), record(4, "fail", 2), record(3, minutes=3)]
        self.assertEqual(gate(Facts(history=history))[0], 4)

    def test_labels(self):
        for name, expected in zip(("gate:returned", "gate:waiting", "gate:passed",
                "status:queued", "status:returned", "status:in-progress", "status:qa",
                "status:passed", "status:merge", "status:review", "status:release"),
                (2, 3, 4, 6, 6, 3, 9, 11, 12, 10, 15)):
            with self.subTest(name=name):
                self.assertEqual(gate(Facts(label=label_gate([name], DEFAULT_STATIONS)))[0], expected)

    def test_states(self):
        for f, expected in [
            (Facts(hold=True, active=7), "暫緩"),
            (Facts(active=10, owner=True), "處理中"),
            (Facts(owner=True, pr=1), "等你"),
            (Facts(history=[record(5, "sent")]), "等你"),
            (Facts(stopped=(7, 7)), "卡住"),
            (Facts(pr=1, updated=T-86400), "卡住"),
            (Facts(pr=1, draft=True), "排隊"),
        ]:
            self.assertEqual(state(f, gate(f)[0], T), expected)
        for g in (7, 8, 9, 10, 12, 13, 14, 16, 17):
            self.assertEqual(gate(Facts(active=g))[0], g)
        for g, expected in ((8, 6), (9, 9), (10, 10), (13, 12)):
            self.assertEqual(gate(Facts(stopped=(g,)))[0], expected)

    def test_pause_precedes_owner_stops_and_inactivity(self):
        for facts in (Facts(owner=True), Facts(stopped=(7, 7)), Facts(pr=1, updated=T-86400)):
            paused = replace(facts, hold=True)
            self.assertEqual(gate(paused), gate(facts))
            self.assertEqual(state(paused, gate(paused)[0], T), "暫緩")
            self.assertNotEqual(state(replace(paused, closed=T), 19, T), "暫緩")

    def test_runner_hold_respects_active_and_closed(self):
        for facts in (Facts(active=7), Facts(closed=T)):
            self.assertEqual(describe({1: replace(facts, runner_hold=True)}, T),
                             describe({1: facts}, T))
        self.assertEqual(state(Facts(owner=True, runner_hold=True), 5, T), "卡住")

    def test_current(self):
        f = Facts(pr=1, history=[record(9, "fail"), record(9, model="b")])
        self.assertEqual(gate(f)[0], 6)
        self.assertEqual(gate(replace(f, work=T+61))[0], 9)
        self.assertEqual(gate(replace(f, branch=T+61))[0], 6)
        self.assertEqual(gate(replace(f, history=f.history+[record(9)]))[0], 10)
        f = Facts(pr=1, history=[record(9), record(10), record(12, "fail")])
        self.assertEqual(gate(f)[0], 6)
        self.assertEqual(gate(replace(f, main=T+61))[0], 6)
        self.assertEqual(gate(replace(f, branch=T+61))[0], 6)
        for g in (8, 9, 10, 12, 14, 17, 18):
            self.assertEqual(gate(Facts(history=[record(g, "fail")]))[0], 6)
        f = Facts(merged=T+61, history=[record(10), record(18, "fail")])
        for g in range(14, 19):
            self.assertEqual(gate(replace(f, recorded=(g,)))[0], g)
        self.assertEqual(gate(replace(f, recorded=()))[0], 19)

    def test_siblings_and_time(self):
        f = Facts(pr=2, history=[record(9), record(10)])
        cards = describe({1: f, 2: Facts(pr=2)}, T)
        self.assertEqual([c["gate"] for c in cards.values()], [11, 9])
        self.assertEqual(cards[2]["time"], dict(open_minutes=None, here_minutes=None, longest=None))
        self.assertIn("沒有紀錄", cards[2]["why"])
        f = Facts(created=T, history=[record(3, minutes=4), record(4, minutes=10),
                                      record(3, minutes=14), record(4, minutes=15)])
        self.assertEqual(times(f, T+1200), dict(open_minutes=20, here_minutes=6,
                                               longest=dict(gate=4, minutes=12)))

    def test_forms(self):
        def parse(body, forms=()):
            return parse_comment(dict(body=body, createdAt=NOW.isoformat()), forms)
        for body in ("> Gate: pass", "~~~\nGate: pass\n~~~", "    Gate: pass",
                     "Reviewer: x\n> Verdict: pass", "Reviewer: x\nAcceptance: pass",
                     "```md\nReviewer: a\nVerdict: pass\n```"):
            self.assertIsNone(parse(body))
        self.assertEqual(parse("門下省：退回（第 1 次）\nGate: x, 100 in")["result"], "fail")
        self.assertEqual(parse("Acceptor: x (b)\nAcceptance: open")["result"], "open")
        forms = [dict(head="驗收表", gate=10, failed="退回", pending="待看", result="pass")]
        self.assertEqual(parse("驗收表\n退回 0 待看 2", forms)["result"], "open")
        for bad in (dict(records=[1]), dict(records=[True]), dict(hold_label=" "),
                    dict(record_forms=[{}]), dict(record_forms="bad")):
            with self.assertRaises(ValueError):
                settings(bad)
