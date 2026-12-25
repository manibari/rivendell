"""Tests for reading issues: titles of other projects, pages, and a page that fails."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from console import github  # noqa: E402


def issue(number: int, title: str, labels: list[str] | None = None) -> dict:
    return {"number": number, "title": title, "state": "open", "body": "", "html_url": "",
            "labels": [{"name": name} for name in (labels or [])]}


class LoadIssuesTest(unittest.TestCase):
    def read(self, issues: list[dict], fail_page: int = 0) -> tuple[list[dict], dict, list[int]]:
        pages: list[int] = []

        def run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            page = int(cmd[2].rsplit("page=", 1)[1])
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


if __name__ == "__main__":
    unittest.main()
