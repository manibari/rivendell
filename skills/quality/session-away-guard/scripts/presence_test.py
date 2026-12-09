"""Tests for presence.py: the minutes since the owner's last message in this session."""
import datetime
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import presence  # noqa: E402

NOW = time.time()


def at(minutes_ago: float) -> str:
    when = datetime.datetime.fromtimestamp(NOW - minutes_ago * 60, datetime.timezone.utc)
    return when.isoformat().replace("+00:00", "Z")


def human(minutes_ago: float, text: str = "跑") -> dict:
    return {"type": "user", "timestamp": at(minutes_ago), "origin": {"kind": "human"},
            "promptSource": "typed", "message": {"role": "user", "content": text}}


def queued(minutes_ago: float, kind: str = "human") -> dict:
    return {"type": "attachment", "timestamp": at(minutes_ago),
            "attachment": {"type": "queued_command", "prompt": "x", "origin": {"kind": kind}}}


def noise(minutes_ago: float) -> list[dict]:
    """Entries that are not owner messages."""
    return [
        {"type": "user", "timestamp": at(minutes_ago), "origin": {"kind": "task-notification"},
         "message": {"role": "user", "content": "<task-notification>done</task-notification>"}},
        {"type": "user", "timestamp": at(minutes_ago), "isMeta": True, "origin": {"kind": "peer"},
         "message": {"role": "user", "content": "Another Claude session sent a message"}},
        {"type": "user", "timestamp": at(minutes_ago), "isMeta": True, "origin": {"kind": "auto-continuation"},
         "message": {"role": "user", "content": "Your usage limit has reset."}},
        {"type": "user", "timestamp": at(minutes_ago), "toolUseResult": {},
         "message": {"role": "user", "content": [{"type": "tool_result", "content": '"kind":"human"'}]}},
        {"type": "user", "timestamp": at(minutes_ago),
         "message": {"role": "user", "content": "<command-name>/loop</command-name>"}},
        queued(minutes_ago, kind="task-notification"),
        {"type": "assistant", "timestamp": at(minutes_ago), "message": {"role": "assistant", "content": "ok"}},
        {"type": "custom-title", "customTitle": "chimesERP"},
    ]


class PresenceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "session.jsonl")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write(self, entries: list[dict], path: str | None = None) -> str:
        path = path or self.path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        return path

    def age(self, entries: list[dict]) -> float | None:
        return presence.owner_age(self.write(entries), NOW, 20 * 60)

    def test_recent_typed_message(self) -> None:
        self.assertAlmostEqual(self.age([human(30), human(5)] + noise(1)), 300, delta=2)

    def test_queued_message_counts(self) -> None:
        self.assertAlmostEqual(self.age([human(60), queued(3)] + noise(1)), 180, delta=2)

    def test_automatic_messages_do_not_count(self) -> None:
        # 12-05: the last owner message was 6 h 47 min before the ask; notifications came after it.
        self.assertIsNone(self.age([human(407)] + noise(30) + noise(10) + noise(1)))

    def test_message_just_past_the_window_gives_its_age(self) -> None:
        self.assertAlmostEqual(self.age([human(22)] + noise(1)), 22 * 60, delta=2)

    def test_reading_stops_at_the_window(self) -> None:
        entries = [human(100)] + [e for m in range(90, 0, -1) for e in noise(m)]
        self.assertIsNone(self.age(entries))

    def test_large_transcript_reads_backward_in_blocks(self) -> None:
        big = {"type": "assistant", "timestamp": at(2), "message": {"content": "x" * (3 << 20)}}
        self.assertAlmostEqual(self.age([human(4), big, big]), 240, delta=2)

    def test_subagent_reads_the_parent_transcript(self) -> None:
        parent = self.write([human(2)], os.path.join(self.tmp.name, "abc.jsonl"))
        child = self.write(noise(1), os.path.join(self.tmp.name, "abc", "subagents", "agent-1.jsonl"))
        self.assertEqual(presence.transcript({"transcript_path": child}), parent)

    def run_cli(self, payload: dict) -> tuple[int, str]:
        env = {**os.environ, "AWAY_PAYLOAD": json.dumps(payload), "SK_AWAY_GUARD_TEST_NOW": str(NOW)}
        res = subprocess.run([sys.executable, str(HERE / "presence.py"), "20"], capture_output=True,
                             text=True, env=env, timeout=30)
        return res.returncode, res.stdout.strip()

    def test_cli(self) -> None:
        self.assertEqual(self.run_cli({"transcript_path": self.write([human(7.5)])}), (0, "7"))
        self.assertEqual(self.run_cli({"transcript_path": self.write([human(90.5)] + noise(1))}), (0, "90"))
        self.assertEqual(self.run_cli({"transcript_path": self.write([human(90)] + noise(40) + noise(1))}),
                         (0, "none"))
        self.assertEqual(self.run_cli({"transcript_path": os.path.join(self.tmp.name, "missing.jsonl")})[0], 2)
        self.assertEqual(self.run_cli({})[0], 2)


if __name__ == "__main__":
    unittest.main()
