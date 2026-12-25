"""Tests for console org source readers, isolation, and safety."""
from __future__ import annotations

from datetime import timedelta
import json
import subprocess
import unittest
from unittest.mock import patch

from test_fixtures import DEFAULT_COURT, NOW, OrgFixtureTestCase, card_by_id, make_issue, stock_by_id
from console import build_org
from console import github as console_github


class ConsoleSourcesTest(OrgFixtureTestCase):
    def test_gh_subprocess_receives_devnull_stdin(self) -> None:
        recorded_stdins: list[object] = []
        real_run = subprocess.run

        def spy_run(*args: object, **kwargs: object) -> subprocess.CompletedProcess:
            recorded_stdins.append(kwargs.get("stdin"))
            return real_run(*args, **kwargs)

        self.write_issues([make_issue(1, "RIV-401", "IN", "Stdin check", labels=["gate:passed"])])
        with patch.object(console_github.subprocess, "run", side_effect=spy_run):
            org = self.run_build()
        self.assertEqual(len(recorded_stdins), 2)
        self.assertTrue(all(item == subprocess.DEVNULL for item in recorded_stdins))
        self.assertTrue(org["sources"]["issues"]["ok"])
        self.assertTrue(org["sources"]["release"]["ok"])
        self.assertEqual([card["id"] for card in org["cards"]], ["RIV-401"])

    def test_other_project_runs_and_runner_are_not_shown(self) -> None:
        other_project = self.home / "Code" / "Chimes" / "ChimesERP"
        sibling_prefix = self.home / "Code" / "Personal" / "rivendell-other"
        other_project.mkdir(parents=True)
        sibling_prefix.mkdir(parents=True)
        self.write_issues([make_issue(12, "RIV-301", "ISO", "Isolated ticket", labels=["status:in-progress"])])
        self.add_live_run("20261225-115500-codex-other", "RIV-301", "codex", 5, worktree=str(other_project))
        self.add_live_run("20261225-115600-gemini-sibling", "RIV-301", "gemini", 4, worktree=str(sibling_prefix))
        self.write_runner({
            "current": {
                "repo": "ChimesAI/ChimesERP",
                "ticket": "RIV-301",
                "session_id": "other-session",
                "session_state": "running",
                "started_at": (NOW - timedelta(minutes=3)).isoformat(),
            },
        })
        org = self.run_build()
        for team in org["teams"]:
            for role in ("dev", "qa"):
                self.assertEqual(team[role]["cards"], [])
                self.assertIsNone(team[role]["session"])
        self.assertEqual(org["cards"], [])
        card = stock_by_id(org, "RIV-301")
        self.assertEqual(card["station"], "stock")
        self.assertEqual(card["state"], "no-session")

    def test_gh_failure_gives_ok_false_with_no_exception_or_leak(self) -> None:
        leaked_stderr = f"fatal at {self.home}/secret token=supersecret123"
        org = self.run_build({"FAKE_GH_FAIL": "1", "FAKE_GH_STDERR": leaked_stderr})
        self.assertFalse(org["sources"]["issues"]["ok"])
        self.assertTrue(org["sources"]["issues"]["reason"])
        self.assertTrue(org["sources"]["court"]["ok"])
        serialized = json.dumps(org, ensure_ascii=False)
        self.assertNotIn(str(self.home), serialized)
        self.assertNotIn("supersecret123", serialized)

    def test_missing_old_seats_or_invalid_teams_or_censors_court_gives_ok_false(self) -> None:
        empty_project = self.home / "Code" / "Personal" / "no-court"
        empty_project.mkdir(parents=True)
        missing_org = build_org(empty_project, home=self.home, now=NOW)
        self.assertFalse(missing_org["sources"]["court"]["ok"])
        self.assertTrue(missing_org["sources"]["court"]["reason"])
        self.assertEqual(missing_org["teams"], [])

        invalid_courts = [
            {
                "version": 1,
                "project": "rivendell",
                "repo": "manibari/rivendell",
                "seats": [{"id": "codex-1", "name": "Codex 1", "executor": "codex", "job": "dev"}],
            },
            {"version": 1, "project": "rivendell", "repo": "manibari/rivendell", "teams": []},
            {
                "version": 1,
                "project": "rivendell",
                "repo": "manibari/rivendell",
                "teams": [{"id": "team-1", "name": "第一組", "dev": {"id": "codex-1", "name": "Codex 1"}}],
            },
            {**DEFAULT_COURT, "censors": "not-a-list"},
            {**DEFAULT_COURT, "censors": [{"id": "gemini-2", "name": "Gemini 2"}]},
            {**DEFAULT_COURT, "labels": "not-a-dict"},
            {**DEFAULT_COURT, "labels": {"unknown_status": "狀態：未知"}},
            {**DEFAULT_COURT, "labels": {"in_progress": 123}},
            {**DEFAULT_COURT, "labels": {"qa": ["狀態：審查"]}},
            {**DEFAULT_COURT, "labels": {"queued": "   "}},
        ]
        for bad_court in invalid_courts:
            self.write_court(bad_court)
            org = self.run_build()
            self.assertFalse(org["sources"]["court"]["ok"])
            self.assertTrue(org["sources"]["court"]["reason"])
            self.assertEqual(org["teams"], [])

    def test_version_with_release_without_release_404_and_error(self) -> None:
        self.write_release(None)
        org_none = self.run_build()
        self.assertIsNone(org_none["version"])
        self.assertTrue(org_none["sources"]["release"]["ok"])

        self.write_release({
            "tag_name": "v2.3.0",
            "published_at": "2026-12-20T08:30:00Z",
            "html_url": "https://github.com/manibari/rivendell/releases/tag/v2.3.0",
        })
        org_rel = self.run_build()
        self.assertTrue(org_rel["sources"]["release"]["ok"])
        self.assertEqual(org_rel["version"], {
            "tag": "v2.3.0",
            "published_at": "2026-12-20T08:30:00Z",
            "url": "https://github.com/manibari/rivendell/releases/tag/v2.3.0",
        })

        org_err = self.run_build({"FAKE_GH_RELEASE_FAIL": "1", "FAKE_GH_RELEASE_STDERR": "token=secretvalue"})
        self.assertIsNone(org_err["version"])
        self.assertFalse(org_err["sources"]["release"]["ok"])
        self.assertTrue(org_err["sources"]["release"]["reason"])
        self.assertNotIn("secretvalue", json.dumps(org_err, ensure_ascii=False))

    def test_masks_run_text_and_omits_home_path_and_brief(self) -> None:
        self.write_issues([
            make_issue(
                14,
                "RIV-303",
                "SAFE",
                "Safe output",
                zh="安全輸出",
                labels=["status:in-progress"],
                body_extra="PRIVATE_BRIEF_BODY_TEXT_NEVER_RETURN",
            ),
        ])
        self.add_live_run(
            "20261225-115500-codex-safe",
            "RIV-303",
            "codex",
            5,
            session_id="token=mysecretvalue123",
            model=f"{self.home}/custom-model",
            brief_file=f"{self.home}/brief.md",
        )
        org = self.run_build()
        serialized = json.dumps(org, ensure_ascii=False)
        self.assertNotIn(str(self.home), serialized)
        self.assertNotIn("PRIVATE_BRIEF_BODY_TEXT_NEVER_RETURN", serialized)
        self.assertNotIn("mysecretvalue123", serialized)
        self.assertEqual(card_by_id(org, "RIV-303")["session_id"], "token=***")


if __name__ == "__main__":
    unittest.main()
