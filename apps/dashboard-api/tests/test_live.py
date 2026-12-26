import builtins
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import server
from routes.monitoring import live as live_route
from live import board


class LiveBoardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.claude = self.home / ".claude"
        self.sessions = self.claude / "sessions"
        self.transcripts = self.claude / "projects"
        self.runs = self.home / ".local/state/sk/code-runs"
        for path in (self.sessions, self.transcripts, self.runs):
            path.mkdir(parents=True)
        self.repo = self.home / "project"
        self.repo.mkdir()
        (self.claude / "projects.json").write_text(json.dumps({"專案": {"repo": str(self.repo)}}))
        self.env = patch.dict(os.environ, {"LIVE_HOME": str(self.home)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.git = patch.object(board, "repo_details", return_value=([], {"count": 1}))
        self.git_mock = self.git.start()
        self.addCleanup(self.git.stop)

    def test_openapi_and_route(self) -> None:
        self.assertIn("/api/live", server.app.openapi()["paths"])
        live_route._cache.clear()
        result = live_route.api_live()
        self.assertEqual(set(result), {"generated_at", "projects", "needs_owner", "errors"})
        self.assertIs(result, live_route.api_live())

    def test_sessions_and_masking_and_key_is_never_opened(self) -> None:
        worktree = self.repo / ".claude/worktrees/task"
        worktree.mkdir(parents=True)
        sid = "12345678-aaaa-4bbb-8ccc-123456789abc"
        now = time.time()
        row = {"pid": os.getpid(), "sessionId": sid, "cwd": str(worktree),
               "name": "開發", "kind": "local", "status": "waiting",
               "updatedAt": int(now * 1000), "statusUpdatedAt": int((now - 20) * 1000)}
        (self.sessions / f"{os.getpid()}.json").write_text(json.dumps(row))
        (self.sessions / "99999999.json").write_text(json.dumps({**row, "pid": 99999999}))
        (self.sessions / "private.key").write_text("must never open")
        folder = self.transcripts / str(worktree).replace("/", "-").replace(".", "-")
        folder.mkdir()
        started = datetime.fromtimestamp(now - 700, timezone.utc).isoformat()
        entries = [
            {"timestamp": started, "message": {"role": "assistant", "content": [
                {"type": "text", "text": "Working"},
                {"type": "tool_use", "id": "tool-1", "name": "Bash",
                 "input": {"command": "echo token=abcd1234"}}],
                "usage": {"input_tokens": 10, "cache_read_input_tokens": 20,
                          "cache_creation_input_tokens": 30}}},
        ]
        (folder / f"{sid}.jsonl").write_text("".join(json.dumps(e) + "\n" for e in entries))
        original_open = builtins.open

        def guarded_open(file, *args, **kwargs):
            self.assertFalse(str(file).endswith(".key"))
            return original_open(file, *args, **kwargs)

        with patch("builtins.open", side_effect=guarded_open):
            result = board.build_board()
        self.assertEqual(len(result["projects"]), 1)
        project = result["projects"][0]
        self.assertEqual(project["repo"], str(self.repo.resolve()))
        self.assertEqual(len(project["sessions"]), 1)
        session = project["sessions"][0]
        self.assertEqual(session["running_tool"]["name"], "Bash")
        self.assertEqual(session["running_tool"]["started_at"], started)
        self.assertIn("token=***", session["running_tool"]["detail"])
        self.assertEqual(session["context_tokens"], 60)
        self.assertEqual(result["needs_owner"][0]["reasons"], ["waiting", "long_tool"])
        self.assertEqual(result["needs_owner"][0]["since"], session["status_since"])
        self.assertEqual(len(result["needs_owner"]), 1)

    def test_run_states_and_source_errors(self) -> None:
        now = time.time()
        states = [("done", {"exit": 0, "seconds": 12, "changed": ["a"]}, 0),
                  ("failed", {"exit": 1, "error": "bad", "changed": []}, 0),
                  ("running", None, os.getpid()),
                  ("no_result", None, 99999999)]
        for index, (name, summary, pid) in enumerate(states):
            folder = self.runs / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-codex-{name}"
            folder.mkdir()
            (folder / "run.json").write_text(json.dumps({"pid": pid, "executor": "codex",
                                                            "worktree": str(self.repo), "started_at": "2026-11-30T12:00:00Z",
                                                            "brief_file": str(folder / "brief.md")}))
            events = folder / "events.jsonl"
            events.write_text('{"type":"task_started"}\n')
            if name == "no_result":
                os.utime(events, (now - 400, now - 400))
            if summary is not None:
                (folder / "summary.json").write_text(json.dumps(summary))
        result = board.build_board()
        runs = {r["ticket"]: r for r in result["projects"][0]["runs"]}
        self.assertEqual({k: v["state"] for k, v in runs.items()},
                         {name: name for name, _, _ in states})
        self.assertEqual(runs["done"]["changed_files"], 1)
        self.assertEqual(runs["failed"]["error"], "bad")
        self.assertEqual(runs["running"]["last_event_type"], "task_started")
        self.assertEqual({n["reason"] for n in result["needs_owner"]}, {"failed", "no_result"})
        self.assertLess(time.time() - now, 1)
        self.sessions.rmdir()
        broken = board.build_board()
        self.assertTrue(any(e["path"] == str(self.sessions) for e in broken["errors"]))

    def test_session_agent_counts_and_owner_times(self) -> None:
        from datetime import timedelta

        now = datetime.now(timezone.utc)
        sid = "12345678-aaaa-4bbb-8ccc-123456789abc"
        other_sid = "87654321-aaaa-4bbb-8ccc-123456789abc"
        self.write_session(sid, status="waiting", content={"timestamp": (now - timedelta(minutes=11)).isoformat(),
            "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "one",
                "name": "Bash", "input": {"command": "pwd"}}]}})
        row = json.loads((self.sessions / f"{os.getpid()}.json").read_text())
        row["sessionId"] = other_sid
        row["status"] = "idle"
        (self.sessions / "other.json").write_text(json.dumps(row))
        folder = self.transcripts / str(self.repo).replace("/", "-").replace(".", "-")
        (folder / f"{other_sid}.jsonl").write_text("")
        states = [("running", sid, None), ("done", sid, {"exit": 0}),
                  ("failed", sid, {"exit": 1, "error": "bad"}),
                  ("old", None, {"exit": 0}), ("no-result", None, None)]
        for index, (ticket, run_sid, summary) in enumerate(states):
            run_folder = self.runs / f"{now.strftime('%Y%m%d-%H%M%S')}-codex-{ticket}"
            run_folder.mkdir()
            (run_folder / "run.json").write_text(json.dumps({"pid": os.getpid() if ticket == "running" else 0,
                "executor": "codex", "worktree": str(self.repo), "session_id": run_sid,
                "started_at": (now - timedelta(minutes=index + 1)).isoformat()}))
            if summary is not None:
                (run_folder / "summary.json").write_text(json.dumps(summary))
            events = run_folder / "events.jsonl"
            events.write_text('{"type":"task_started"}\n')
            if ticket == "no-result":
                old_time = time.time() - 400
                os.utime(events, (old_time, old_time))
        result = board.build_board()
        sessions = {item["session_id"]: item for item in result["projects"][0]["sessions"]}
        self.assertEqual(sessions["12345678"]["agents"],
                         {"running": 1, "done": 1, "failed": 1, "no_result": 0, "total": 3})
        self.assertEqual(sessions["87654321"]["agents"],
                         {"running": 0, "done": 0, "failed": 0, "no_result": 0, "total": 0})
        runs = {item["ticket"]: item for item in result["projects"][0]["runs"]}
        self.assertEqual(runs["running"]["session_id"], "12345678")
        self.assertIsNone(runs["old"]["session_id"])
        needs = {item.get("ticket") or item.get("session_id"): item for item in result["needs_owner"]}
        self.assertEqual(needs["12345678"]["since"], sessions["12345678"]["status_since"])
        self.assertEqual(needs["failed"]["since"], runs["failed"]["last_event_at"])
        self.assertEqual(needs["no-result"]["since"], runs["no-result"]["last_event_at"])
        output = board.format_board(result)
        self.assertIn("派出 agent：3（執行中 1、完成 1、失敗 1）", output)
        self.assertEqual(output.count("派出 agent："), 1)

    def write_session(self, sid, status="busy", cwd=None, content=None):
        cwd = cwd or self.repo
        now = time.time()
        row = {"pid": os.getpid(), "sessionId": sid, "cwd": str(cwd), "name": "開發",
               "kind": "local", "status": status, "updatedAt": int(now * 1000),
               "statusUpdatedAt": int(now * 1000)}
        (self.sessions / f"{os.getpid()}.json").write_text(json.dumps(row))
        if content is not None:
            folder = self.transcripts / str(cwd).replace("/", "-").replace(".", "-")
            folder.mkdir(exist_ok=True)
            (folder / f"{sid}.jsonl").write_text(json.dumps(content) + "\n")

    def test_missing_run_metadata_maps_worktrees_and_unknown(self):
        tree = self.repo / ".worktrees" / "codex-1008-expense-payout-flow"
        tree.mkdir(parents=True)
        session_repo = self.home / "other"
        session_tree = session_repo / ".claude/worktrees" / "active-task"
        session_tree.mkdir(parents=True)
        self.write_session("12345678-aaaa-4bbb-8ccc-123456789abc", cwd=session_tree)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        for ticket in (tree.name, session_tree.name, "unknown-task"):
            (self.runs / f"{stamp}-codex-{ticket}").mkdir()
        result = board.build_board()
        runs = {p["name"]: [r["ticket"] for r in p["runs"]] for p in result["projects"]}
        self.assertIn(tree.name, runs["專案"])
        self.assertIn(session_tree.name, runs["other"])
        self.assertEqual(runs["未知"], ["unknown-task"])
        self.assertFalse(any("run.json" in e["path"] for e in result["errors"]))

    def test_transcript_timestamp_usage_and_idle_tool(self):
        sid = "12345678-aaaa-4bbb-8ccc-123456789abc"
        started = datetime.fromtimestamp(time.time() - 700, timezone.utc).isoformat()
        content = {"timestamp": started, "message": {"role": "assistant",
                   "usage": {"input_tokens": "bad", "cache_read_input_tokens": 3},
                   "content": [{"type": "tool_use", "id": "one", "name": "Bash",
                                "input": {"command": "pwd"}}]}}
        self.write_session(sid, status="waiting", content=content)
        result = board.build_board()
        session = result["projects"][0]["sessions"][0]
        self.assertEqual(session["running_tool"]["started_at"], started)
        self.assertEqual(session["context_tokens"], 3)
        self.assertEqual(result["needs_owner"][0]["reasons"], ["waiting", "long_tool"])
        self.write_session(sid, status="busy", content=content)
        long_tool = board.build_board()
        self.assertEqual(long_tool["needs_owner"][0]["reasons"], ["long_tool"])
        self.assertEqual(long_tool["needs_owner"][0]["since"], started)
        self.write_session(sid, status="idle", content=content)
        idle = board.build_board()
        self.assertIsNone(idle["projects"][0]["sessions"][0]["running_tool"])
        self.assertEqual(idle["needs_owner"], [])

    def test_invalid_id_and_symlink_transcript_are_rejected(self):
        outside = self.home / "outside.jsonl"
        outside.write_text("private")
        self.write_session("../outside")
        result = board.build_board()
        self.assertTrue(any("ID" in e["reason"] for e in result["errors"]))
        sid = "12345678-aaaa-4bbb-8ccc-123456789abc"
        self.write_session(sid)
        folder = self.transcripts / str(self.repo).replace("/", "-").replace(".", "-")
        folder.mkdir(exist_ok=True)
        (folder / f"{sid}.jsonl").symlink_to(outside)
        result = board.build_board()
        self.assertTrue(any("符號連結" in e["reason"] for e in result["errors"]))

    def test_event_stat_race_and_long_last_line(self):
        events = self.home / "events.jsonl"
        events.write_text(json.dumps({"type": "long", "body": "x" * 20000}) + "\n")
        self.assertEqual(json.loads(board.last_line(events, []))["type"], "long")
        folder = self.runs / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-codex-task"
        folder.mkdir()
        (folder / "run.json").write_text(json.dumps({"worktree": str(self.repo)}))
        event_path = folder / "events.jsonl"
        event_path.write_text('{"type":"start"}\n')
        original_stat = Path.stat
        event_stats = 0

        def disappearing_stat(path, *args, **kwargs):
            nonlocal event_stats
            if path == event_path:
                event_stats += 1
                if event_stats > 1:
                    raise FileNotFoundError(str(path))
            return original_stat(path, *args, **kwargs)

        with patch.object(Path, "stat", disappearing_stat):
            result = board.build_board()
        self.assertEqual(result["projects"][0]["runs"][0]["state"], "no_result")

    def test_text_time_newlines_and_scheduled_deploy(self):
        now = datetime.now().astimezone()
        from datetime import timedelta
        old = now - timedelta(days=1)
        item = {"name": "line\nbreak", "worktrees": {"count": 0}, "sessions": [
            {"name": "hello\nworld", "session_id": "12345678", "status": "busy",
             "status_since": now.isoformat(), "running_tool": None,
             "last_assistant": {"text": "a\nb"}, "context_tokens": None}],
            "runs": [], "merges": [{"sha": "abc", "subject": "one\ntwo", "at": old.isoformat()}],
            "scheduled_deploy": {"last_line": "deploy\ncomplete"}}
        output = board.format_board({"generated_at": now.isoformat(), "projects": [item],
                                     "needs_owner": [], "errors": []})
        self.assertIn("hello world", output)
        self.assertIn("最近回覆：a b", output)
        self.assertIn("最近一次排程部署：deploy complete", output)
        self.assertIn(now.strftime("%H:%M"), output)
        self.assertIn(old.strftime("%m-%d %H:%M"), output)
        self.assertIn("剛剛", output)
        self.assertNotIn("正式環境", output)
        long_text = "a" * 199 + "\nlast"
        item["sessions"][0]["last_assistant"]["text"] = long_text
        output = board.format_board({"generated_at": now.isoformat(), "projects": [item],
                                     "needs_owner": [], "errors": []})
        self.assertIn("最近回覆：" + "a" * 199 + " ", output)
        self.assertNotIn("last", output)

    def test_scheduled_deploy_json_field(self):
        (self.claude / "projects.json").write_text(json.dumps({"ChimesERP": {"repo": str(self.repo)}}))
        self.write_session("12345678-aaaa-4bbb-8ccc-123456789abc")
        log = self.home / "deploy.log"
        log.write_text("scheduled deploy complete\n")
        with patch.dict(os.environ, {"LIVE_CHIMESERP_DEPLOY_LOG": str(log)}):
            result = board.build_board()
        project = result["projects"][0]
        self.assertEqual(project["scheduled_deploy"]["last_line"], "scheduled deploy complete")
        self.assertNotIn("production", project)
        log.write_text("token=private-value\n")
        with patch.dict(os.environ, {"LIVE_CHIMESERP_DEPLOY_LOG": str(log)}):
            masked = board.build_board()
        self.assertEqual(masked["projects"][0]["scheduled_deploy"]["last_line"], "token=***")

    def test_mask_only_free_text_and_preserve_names(self):
        name = "codex-1030-ui-pill-controls-with-long-ticket-name"
        (self.claude / "projects.json").write_text(json.dumps({name: {"repo": str(self.repo)}}))
        sid = "12345678-aaaa-4bbb-8ccc-123456789abc"
        secret = "sk-" + "a" * 16
        content = {"timestamp": datetime.now(timezone.utc).isoformat(),
                   "message": {"role": "assistant", "content": [
                       {"type": "text", "text": f"secret={secret} slug={name}"},
                       {"type": "tool_use", "id": "one", "name": "Bash",
                        "input": {"command": f"echo token=abc {secret} {'b' * 32} {name}"}}]}}
        self.write_session(sid, content=content)
        session_path = self.sessions / f"{os.getpid()}.json"
        session_row = json.loads(session_path.read_text())
        session_row["name"] = name
        session_path.write_text(json.dumps(session_row))
        run_folder = self.runs / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-codex-{name}"
        run_folder.mkdir()
        (run_folder / "run.json").write_text(json.dumps({"worktree": str(self.repo)}))
        result = board.build_board()
        project = result["projects"][0]
        self.assertEqual(project["name"], name)
        self.assertEqual(project["repo"], str(self.repo.resolve()))
        session = project["sessions"][0]
        self.assertEqual(session["name"], name)
        self.assertEqual(project["runs"][0]["ticket"], name)
        self.assertIn(f"slug={name}", session["last_assistant"]["text"])
        self.assertIn("token=***", session["running_tool"]["detail"])
        self.assertNotIn(secret, session["running_tool"]["detail"])
        self.assertNotIn("b" * 32, session["running_tool"]["detail"])
        self.assertEqual(board.mask("id=12345678-aaaa-4bbb-8ccc-123456789abc"),
                         "id=12345678-aaaa-4bbb-8ccc-123456789abc")
        self.assertEqual(board.mask("Bearer abc123"), "Bearer ***")
        self.assertEqual(board.mask("ghp_" + "c" * 16), "***")
        self.assertEqual(board.mask("/path/" + "d" * 32), "/path/***")

    def test_mask_hides_the_value_after_a_scheme_a_prefix_or_quotes(self):
        for text in ("TOKEN: Bearer demoValue", "token=Bearer demoValue", "Authorization: Bearer demoValue",
                     "Authorization: Basic demoValue", "TOKEN Bearer demoValue", "secret: token: demoValue",
                     "bearer: demoValue", "GITHUB_TOKEN=demoValue", "client_secret: demoValue", "api-key: demoValue",
                     '{"token": "demoValue"}', "{'access_token': 'demoValue'}", 'password: "x demoValue y"',
                     '"Authorization": "Bearer demoValue"', "curl -H 'Authorization: Bearer demoValue'",
                     "token:Bearer:demoValue", "Bearer\tdemoValue",
                     'password: "secret phrase demoValue"', "token='bearer of demoValue'", 'password: "cut demoValue',
                     r'{\"token\": \"a demoValue\"}', r'password: "a \" demoValue"', 'Bearer "a demoValue"',
                     "secret API_KEY: demoValue", 'secret key: "a demoValue"', "secret key: Bearer demoValue",
                     '{"token": {"value": "a demoValue"}}', "secret: demoValue:",
                     '{"token": { "value": "a demoValue" }}', '{"token": [ "demoValue" ]}',
                     '{"token": {"a": "x", "b": ["y", "demoValue"]}, "c": 1}', '{\n "token": {\n  "v": "demoValue"\n }\n}',
                     '{"token": {"a": "} x", "b": "demoValue"', "token: {don't, demoValue}"):
            with self.subTest(text=text):
                self.assertNotIn("demoValue", board.mask(text))
                self.assertIn("***", board.mask(text))
        self.assertEqual(board.mask('{"token": ["x"], "user": "bob"}'), '{"token": ***, "user": "bob"}')
        for text in ("used_tokens: 512", "tokenizer: fast", "bearer", "TOKEN:", "/tokens page", "secretary: Ann"):
            with self.subTest(text=text):
                self.assertEqual(board.mask(text), text)

    def test_transcript_blob_uses_next_timestamp_for_tool_and_reply(self):
        sid = "12345678-aaaa-4bbb-8ccc-123456789abc"
        self.write_session(sid)
        folder = self.transcripts / str(self.repo).replace("/", "-").replace(".", "-")
        folder.mkdir()
        at = datetime.now(timezone.utc).isoformat()
        rows = [
            {"type": "api-request-blob", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "正在處理"},
                {"type": "tool_use", "id": "one", "name": "Bash", "input": {"command": "pwd"}}]}},
            {"type": "api-request", "timestamp": at},
        ]
        (folder / f"{sid}.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
        session = board.build_board()["projects"][0]["sessions"][0]
        self.assertEqual(session["running_tool"]["started_at"], at)
        self.assertEqual(session["last_assistant"]["at"], at)
        self.assertEqual(session["last_action_at"], at)
        previous = datetime.fromtimestamp(time.time() - 60, timezone.utc).isoformat()
        rows = [{"timestamp": previous, "type": "api-request"}, rows[0]]
        (folder / f"{sid}.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
        session = board.build_board()["projects"][0]["sessions"][0]
        self.assertEqual(session["running_tool"]["started_at"], previous)
        self.assertEqual(session["last_assistant"]["at"], previous)

    def test_inactive_registry_paths_do_not_create_errors_or_git_reads(self):
        missing = self.home / "missing"
        nongit = self.home / "nongit"
        nongit.mkdir()
        (self.claude / "projects.json").write_text(json.dumps({
            "專案": {"repo": str(self.repo)}, "missing": {"repo": str(missing)},
            "nongit": {"repo": str(nongit)}}))
        self.write_session("12345678-aaaa-4bbb-8ccc-123456789abc")
        result = board.build_board()
        self.assertEqual([p["name"] for p in result["projects"]], ["專案"])
        self.assertFalse(any(e["path"] in (str(missing), str(nongit)) for e in result["errors"]))
        self.git_mock.assert_called_once()

    def test_text_limits_runs_and_merges(self):
        now = datetime.now(timezone.utc)
        runs = [{"ticket": f"done-{i}", "state": "done", "started_at":
                 datetime.fromtimestamp(now.timestamp() - i * 60, timezone.utc).isoformat(),
                 "last_event_type": None, "last_event_at": None} for i in range(12)]
        runs.reverse()
        runs += [{"ticket": f"active-{state}", "state": state,
                  "started_at": now.isoformat(), "last_event_type": None,
                  "last_event_at": None} for state in ("running", "failed", "no_result")]
        item = {"name": "專案", "worktrees": {"count": 0}, "sessions": [],
                "runs": runs, "merges": [{"sha": str(i), "subject": "merge", "at": now.isoformat()}
                                          for i in range(8)], "scheduled_deploy": None}
        output = board.format_board({"generated_at": now.isoformat(), "projects": [item],
                                     "needs_owner": [], "errors": []})
        self.assertEqual(output.count("執行任務："), 8)
        self.assertLess(output.index("active-running"), output.index("done-0"))
        self.assertLess(output.index("active-failed"), output.index("done-0"))
        self.assertLess(output.index("active-no_result"), output.index("done-0"))
        self.assertIn("另有 7 個已完成", output)
        self.assertLess(output.index("done-0"), output.index("done-4"))
        self.assertEqual(output.count("合併紀錄："), 5)


if __name__ == "__main__":
    unittest.main()
