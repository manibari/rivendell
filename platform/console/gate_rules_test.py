"""Check the numbered rules and the facts that feed them."""
from dataclasses import replace
import unittest
from unittest.mock import patch

from gates_test import T, record
from test_fixtures import OrgFixtureTestCase
from console.card_facts import activity, build_facts
from console.gates import Facts, describe, gate, state, times
from console.git_facts import iso, read_git, writers
from console.records import parse_comment
from console.stations import DEFAULT_STATIONS


class RulesTest(unittest.TestCase):
    def setUp(self):
        self.ready = Facts(pr=1, history=[record(9), record(10)])
        self.checked = replace(self.ready, history=self.ready.history + [record(12)])

    def test_01_active(self):
        for g in range(1, 20):
            f = Facts(active=g, stopped=(7,), history=[record(8, "fail")])
            self.assertEqual(gate(f)[0], g)
            self.assertEqual(state(f, g, T), "處理中")

    def test_03_writer_stopped(self):
        f = Facts(stopped=(7, 8), pr=1)
        card = describe({1: f}, T)[1]
        self.assertEqual((card["gate"], card["state19"]), (6, "卡住"))
        self.assertIn("寫到一半", card["why"])

    def test_02_current_failure(self):
        for g in (8, 9, 10, 12, 14, 17, 18):
            f = Facts(history=[record(g, "fail")], pr=1, draft=True)
            self.assertEqual(gate(f)[0], 6)
            self.assertIn("退回重做", gate(f)[1])
            self.assertIn("退回重做", gate(replace(f, stopped=(7,)))[1])
            self.assertIn("寫到一半", gate(replace(f, work=T+61))[1])

    def test_04_incomplete_draft(self):
        for records in ([record(9)], [record(10)], [record(9), record(10, "open")]):
            f = Facts(pr=1, draft=True, history=records)
            self.assertEqual(gate(f)[0], 6)
            self.assertIn("寫到一半", gate(f)[1])
        self.assertEqual(gate(replace(self.ready, draft=True, reviews={"b": T+61}))[0], 6)

    def test_05_tests_missing(self):
        self.assertEqual(gate(replace(self.ready, recorded=(8,)))[0], 8)

    def test_06_review_missing(self):
        self.assertEqual(gate(Facts(pr=1, merged=T, work=T+1))[0], 9)

    def test_07_open_acceptance(self):
        f = replace(self.ready, history=self.ready.history + [record(10, "open", 2)])
        self.assertEqual(gate(f)[0], 10)

    def test_08_draft_or_sibling(self):
        draft = replace(self.checked, draft=True)
        self.assertEqual(gate(draft)[0], 11)
        draft.recorded = (8,)
        self.assertEqual(gate(draft)[0], 6)
        draft.history.append(record(8))
        self.assertEqual(gate(draft)[0], 11)
        self.assertEqual(describe({1: self.checked, 2: Facts(pr=1)}, T)[1]["gate"], 11)

    def test_09_checked(self):
        self.assertEqual(gate(self.checked)[0], 13)

    def test_10_needs_merge_test(self):
        self.assertEqual(gate(self.ready)[0], 12)

    def test_11_unmerged_work(self):
        f = Facts(work=T, merged=T-1, recorded=(8,), label=11)
        self.assertEqual(gate(f)[0], 6)
        self.assertIn("寫到一半", gate(f)[1])
        self.assertEqual(gate(replace(f, merged=0))[0], 8)
        self.assertEqual(gate(Facts(work=T))[0], 3)
        for work in (T, T-1):
            self.assertEqual(gate(Facts(work=work, merged=T))[0], 10)

    def test_12_main_without_acceptance(self):
        self.assertEqual(gate(Facts(merged=T, history=[record(10, "open")]))[0], 10)

    def test_13_after_merge(self):
        f = Facts(merged=T+120, history=[record(10), record(15)])
        self.assertEqual(gate(f)[0], 15)
        f.history.append(record(15, minutes=3))
        self.assertEqual(gate(f)[0], 18)

    def test_14_return(self):
        for g in (3, 4):
            self.assertEqual(gate(Facts(history=[record(g, "fail")], label=11))[0], 2)

    def test_15_rewrite(self):
        self.assertEqual(gate(Facts(history=[record(3, "fail"), record(2, minutes=2)], label=2))[0], 3)

    def test_16_drawing(self):
        self.assertEqual(gate(Facts(history=[record(5, "sent")], label=12))[0], 5)

    def test_16_screen_form(self):
        form = dict(head="Design:", gate=4, result="pass", screen=True)
        r = parse_comment(dict(createdAt=iso(T), body="Design: ready"), [form])
        card = describe({1: Facts(history=[r], label=12)}, T)[1]
        self.assertEqual((card["gate"], card["state19"]), (5, "等你"))

    def test_17_rejected_drawing(self):
        self.assertEqual(gate(Facts(history=[record(5, "fail")], label=11))[0], 4)

    def test_18_ready_for_assignment(self):
        for r in (record(5), record(4, note="無畫面")):
            self.assertEqual(gate(Facts(history=[r], label=12)), (6, "等派工"))

    def test_19_labels(self):
        for label in range(9, 13):
            f = Facts(label=label, recorded=(8,), history=[record(8)])
            self.assertEqual(gate(replace(f, moved=T+61))[0], 10 if label == 10 else 8)
            self.assertEqual(gate(f)[0], label)
        f = Facts(label=15, recorded=(8, 18, 14, 16), history=[record(14)])
        self.assertEqual(gate(f)[0], 16)
        f.history.extend([record(16), record(18)])
        self.assertEqual(gate(f)[0], 19)
        self.assertEqual(gate(Facts(label=15, history=[record(15)]))[0], 18)

    def test_20_gate_pass(self):
        self.assertEqual(gate(Facts(history=[record(3)]))[0], 4)
        self.assertEqual(gate(Facts(label=4))[0], 4)

    def test_21_default(self):
        for label in (None, 3):
            self.assertEqual(gate(Facts(label=label))[0], 3)

    def test_refusal_invalidates_branch_pass_until_retest(self):
        refused = self.checked.history + [record(13, "fail", 2)]
        cards = {1: replace(self.checked, history=refused), 2: self.ready}
        self.assertEqual([c["gate"] for c in describe(cards, T).values()], [12, 12])
        refused.append(record(12, minutes=3))
        self.assertEqual([c["gate"] for c in describe(cards, T).values()], [13, 13])

    def test_closed_and_unfinished_steps(self):
        f = Facts(created=T, closed=T+600, history=[record(3, minutes=2), record(5, minutes=12)])
        self.assertEqual(times(f, T+3600), dict(open_minutes=10, here_minutes=8,
                                               longest=dict(gate=4, minutes=8)))
        f.history = [record(3, "open", 3)]
        self.assertEqual(times(f, T+3600), dict(open_minutes=10, here_minutes=10,
                                               longest=dict(gate=3, minutes=10)))
        f.history = []
        self.assertEqual(times(f, T+3600), dict(open_minutes=10, here_minutes=None, longest=None))

    def test_merge_stops_share_count(self):
        self.assertEqual(state(Facts(stopped=(12, 13)), 12, T), "卡住")
        self.assertEqual(state(Facts(stopped=(10, 13)), 12, T), "排隊")


