"""Tests for local source reading, court validation, sessions, versions, and safety masking."""
from __future__ import annotations

import json
import os
import unittest

from test_fixtures import DEFAULT_COURT, OrgFixtureTestCase, card_by_id, make_issue


class ConsoleSourcesTest(OrgFixtureTestCase):
    def test_absent_and_invalid_source_links(self) -> None:
        self.runs_dir.rmdir()
        state = self.runner_dir / "state.json"
        for target in (None, "missing"):
            for path in (self.runs_dir, state):
                path.symlink_to(target or path.name)
            sources = self.run_build()["sources"]
            for key in ("code_runs", "runner"):
                with self.subTest(key=key, target=target):
                    self.assertFalse(sources[key]["ok"])
                    self.assertTrue(sources[key]["reason"])
                    self.assertNotIn(str(self.home), sources[key]["reason"])
            self.runs_dir.unlink()
            state.unlink()
        sources = self.run_build()["sources"]
        for key in ("code_runs", "runner"):
            self.assertTrue(sources[key]["ok"])

    def test_invalid_links_inside_run(self) -> None:
        self.add_live_run("sample", "RIV-085", "codex", 5)
        for name in ("events.jsonl", "summary.json", "run.json"):
            path = self.runs_dir / "sample" / name
            if name == "run.json":
                path.unlink()
            path.symlink_to(name)
            with self.subTest(name=name):
                status = self.run_build()["sources"]["code_runs"]
                self.assertFalse(status["ok"])
                self.assertNotIn(str(self.home), status["reason"])
            path.unlink()

    def test_ignores_runs_outside_project_and_marks_unreadable_json(self) -> None:
        other_project = self.home / "Code" / "Personal" / "other-project"
        other_project.mkdir(parents=True)
        self.write_issues([
            make_issue(13, "RIV-301", "ISO", "Isolated project", labels=["status:in-progress"]),
        ])
        self.write_run("20261225-115000-codex-other", {
            "pid": os.getpid(),
            "executor": "codex",
            "worktree": str(other_project),
            "ticket": "RIV-301",
            "session_id": "other-session",
            "started_at": "2026-12-25T11:50:00+00:00",
        })
        broken_folder = self.runs_dir / "20261225-115100-codex-broken"
        broken_folder.mkdir(parents=True)
        (broken_folder / "run.json").write_text("{not-json", encoding="utf-8")

        org = self.run_build()
        self.assertEqual(org["cards"], [])
        self.assertEqual(org["stock"]["total"], 1)
        self.assertEqual(org["stock"]["no_session"], 1)
        self.assertFalse(org["sources"]["code_runs"]["ok"])
        self.assertTrue(org["sources"]["code_runs"]["reason"])
        self.assertTrue(org["sources"]["issues"]["ok"])

    def test_gh_failure_returns_sources_issues_ok_false_without_leaking_stderr(self) -> None:
        org = self.run_build({
            "FAKE_GH_FAIL": "1",
            "FAKE_GH_STDERR": f"Authorization: Bearer supersecret123 in {self.home}",
        })
        self.assertEqual(org["cards"], [])
        self.assertEqual(org["stock"]["total"], 0)
        self.assertFalse(org["sources"]["issues"]["ok"])
        self.assertTrue(org["sources"]["issues"]["reason"])
        self.assertTrue(org["sources"]["court"]["ok"])
        serialized = json.dumps(org, ensure_ascii=False)
        self.assertNotIn(str(self.home), serialized)
        self.assertNotIn("supersecret123", serialized)

    def test_invalid_court_old_labels_unknown_station_or_gate_mismatch_gives_ok_false(self) -> None:
        empty_project = self.home / "Code" / "Personal" / "no-court"
        empty_project.mkdir(parents=True)
        from console import build_org
        missing_org = build_org(empty_project, home=self.home)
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
            {**DEFAULT_COURT, "labels": {"queued": "狀態：排隊"}},
            {**DEFAULT_COURT, "stations": "not-a-dict"},
            {**DEFAULT_COURT, "stations": {"unknown_status": "狀態：未知"}},
            {**DEFAULT_COURT, "stations": {"work": 123}},
            {**DEFAULT_COURT, "stations": {"check": ["狀態：審查"]}},
            {**DEFAULT_COURT, "stations": {"queued": "   "}},
            {**DEFAULT_COURT, "stations": {"work": "gate:passed"}},
            {**DEFAULT_COURT, "stations": {"assign": "門下：通過"}, "gate": {"passed_label": "gate:passed"}},
            {
                **DEFAULT_COURT,
                "stations": {"returned-to-drafter": "門下：退回"},
                "gate": {"returned_label": "gate:returned"},
            },
        ]
        for bad_court in invalid_courts:
            self.write_court(bad_court)
            org = self.run_build()
            self.assertFalse(org["sources"]["court"]["ok"], msg=f"expected invalid: {bad_court}")
            self.assertTrue(org["sources"]["court"]["reason"])
            self.assertEqual(org["teams"], [])

    def test_stations_decides_when_gate_labels_absent_or_matching(self) -> None:
        self.write_court({
            **DEFAULT_COURT,
            "stations": {"assign": "門下：通過", "returned-to-drafter": "門下：退回"},
            "gate": {},
        })
        self.write_issues([
            make_issue(1, "RIV-310", "ASN", "Custom assign", labels=["門下：通過"]),
            make_issue(2, "RIV-311", "RET", "Custom returned", labels=["門下：退回"]),
        ])
        org = self.run_build()
        self.assertTrue(org["sources"]["court"]["ok"])
        self.assertEqual(card_by_id(org, "RIV-310")["station"], "assign")
        self.assertEqual((card_by_id(org, "RIV-311")["station"], card_by_id(org, "RIV-311")["state"]), ("draft", "returned"))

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

    def test_executor_session_comes_from_newest_events_within_20_lines_and_run_session_is_started_by(self) -> None:
        self.write_issues([
            make_issue(15, "RIV-304", "SESS", "Newest events", labels=["status:in-progress"]),
            make_issue(16, "RIV-305", "LATE", "Beyond 20 lines", labels=["status:in-progress"]),
        ])
        self.add_live_run("20261225-115500-codex-304", "RIV-304", "codex", 5, session_id="launcher-claude-1")
        ev0 = self.write_events(
            "20261225-115500-codex-304",
            [json.dumps({"type": "thread.started", "thread_id": "exec-old-thread"})],
            filename="events.jsonl",
        )
        ev1 = self.write_events(
            "20261225-115500-codex-304",
            [
                "not json",
                json.dumps({"type": "turn.started"}),
                json.dumps({"type": "thread.started", "thread_id": "exec-new-thread"}),
                json.dumps({"type": "thread.started", "thread_id": "exec-second-ignored"}),
            ],
            filename="events.retry1.jsonl",
        )
        os.utime(ev0, (1000, 1000))
        os.utime(ev1, (2000, 2000))

        self.add_live_run("20261225-115600-gemini-305", "RIV-305", "gemini", 4, session_id="launcher-claude-2")
        twenty_noise = [json.dumps({"type": "log", "n": idx}) for idx in range(20)]
        twenty_noise.append(json.dumps({"type": "thread.started", "thread_id": "too-late-thread"}))
        self.write_events("20261225-115600-gemini-305", twenty_noise)

        org = self.run_build()
        card304 = card_by_id(org, "RIV-304")
        self.assertEqual(card304["session_id"], "exec-new-thread")
        self.assertEqual(card304["started_by"], "launcher-claude-1")

        card305 = card_by_id(org, "RIV-305")
        self.assertIsNone(card305["session_id"])
        self.assertEqual(card305["started_by"], "launcher-claude-2")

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
        self.assertIsNone(card_by_id(org, "RIV-303")["session_id"])
        self.assertEqual(card_by_id(org, "RIV-303")["started_by"], "token=***")

    def test_masks_court_text_and_validation_problems(self) -> None:
        self.write_court({
            "version": 1,
            "project": "proj token=fakeProj111",
            "repo": "manibari/secret=fakeRepo222",
            "teams": [{
                "id": "team-token=fakeTid333",
                "name": "第一州 password=fakeTname444",
                "dev": {"id": "dev-token=fakeDid555", "name": "Dev secret=fakeDname666", "executor": "codex"},
                "qa": {"id": "qa-token=fakeQid777", "name": "QA secret=fakeQname888", "executor": "claude"},
            }],
            "censors": [{"id": "censor-token=fakeCid999", "name": "Censor secret=fakeCname000", "executor": "gemini"}],
            "stations": {"work": "work:token=fakeLbl123"},
        })
        self.write_issues([
            make_issue(1, "RIV-320", "MASK", "Masked court", labels=["work:token=fakeLbl123"]),
            make_issue(2, "RIV-321", "CENS", "Censor card", labels=["status:review"]),
        ])
        org = self.run_build({"FAKE_GH_REPO": "manibari/secret=fakeRepo222"})
        serialized = json.dumps(org, ensure_ascii=False)
        for secret in (
            "fakeProj111", "fakeRepo222", "fakeTid333", "fakeTname444",
            "fakeDid555", "fakeDname666", "fakeQid777", "fakeQname888",
            "fakeCid999", "fakeCname000", "fakeLbl123",
        ):
            self.assertNotIn(secret, serialized)
        self.assertIn("***", org["project"])
        self.assertIn("***", org["repo"])
        self.assertIn("***", card_by_id(org, "RIV-321")["person"])

        for bad_stations, secret in (
            ({"token=fakeKey555": "x:y"}, "fakeKey555"),
            ({"work": "dup:secret=fakeDup666", "check": "dup:secret=fakeDup666"}, "fakeDup666"),
        ):
            self.write_court({**DEFAULT_COURT, "stations": bad_stations})
            bad_org = self.run_build()
            self.assertFalse(bad_org["sources"]["court"]["ok"])
            self.assertNotIn(secret, bad_org["sources"]["court"]["reason"])
            self.assertIn("***", bad_org["sources"]["court"]["reason"])

    def test_unreadable_events_file_reports_code_runs_error_without_home_path(self) -> None:
        self.write_issues([
            make_issue(17, "RIV-330", "EV", "Unreadable events", labels=["status:in-progress"]),
        ])
        self.add_live_run("20261225-115500-codex-330", "RIV-330", "codex", 5)
        ev_path = self.write_events(
            "20261225-115500-codex-330",
            [json.dumps({"type": "thread.started", "thread_id": "hidden-thread"})],
        )
        os.chmod(ev_path, 0o000)
        self.addCleanup(lambda: os.chmod(ev_path, 0o644))

        org = self.run_build()
        self.assertFalse(org["sources"]["code_runs"]["ok"])
        self.assertTrue(org["sources"]["code_runs"]["reason"])
        self.assertNotIn(str(self.home), org["sources"]["code_runs"]["reason"])
        self.assertNotIn(str(self.home), json.dumps(org, ensure_ascii=False))
        self.assertIsNone(card_by_id(org, "RIV-330")["session_id"])


if __name__ == "__main__":
    unittest.main()
