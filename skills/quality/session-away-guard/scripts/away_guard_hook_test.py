"""Tests for away-guard-hook.sh. They run gstack's real destructive-command check."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent / "away-guard-hook.sh"
GUARD = Path.home() / ".claude/skills/gstack/hosts/claude/hooks/destructive-guard-hook"
ASKS = "git checkout -- README.md"
DENIES = "rm -rf " + "/"


@unittest.skipUnless(GUARD.exists(), "gstack destructive guard not installed")
class AwayGuardHookTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "away-guard.log"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run(self, command: str, idle: int, **env: str) -> dict:
        base = {k: v for k, v in os.environ.items()
                if not k.startswith(("GSTACK_", "CONDUCTOR_", "SK_AWAY")) and k not in ("CI", "OPENCLAW_SESSION")}
        base.update(CLAUDE_CODE_ENTRYPOINT="cli", SK_AWAY_GUARD_LOG=str(self.log),
                    SK_AWAY_GUARD_TEST_IDLE_SECONDS=str(idle), **env)
        payload = {"session_id": "abcdef1234567890", "cwd": self.tmp.name,
                   "hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": command}}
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

    def test_log_masks_secrets(self) -> None:
        self._run(ASKS + " && echo token=hunter2 && echo " + "a" * 40, idle=25 * 60)
        line = self._log()[0]
        self.assertIn("token=***", line)
        self.assertNotIn("hunter2", line)
        self.assertNotIn("a" * 40, line)


if __name__ == "__main__":
    unittest.main()
