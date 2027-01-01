"""Check source failures and the full card view."""
import json
from time import monotonic
from unittest.mock import patch

from test_fixtures import DEFAULT_COURT, NOW, OrgFixtureTestCase, make_issue
from console.git_facts import history
from console.sources import OK
from console.closed import read_closed
from scripts.ticket_runner_io import HOLD_LABEL

GRAPH = """
if sys.argv[1:3] == ["api", "graphql"]:
    kind = "pullRequests" if "pullRequests(" in sys.argv[4] else "issues"
    pages = json.loads(Path(os.environ["GRAPH"]).read_text())[kind]
    index = int(sys.argv[-1][6:]) if sys.argv[-1].startswith("after=") else 0
    if pages[index] is None:
        print(json.dumps({"errors": [{"message": "failed"}]}))
        sys.exit(0)
    page = dict(nodes=pages[index], totalCount=sum(len(p or []) for p in pages),
                pageInfo=dict(hasNextPage=index+1<len(pages), endCursor=str(index+1)))
    print(json.dumps(dict(data=dict(repository={kind:page}))))
    sys.exit(0)
"""


class CardFactsTest(OrgFixtureTestCase):
    def setUp(self):
        super().setUp()
        self.write_court(dict(DEFAULT_COURT, hold_label="先等"))
        self.gh_bin.write_text(self.gh_bin.read_text().replace("if ISSUES:", GRAPH + "\nif ISSUES:"))
        self.graph = self.home / "graph.json"
        self.write_issues([make_issue(1, "RIV-101", "A", "One", labels=["status:qa"]),
                           make_issue(2, "RIV-102", "B", "Two")])
        self.local = ({}, {}, 0, {})

    def node(self, number, body=""):
        at = NOW.isoformat()
        return dict(number=number, createdAt=at, updatedAt=at,
                    labels=dict(nodes=[], pageInfo=dict(hasNextPage=False)),
                    comments=dict(nodes=[dict(createdAt=at, body=body)]))

    def build(self, pages, title="Merge main", sync=False):
        commit = dict(committedDate=NOW.isoformat(), messageHeadline=title, parents=dict(totalCount=1))
        pr = dict(number=12, title="RIV-101", headRefName="team-1/topic", body="", isDraft=False,
                  updatedAt=NOW.isoformat(), commits=dict(nodes=[dict(commit=commit)]))
        if sync:
            pr["commits"]["nodes"].append(dict(commit=dict(commit, messageHeadline="Merge main",
                                                         parents=dict(totalCount=2))))
        self.graph.write_text(json.dumps(dict(issues=pages, pullRequests=[[pr]])))
        with patch("console.org.read_git", return_value=(self.local, {"git": OK, "worktrees": OK})):
            return self.run_build({"GRAPH": str(self.graph)})

    def test_merged_link_does_not_need_an_open_request(self):
        merged = dict(at=NOW.isoformat(), gate=13, result="pass", pr=15, note="", model="", who="")
        self.local = ({"RIV-102": [merged]}, {}, 0, {})
        org = self.build([[self.node(1), self.node(2)]])
        card = next(c for c in org["cards"] + org["stock"]["items"] if c["number"] == 2)
        self.assertEqual(card["pr"]["number"], 15)
        self.assertEqual(card["history"][0]["elapsed_minutes"], 0)

    def test_branch_and_pull_request(self):
        org = self.build([[self.node(1), self.node(2)]])
        card = org["cards"][0]
        self.assertEqual(card["branch"], "team-1/topic")
        self.assertEqual(card["pr"], dict(number=12, branch=card["branch"],
                                          url=f"https://github.com/{org['repo']}/pull/12"))

    def test_paging_and_mask(self):
        secret = "secretExample123456"
        body = f"Reviewer: x (m)\n- [fail] token={secret}\nVerdict: changes needed"
        first = self.node(1, body)
        first["comments"]["nodes"][0]["createdAt"] = "2026-12-24T00:00:00Z"
        pages = [[first], [self.node(2)]]
        org = self.build(pages)
        self.assertTrue(org["sources"]["cards"]["ok"])
        self.assertNotIn(secret, json.dumps(org))
        cards = org["cards"] + org["stock"]["items"]
        self.assertEqual([card["gate"] for card in cards], [6, 3])
        self.assertEqual(sum(sum(c["gate"] == g for c in cards) for g in range(1, 20)), 2)
        self.assertEqual(cards[0]["round19"], 2)
        self.assertEqual(self.build(pages, "fix: RIV-101")["cards"][0]["gate"], 9)

        self.assertEqual(self.build(pages, "fix: RIV-101", sync=True)["cards"][0]["gate"], 9)

    def test_large_project(self):
        self.write_issues([make_issue(i, f"RIV-{i}", "A", "Task", labels=["status:queued"])
                           for i in range(1, 851)])
        nodes = [self.node(i, "Gate: model") for i in range(1, 851)]
        start = monotonic()
        org = self.build([nodes[i:i+100] for i in range(0, 850, 100)])
        self.assertLess(monotonic() - start, 45)
        self.assertTrue(org["sources"]["cards"]["ok"])
        self.assertEqual(len(org["cards"]), 850)
        self.assertEqual(sum(c["gate"] == 4 for c in org["cards"]), 849)
        self.assertEqual(sum(c["gate"] == 9 for c in org["cards"]), 1)

    def test_unreadable_acceptance(self):
        self.write_issues([make_issue(1, "RIV-101", "A", "One", labels=["status:review"])])
        org = self.build([[self.node(1, None)]])
        self.assertFalse(org["sources"]["cards"]["ok"])
        card = (org["cards"] + org["stock"]["items"])[0]
        self.assertEqual((card["gate"], card["state19"]), (10, "卡住"))
        self.assertIn("讀不到 GitHub 留言", card["why"])
        self.assertNotIn("沒有紀錄", card["why"])

    def test_hold_and_resume_in_same_gate(self):
        node = self.node(2)

        def card(labels):
            node["labels"]["nodes"] = [dict(name=name) for name in labels]
            return self.build([[self.node(1), node]])["stock"]["items"][0]

        before = card(["status:queued"])
        self.assertEqual(before["state19"], "排隊")
        stuck = card(["status:queued", HOLD_LABEL])
        self.assertEqual((stuck["gate"], stuck["state19"]), (before["gate"], "卡住"))
        self.assertEqual(stuck["why"], "自動派工中止，原因在票的留言")
        for labels in (["先等"], ["先等", HOLD_LABEL]):
            paused = card(["status:queued", *labels])
            self.assertEqual((paused["gate"], paused["state19"]), (before["gate"], "暫緩"))
            self.assertNotIn("等派工", paused["why"])
        self.assertEqual(card(["status:queued"]), before)

    def test_closed_with_hold_label(self):
        node = make_issue(2, "RIV-102", "B", "Two", labels=["先等", HOLD_LABEL])
        node.update(closedAt=NOW.isoformat(), createdAt=NOW.isoformat(), stateReason="COMPLETED",
                    subIssues=dict(totalCount=0), comments=dict(nodes=[]))
        with patch("console.closed.pages", return_value=[node]):
            cards, status = read_closed("example/project", NOW.timestamp(), {})
        self.assertTrue(status["ok"])
        self.assertEqual((cards[0]["gate"], cards[0]["closed_at"]), (19, NOW.isoformat()))
        self.assertNotIn("state19", cards[0])

    def test_failed_page(self):
        org = self.build([[self.node(1, "Gate: pass")], None])
        self.assertFalse(org["sources"]["cards"]["ok"])
        self.assertTrue(org["sources"]["cards"]["reason"])
        self.assertEqual(len(org["cards"]), 1)
        self.assertEqual(org["cards"][0]["history"], [])

    def test_stopped_and_read_only(self):
        self.add_dead_run("writer", "RIV-101", "codex", 10,
                          ended_at=NOW.isoformat(), purpose="writer")
        self.add_live_run("reader", "RIV-102", "codex", 10, purpose="scout")
        self.local[3]["RIV-101"] = NOW.timestamp()-60
        org = self.build([[self.node(1), self.node(2)]])
        self.assertEqual(org["cards"][0]["gate"], 6)
        self.assertEqual(org["stock"]["items"][0]["gate"], 3)

    def test_history(self):
        log = "\n".join("\x1f".join(parts) for parts in (
            ("m", "a c", "40", "Merge branch"), ("c", "b", "30", "release: v1.2.3"),
            ("b", "a", "20", "feat: RIV-101"), ("a", "", "10", "initial")))
        rows, merged, main = history(log)
        self.assertEqual(main, 40)
        self.assertEqual(merged["RIV-101"], 40)
        self.assertEqual(sorted(r["gate"] for r in rows["RIV-101"]), [7, 13, 15])
