"""How long ago did the owner type a message in this session?

Owner 2026-12-07 (「好，照這三點改」, after 「我手機不一定收得到啊」): on 12-05 at 10:14 the
ChimesERP dispatcher session stopped on an ask and waited 38.5 h. The owner was at the Mac in
another window, so the keyboard-and-mouse rule said that someone was there. But nobody had
typed in that session since 03:27.

Usage: AWAY_PAYLOAD=<hook payload JSON> python3 presence.py <minutes>
Prints the whole minutes since the owner's last message in this session, or "none" when the
transcript has no owner message in the last <minutes> minutes. Exit 2 when the transcript
cannot be read: the hook then uses the keyboard-and-mouse rule only.

An owner message is a prompt with origin.kind "human": typed, a suggestion that the owner
accepted, or a message queued while the session worked (an attachment of type queued_command).
These are not owner messages: task notifications, messages from other sessions, the
usage-limit continuation, tool results, skill text, compact summaries. A slash command has no
origin, so it does not count either: a /loop wake-up must not look like the owner.
"""
from __future__ import annotations

import datetime
import json
import os
import sys
import time

BLOCK = 1 << 20
# Entries are written in order, but not always with the same clock. Read a bit past the window.
SLACK_SECONDS = 300


def transcript(payload: dict) -> str:
    """The session's transcript. A subagent's hook reads the transcript of its parent session."""
    path = str(payload.get("transcript_path") or "")
    parts = path.split(os.sep)
    if "subagents" in parts:  # <project>/<session>/subagents/agent-<id>.jsonl
        parent = os.sep.join(parts[: parts.index("subagents")]) + ".jsonl"
        if os.path.isfile(parent):
            return parent
    return path


def lines_backward(path: str):
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        pos, rest = f.tell(), b""
        while pos > 0:
            step = min(BLOCK, pos)
            pos -= step
            f.seek(pos)
            lines = (f.read(step) + rest).split(b"\n")
            rest = lines[0]
            for line in reversed(lines[1:]):
                if line.strip():
                    yield line
        if rest.strip():
            yield rest


def stamp(entry: dict) -> float | None:
    value = entry.get("timestamp")
    if not isinstance(value, str):
        return None
    try:
        return datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def owner_message(entry: dict) -> bool:
    if entry.get("type") == "user":
        return not entry.get("isMeta") and (entry.get("origin") or {}).get("kind") == "human"
    if entry.get("type") == "attachment":
        att = entry.get("attachment") or {}
        return att.get("type") == "queued_command" and (att.get("origin") or {}).get("kind") == "human"
    return False


def owner_age(path: str, now: float, window_seconds: float) -> float | None:
    """Seconds since the owner's last message; None when there is none in the window."""
    for raw in lines_backward(path):
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        when = stamp(entry)
        if when is None or when > now + 60:  # an entry after "now" exists only in a replay of the past
            continue
        if owner_message(entry):
            return max(0.0, now - when)
        if now - when > window_seconds + SLACK_SECONDS:
            return None
    return None


def main(argv: list[str]) -> int:
    try:
        minutes = int(argv[1]) if len(argv) > 1 else 20
        payload = json.loads(os.environ.get("AWAY_PAYLOAD") or "{}")
        path = transcript(payload)
        if not path or not os.path.isfile(path):
            return 2
        now = float(os.environ.get("SK_AWAY_GUARD_TEST_NOW") or time.time())
        age = owner_age(path, now, minutes * 60)
    except Exception:  # noqa: BLE001 - any failure means "use the keyboard-and-mouse rule"
        return 2
    print("none" if age is None else int(age // 60))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
