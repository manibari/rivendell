"""Tests for away-guard-hook.sh. They run gstack's real destructive-command check."""
import datetime
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent / "away-guard-hook.sh"
GUARD = Path.home() / ".claude/skills/gstack/hosts/claude/hooks/destructive-guard-hook"
ASKS = "rm -rf olddata"
DENIES = "rm -rf " + "/"
FORCE_PUSH = "git push --force origin feature-x"
# 2026-12-05 10:14: the ChimesERP dispatcher session waited 38.5 h on an ask for this command.
SCAN_1205 = ("Q=~/.local/state/chimeserp-qa/qa24; O=$Q/scan-2001r2; rm -rf $O; mkdir -p $O; "
             "wc -l < $Q/probes/routes-all.txt; cd $Q/probes && QA_BASE=http://127.0.0.1:3113 timeout 2400 "
             "node ui-rules-scan.cjs admin 1440 light routes-all.txt $O > $O/scan.log 2>&1; "
             'echo "scan rc=$?"; tail -3 $O/scan.log')


def transcript_entry(minutes_ago: float, kind: str = "human") -> str:
    when = datetime.datetime.fromtimestamp(time.time() - minutes_ago * 60, datetime.timezone.utc)
    return json.dumps({"type": "user", "timestamp": when.isoformat().replace("+00:00", "Z"),
                       "origin": {"kind": kind}, "message": {"role": "user", "content": "x"}})


@unittest.skipUnless(GUARD.exists(), "gstack destructive guard not installed")
class AwayGuardHookTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "away-guard.log"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _transcript(self, owner_minutes_ago: float) -> str:
        path = Path(self.tmp.name) / "session.jsonl"
        path.write_text(transcript_entry(owner_minutes_ago) + "\n"
                        + transcript_entry(0.5, kind="task-notification") + "\n")
        return str(path)

    def _run(self, command: str, idle: int, owner: float | None = None, **env: str) -> dict:
        base = {k: v for k, v in os.environ.items()
                if not k.startswith(("GSTACK_", "CONDUCTOR_", "SK_AWAY")) and k not in ("CI", "OPENCLAW_SESSION")}
        base.update(CLAUDE_CODE_ENTRYPOINT="cli", SK_AWAY_GUARD_LOG=str(self.log),
                    SK_AWAY_GUARD_TEST_IDLE_SECONDS=str(idle), **env)
        payload = {"session_id": "abcdef1234567890", "cwd": self.tmp.name,
                   "hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": command}}
        if owner is not None:
            payload["transcript_path"] = self._transcript(owner)
        res = subprocess.run([str(HOOK)], input=json.dumps(payload), capture_output=True,
                             text=True, env=base, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout) if res.stdout.strip() else {}

    def _decision(self, out: dict) -> str:
        return (out.get("hookSpecificOutput") or {}).get("permissionDecision", "")

    def _log(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_someone_at_the_mac_gets_the_ask(self) -> None:
        out = self._run(ASKS, idle=60)
        self.assertEqual(self._decision(out), "ask")
        reason = out["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("session-away-guard", reason)
        self.assertNotIn("gstack-config set destructive_guard off", reason)
        self.assertEqual(self._log(), [])

    def test_away_turns_the_ask_into_a_warning_and_logs_it(self) -> None:
        out = self._run(ASKS, idle=25 * 60)
        self.assertEqual(self._decision(out), "")
        self.assertIn("25 分鐘", out["systemMessage"])
        lines = self._log()
        self.assertEqual(len(lines), 1)
        self.assertIn("away 25m", lines[0])
        self.assertIn("abcdef12", lines[0])
        self.assertIn(ASKS, lines[0])

    def test_deny_stays_a_deny_when_away(self) -> None:
        self.assertEqual(self._decision(self._run(DENIES, idle=60)), "deny")
        self.assertEqual(self._decision(self._run(DENIES, idle=25 * 60)), "deny")
        self.assertEqual(self._log(), [])

    def test_safe_command_prints_nothing(self) -> None:
        self.assertEqual(self._run("ls -la", idle=25 * 60), {})

    def test_explicit_session_kind_is_kept(self) -> None:
        out = self._run(ASKS, idle=25 * 60, GSTACK_SESSION_KIND="interactive")
        self.assertEqual(self._decision(out), "ask")

    def test_threshold_comes_from_sk_away_minutes(self) -> None:
        self.assertEqual(self._decision(self._run(ASKS, idle=6 * 60, SK_AWAY_MINUTES="5")), "")
        self.assertEqual(self._decision(self._run(ASKS, idle=6 * 60)), "ask")

    def test_no_owner_message_in_this_session_means_nobody_watches(self) -> None:
        out = self._run(ASKS, idle=60, owner=45)
        self.assertEqual(self._decision(out), "")
        self.assertIn("45 分鐘沒有你打的訊息", out["systemMessage"])
        self.assertIn("\tunattended 45m\t", self._log()[0])

    def test_owner_message_in_this_session_keeps_the_ask(self) -> None:
        self.assertEqual(self._decision(self._run(ASKS, idle=60, owner=3)), "ask")
        self.assertEqual(self._decision(self._run(FORCE_PUSH, idle=60, owner=3)), "ask")
        self.assertEqual(self._log(), [])

    def test_no_mac_input_counts_also_with_a_recent_message(self) -> None:
        out = self._run(ASKS, idle=25 * 60, owner=3)
        self.assertEqual(self._decision(out), "")
        self.assertIn("\taway 25m\t", self._log()[0])

    def test_dangerous_kind_gets_a_deny_when_nobody_watches(self) -> None:
        for kwargs, label in (({"idle": 25 * 60}, "away 25m"), ({"idle": 60, "owner": 45}, "unattended 45m")):
            out = self._run(FORCE_PUSH, **kwargs)
            self.assertEqual(self._decision(out), "deny")
            reason = out["hookSpecificOutput"]["permissionDecisionReason"]
            self.assertIn("nobody watches this session", reason)
            self.assertIn(f"deny force-push ({label})", self._log()[-1])

    def test_delete_of_temp_outputs_does_not_ask(self) -> None:
        out = self._run(SCAN_1205, idle=60, owner=1)
        self.assertEqual(self._decision(out), "")
        self.assertIn("暫存輸出", out["systemMessage"])
        self.assertIn("~/.local/state/chimeserp-qa/qa24", out["systemMessage"])
        self.assertIn("\tcleanup\t", self._log()[0])

    def test_rivendell_state_and_whole_app_state_still_ask(self) -> None:
        self.assertEqual(self._decision(self._run("rm -rf ~/.local/state/sk/code-runs", idle=60, owner=1)), "ask")
        self.assertEqual(self._decision(self._run("rm -rf ~/.local/state/chimeserp-qa", idle=60, owner=1)), "ask")

    def test_log_masks_secrets(self) -> None:
        self._run(ASKS + " && echo token=hunter2 && echo " + "a" * 40, idle=25 * 60)
        line = self._log()[0]
        self.assertIn("token=***", line)
        self.assertNotIn("hunter2", line)
        self.assertNotIn("a" * 40, line)


if __name__ == "__main__":
    unittest.main()
