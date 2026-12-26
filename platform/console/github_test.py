"""Tests for reading issues: titles of other projects, pages, masking, and lost-issue retry."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from console import github  # noqa: E402


def issue(
    number: int,
    title: str,
    labels: list[str] | None = None,
    *,
    body: str = "",
    html_url: str = "",
) -> dict:
    return {
        "number": number,
        "title": title,
        "state": "open",
        "body": body,
        "html_url": html_url,
        "labels": [{"name": name} for name in (labels or [])],
    }


class LoadIssuesTest(unittest.TestCase):
    def read(
        self,
        issues: list[dict],
        *,
        fail_page: int = 0,
        open_count: int | None = None,
    ) -> tuple[list[dict], dict, list[int]]:
        pages: list[int] = []
        expected_open = len(issues) if open_count is None else open_count

        def run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            endpoint = cmd[2]
            if endpoint == "repos/owner/repo":
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"open_issues_count": expected_open}), "")
            page = int(endpoint.rsplit("page=", 1)[1])
            pages.append(page)
            if page == fail_page:
                return subprocess.CompletedProcess(cmd, 1, "", "boom")
            part = issues[(page - 1) * 100:page * 100]
            return subprocess.CompletedProcess(cmd, 0, json.dumps(part), "")

        with patch.object(github.subprocess, "run", side_effect=run):
            tickets, status = github.load_issues("owner/repo")
        return tickets, status, pages

    def test_each_title_form_gives_a_ticket_and_no_issue_is_dropped(self) -> None:
        tickets, status, _ = self.read([
            issue(1, "RIV-064 CONSOLE-ORG: one project"),
            issue(2, "ERP-3930 [FE] 報價單縮成一張 A4", ["模組：CRM"]),
            issue(3, "ERP-12 專案組成員"),
            issue(4, "沒有票號的回饋"),
        ])
        self.assertTrue(status["ok"])
        self.assertEqual([(t["id"], t["slug"], t["title"]) for t in tickets], [
            ("RIV-064", "CONSOLE-ORG", "one project"),
            ("ERP-3930", "FE", "報價單縮成一張 A4"),
            ("ERP-12", "", "專案組成員"),
            ("#4", "", "沒有票號的回饋"),
        ])
        self.assertEqual(tickets[1]["module"], "CRM")

    def test_all_pages_are_read_for_878_issues(self) -> None:
        tickets, _, pages = self.read([issue(n, f"ERP-{n} [BE] x") for n in range(1, 879)])
        self.assertEqual(len({t["id"] for t in tickets}), 878)
        self.assertEqual(pages[0], 1)
        self.assertTrue(set(range(1, 10)) <= set(pages))

    def test_exactly_100_issues_and_few_issues(self) -> None:
        self.assertEqual(len(self.read([issue(n, f"T-{n} x") for n in range(1, 101)])[0]), 100)
        tickets, _, pages = self.read([issue(1, "T-1 x")])
        self.assertEqual((len(tickets), pages), (1, [1]))

    def test_a_page_that_fails_fails_the_read(self) -> None:
        tickets, status, _ = self.read([issue(n, f"T-{n} x") for n in range(1, 400)], fail_page=3)
        self.assertEqual(tickets, [])
        self.assertFalse(status["ok"])

    def test_masks_fake_key_in_issue_fields_and_release_tag(self) -> None:
        fake_key = "".join(["gh", "p_", "A1b2C3d4E5f6G7h8I9j0K1l2"])
        tickets, status, _ = self.read([
            issue(
                7,
                f"RIV-077 SEC: Rotate {fake_key}",
                labels=[f"module:auth-{fake_key}"],
                body=f"zh: 輪換 {fake_key}\nmodule: auth-{fake_key}",
                html_url=f"https://github.com/owner/repo/issues/7?k={fake_key}",
            ),
        ])
        self.assertTrue(status["ok"])
        ticket = tickets[0]
        for field in ("title", "zh", "module", "url"):
            self.assertNotIn(fake_key, ticket[field])
            self.assertIn("***", ticket[field])

        def run_release(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            payload = {
                "tag_name": f"v1.0-{fake_key}",
                "published_at": "2026-12-25T00:00:00Z",
                "html_url": f"https://github.com/owner/repo/releases/tag/{fake_key}",
            }
            return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")

        with patch.object(github.subprocess, "run", side_effect=run_release):
            release, rel_status = github.load_latest_release("owner/repo")
        self.assertTrue(rel_status["ok"])
        self.assertIsNotNone(release)
        assert release is not None
        self.assertNotIn(fake_key, release["tag"])
        self.assertNotIn(fake_key, release["url"])
        self.assertIn("***", release["tag"])

    def test_lost_issue_retries_once_and_accepts_when_numbers_match(self) -> None:
        tickets, status, pages = self.read(
            [issue(1, "T-1 first"), issue(2, "T-2 second")],
            open_count=3,
        )
        self.assertTrue(status["ok"])
        self.assertEqual([t["number"] for t in tickets], [1, 2])
        self.assertEqual(pages, [1, 1])

    def test_lost_issue_returns_union_and_ok_false_when_second_read_differs(self) -> None:
        reads = [
            [issue(1, "T-1 one"), issue(3, "T-3 three")],
            [issue(2, "T-2 two"), issue(3, "T-3 three")],
        ]
        call_index = [0]

        def run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            endpoint = cmd[2]
            if endpoint == "repos/owner/repo":
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"open_issues_count": 3}), "")
            batch = reads[call_index[0]]
            call_index[0] += 1
            return subprocess.CompletedProcess(cmd, 0, json.dumps(batch), "")

        with patch.object(github.subprocess, "run", side_effect=run):
            tickets, status = github.load_issues("owner/repo")
        self.assertFalse(status["ok"])
        self.assertTrue(status["reason"])
        self.assertEqual(sorted(t["number"] for t in tickets), [1, 2, 3])
        self.assertEqual(call_index[0], 2)

    def test_masks_raw_title_before_parsing_slug_and_masks_slug_and_labels(self) -> None:
        tickets, status, _ = self.read([
            issue(
                1,
                "RIV-1 TOKEN: inventedVal111",
                labels=["token:inventedLbl222", "module:auth-secret=inventedMod333"],
            ),
            issue(2, "RIV-2 [secret=inventedSlug444,x] fix title"),
        ])
        self.assertTrue(status["ok"])
        serialized = json.dumps(tickets, ensure_ascii=False)
        for secret in ("inventedVal111", "inventedLbl222", "inventedMod333", "inventedSlug444"):
            self.assertNotIn(secret, serialized)
        self.assertEqual(tickets[0]["id"], "RIV-1")
        self.assertEqual(tickets[0]["slug"], "TOKEN")
        self.assertEqual(tickets[0]["title"], "***")
        self.assertIn("token:***", tickets[0]["labels"])
        self.assertIn("***", tickets[1]["slug"])

    def test_masks_the_value_after_an_auth_scheme_in_a_title(self) -> None:
        tickets, _, _ = self.read([issue(1, "RIV-1 TOKEN: Bearer inventedVal555"),
                                   issue(2, 'RIV-2 FIX: {"token": "inventedVal666"}'),
                                   issue(3, "RIV-3 secret API_KEY: inventedVal777"),
                                   issue(4, 'RIV-4 FIX: {"token": [ "inventedVal888" ]}')])
        serialized = json.dumps(tickets, ensure_ascii=False)
        self.assertNotIn("inventedVal555", serialized)
        self.assertNotIn("inventedVal666", serialized)
        self.assertNotIn("inventedVal777", serialized)
        self.assertNotIn("inventedVal888", serialized)

    def test_multipage_reads_twice_and_catches_closed_issue_shift_when_count_agrees(self) -> None:
        all_issues = [issue(n, f"T-{n} item") for n in range(1, 107)]
        read_count = [0]
        pages_seen: list[int] = []

        def run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            endpoint = cmd[2]
            if endpoint == "repos/owner/repo":
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"open_issues_count": 105}), "")
            page = int(endpoint.rsplit("page=", 1)[1])
            pages_seen.append(page)
            if page == 1:
                read_count[0] += 1
            if read_count[0] == 1:
                # Issue #1 closes after page 1, so #101 shifts from page 2 to page 1 and is missed; total is still 105.
                part = all_issues[0:100] if page == 1 else (all_issues[101:106] if page == 2 else [])
            else:
                part = all_issues[1:101] if page == 1 else (all_issues[101:106] if page == 2 else [])
            return subprocess.CompletedProcess(cmd, 0, json.dumps(part), "")

        with patch.object(github.subprocess, "run", side_effect=run):
            tickets, status = github.load_issues("owner/repo")
        self.assertFalse(status["ok"])
        self.assertEqual(status["reason"], github.LIST_CHANGED_ERR)
        self.assertEqual(read_count[0], 2)
        self.assertEqual(sorted(t["number"] for t in tickets), list(range(1, 107)))
        self.assertGreaterEqual(pages_seen.count(1), 2)

    def test_multipage_duplicate_number_in_one_read_reports_list_changed(self) -> None:
        all_issues = [issue(n, f"T-{n} item") for n in range(1, 106)]
        read_count = [0]

        def run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            endpoint = cmd[2]
            if endpoint == "repos/owner/repo":
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"open_issues_count": 105}), "")
            page = int(endpoint.rsplit("page=", 1)[1])
            if page == 1:
                read_count[0] += 1
            if read_count[0] == 1:
                part = all_issues[0:100] if page == 1 else (all_issues[99:105] if page == 2 else [])
            else:
                part = all_issues[0:100] if page == 1 else (all_issues[100:105] if page == 2 else [])
            return subprocess.CompletedProcess(cmd, 0, json.dumps(part), "")

        with patch.object(github.subprocess, "run", side_effect=run):
            tickets, status = github.load_issues("owner/repo")
        self.assertFalse(status["ok"])
        self.assertEqual(status["reason"], github.LIST_CHANGED_ERR)
        self.assertEqual(read_count[0], 2)
        self.assertEqual(sorted(t["number"] for t in tickets), list(range(1, 106)))

    def test_single_page_needs_one_read_only(self) -> None:
        tickets, status, pages = self.read([issue(n, f"T-{n} item") for n in range(1, 6)])
        self.assertTrue(status["ok"])
        self.assertEqual(len(tickets), 5)
        self.assertEqual(pages, [1])


if __name__ == "__main__":
    unittest.main()