class InputTest(OrgFixtureTestCase):
    def test_git_work_paths_and_branches(self):
        main = "\n".join("\x1f".join(parts) for parts in (
            ("m", "a c", "50", "Merge branch RIV-2"),
            ("c", "b", "40", "docs: RIV-3"),
            ("b", "a", "30", "feat: RIV-1"),
            ("a", "", "10", "docs: RIV-2")))
        branch = "".join(f"\0{sha}\x1f60\x1ffix: RIV-{n}\n\n{path}\n" for sha, n, path in (
            ("d", 4, "TODOS.md"), ("e", 5, "docs/development/log.md"),
            ("f", 6, "TODOS.md\nsrc/file.py"), ("g", 7, "src/test.py")))
        with patch("console.git_facts.git", side_effect=[main, "b\n", branch, ""]) as git:
            local, status = read_git(self.project, T)
        self.assertTrue(status["git"]["ok"])
        self.assertEqual(local[1], {"RIV-1": 50})
        self.assertEqual(set(local[0]), {"RIV-1"})
        self.assertIn(":(exclude)TODOS.md", git.call_args_list[1].args)
        self.assertIn(":(exclude)docs/development", git.call_args_list[1].args)
        self.assertEqual(git.call_args_list[2].args[1:6],
                         ("log", "--branches", "--remotes", "--not", "origin/main"))
        commit = dict(oid="d", committedDate=iso(T+120), messageHeadline="fix: RIV-4",
                      parents=dict(totalCount=1))
        pr = dict(number=1, isDraft=False, updatedAt=iso(T), commits=[commit])
        issues = [dict(number=i, id=f"RIV-{i}", labels=[]) for i in range(1, 8)]
        snapshot = ({4: dict(history=[record(9, "fail")])}, {"RIV-4": pr})
        court = dict(teams=[], stations=DEFAULT_STATIONS, records=[], hold_label="")
        cards = build_facts(issues, snapshot, local, court, {}, None, self.home, set(), T)
        self.assertEqual([c["gate"] for c in cards.values()], [10, 3, 3, 6, 3, 3, 3])

    def test_branch_work_after_merge(self):
        main = f"m\x1f\x1f{int(T)}\x1ffeat: RIV-1"
        for title, offset, counts in (
            ("docs(qa): evidence for RIV-1", 120, True),
            ("docs: RIV-1", 120, True),
            ("fix: RIV-1", -1, False),
            ("fix: RIV-1", 0, False),
            ("fix: RIV-1", 120, True),
        ):
            with self.subTest(title=title, offset=offset):
                branch = f"\0b\x1f{int(T)+offset}\x1f{title}\n\nsrc/file.py\n"
                with patch("console.git_facts.git", side_effect=[main, "m", branch, ""]):
                    local, _ = read_git(self.project, T)
                issues = [dict(number=1, id="RIV-1", labels=[])]
                snapshot = ({1: dict(history=[record(10)])}, {})
                court = dict(teams=[], stations=DEFAULT_STATIONS, records=[15], hold_label="")
                cards = build_facts(issues, snapshot, local, court, {}, None, self.home, set(), T+180)
                rows = cards[1]["history"]
                self.assertEqual(sum(r["gate"] == 7 for r in rows), 1 + counts)
                self.assertEqual(cards[1]["gate"], 6 if counts else 15)

    def test_docs_in_open_pr_still_count(self):
        title = "docs: RIV-1"
        branch = f"\0b\x1f{int(T)+120}\x1f{title}\n\nREADME.md\n"
        with patch("console.git_facts.git", side_effect=["a\x1f\x1f10\x1finit", "a", branch, ""]):
            local, _ = read_git(self.project, T)
        commit = dict(oid="b", committedDate=iso(T+120), messageHeadline=title,
                      parents=dict(totalCount=1))
        pr = dict(number=1, isDraft=False, updatedAt=iso(T+120), commits=[commit])
        issues = [dict(number=1, id="RIV-1", labels=[])]
        snapshot = ({1: dict(history=[record(9, "fail")])}, {"RIV-1": pr})
        court = dict(teams=[], stations=DEFAULT_STATIONS, records=[], hold_label="")
        cards = build_facts(issues, snapshot, local, court, {}, None, self.home, set(), T+180)
        self.assertEqual(cards[1]["gate"], 9)

    def test_refused_run(self):
        data = dict(purpose="merge", result="refused", exit=0, ended_at=iso(T+180))
        self.write_run("merge", data, data)
        run = dict(folder="merge", executor="dev", live=False, finished=True, started_ts=T+120)
        f = Facts(pr=1, history=[record(9), record(10), record(12)])
        activity(f, [run], None, 0, self.home, dict(teams=[]), [])
        self.assertEqual(gate(f)[0], 12)
        self.assertEqual(f.stopped, ())

    def test_branch_needs_gate_three(self):
        branch = f"\0b\x1f{int(T)+120}\x1ffix: RIV-1\n\nsrc/file.py\n"
        with patch("console.git_facts.git", side_effect=["a\x1f\x1f10\x1finit", "a", branch, ""]):
            local, _ = read_git(self.project, T)
        court = dict(teams=[], stations=DEFAULT_STATIONS, records=[], hold_label="")
        for history, labels, expected in (([], [], 3), ([record(3)], [], 6), ([], ["gate:passed"], 6)):
            issues = [dict(number=1, id="RIV-1", labels=labels)]
            snapshot = ({1: dict(history=history, createdAt=iso(T))}, {})
            card = build_facts(issues, snapshot, local, court, {}, None, self.home, set(), T+180)[1]
            self.assertEqual(card["gate"], expected)
            if expected == 3:
                self.assertEqual(card["history"], [])
                self.assertIsNone(card["time"]["here_minutes"])
            else:
                self.assertIn("寫到一半", card["why"])
                self.assertEqual(card["history"][-1]["gate"], 7)

    def test_qa_paths_on_main_branch_and_pr(self):
        files = "docs/report.md\na.png\nb.jpg\nc.jpeg\nd.webp\ne.gif"
        court = dict(teams=[], stations=DEFAULT_STATIONS, records=[], hold_label="")
        issues = [dict(number=1, id="RIV-1", labels=["gate:passed"])]
        for prefix, paths, work in (("docs(qa)", files, False), ("docs(qa)", files+"\nsrc/x.py", True),
                                    ("docs", files, True)):
            title = prefix + ": RIV-1"
            stamp = int(T)+120
            log = f"\0b\x1f{stamp}\x1f{title}\n\n{paths}\n"
            main = f"b\x1f\x1f{stamp}\x1f{title}"
            calls = [main, "b"] + ([log] if prefix == "docs(qa)" else []) + ["", ""]
            with patch("console.git_facts.git", side_effect=calls):
                local, status = read_git(self.project, T)
            self.assertTrue(status["git"]["ok"])
            self.assertEqual("RIV-1" in local[1], work)
            with patch("console.git_facts.git", side_effect=["a\x1f\x1f10\x1finit", "a", log, ""]):
                local, _ = read_git(self.project, T)
            commit = dict(oid="b", committedDate=iso(stamp), messageHeadline=title, parents=dict(totalCount=1))
            pr = dict(number=1, isDraft=False, updatedAt=iso(stamp), commits=[commit])
            for pulls, expected in (({}, 6 if work else 4), ({"RIV-1": pr}, 9 if work else 10)):
                snapshot = ({1: dict(history=[record(9)])}, pulls)
                card = build_facts(issues, snapshot, local, court, {}, None, self.home, set(), T+180)[1]
                self.assertEqual(card["gate"], expected)

    def test_version_is_not_a_step(self):
        history = [record(10), record(13, minutes=2), record(15, minutes=9)]
        f = Facts(created=T, merged=T+120, history=history)
        card = describe({1: f}, T+600)[1]
        self.assertEqual(card["history"][-1]["gate"], 15)
        self.assertEqual(card["time"], dict(open_minutes=10, here_minutes=8, longest=dict(gate=18, minutes=8)))
        self.assertIsNone(times(Facts(created=T, history=[record(15)]), T+600)["longest"])

    def test_worktree_names_one_ticket(self):
        for name, expected in (("RIV-1-RIV-2", {}), ("RIV-1", {"RIV-1": T})):
            log = f"worktree {self.project}\nbranch refs/heads/{name}\n"
            with patch("console.git_facts.git", return_value=log), patch("console.git_facts.tree_change", return_value=T):
                self.assertEqual(writers(self.project, T), expected)

    def test_latest_live_run_before_worktree(self):
        def run(g, start):
            self.write_run(str(g), dict(gate=g))
            return dict(folder=str(g), executor="dev", live=True, finished=False, started_ts=start)

        for runs, expected in (([run(8, T+1), run(7, T)], 8), ([run(8, T), run(7, T+1)], 7),
                               ([run(9, T+1), run(7, T)], 9), ([run(16, T)], 16)):
            f = Facts()
            activity(f, runs, None, T+2, self.home, dict(teams=[]), [])
            self.assertEqual(f.active, expected)
        self.write_runner(dict(current=dict(gate=7, started_at=iso(T))))
        f = Facts()
        activity(f, [run(10, T+1)], dict(live=True), T+2, self.home, dict(teams=[]), [])
        self.assertEqual(f.active, 10)
