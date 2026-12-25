"""Find a main session that stopped, and record which session owns merge and deploy."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "platform/monitoring"))

EXIT_ACTIVE, EXIT_STALLED, EXIT_UNKNOWN = 0, 10, 11
CPU_SAMPLE_SECONDS = 5.0
CPU_ACTIVE_SECONDS = 0.5


def seconds(value) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def find_session(board: dict, project: str, session: str):
    """Return (project row, session row, reason). Match the full name or an ID prefix."""
    row = next((p for p in board["projects"] if p["name"] == project), None)
    if row is None:
        return None, None, "project not on the live board"
    found = [s for s in row["sessions"]
             if s.get("name") == session or str(s.get("session_id") or "?").startswith(session)]
    if len(found) != 1:
        return row, None, f"{len(found)} live sessions match"
    return row, found[0], ""


def cpu_seconds(text: str) -> float:
    days, _, clock = text.rpartition("-")
    total = 0.0
    for part in clock.split(":"):
        total = total * 60 + float(part)
    return total + 86400 * int(days or 0)


def child_cpu(pid: int) -> dict[int, float]:
    """CPU seconds of each process that the session started."""
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,time="], capture_output=True, text=True, check=True).stdout
    children: dict[int, list[int]] = {}
    cpu: dict[int, float] = {}
    for line in out.splitlines():
        own, parent, used = line.split()
        children.setdefault(int(parent), []).append(int(own))
        cpu[int(own)] = cpu_seconds(used)
    found, queue = {}, list(children.get(pid, []))
    while queue:
        item = queue.pop()
        found[item] = cpu[item]
        queue.extend(children.get(item, []))
    return found


def children_work(pid, sample: float = CPU_SAMPLE_SECONDS) -> bool:
    """A long test run or build uses CPU. A hung call or a permission prompt does not."""
    if not isinstance(pid, int):
        return False
    before = child_cpu(pid)
    time.sleep(sample)
    after = child_cpu(pid)
    return sum(max(0.0, used - before.get(item, 0.0)) for item, used in after.items()) >= CPU_ACTIVE_SECONDS


def subagent_time(session_id: str, projects_dir: Path) -> float | None:
    times = [p.stat().st_mtime for p in projects_dir.glob(f"*/{session_id}*/subagents/**/*.jsonl")]
    return max(times, default=None)


def judge(board: dict, project: str, session: str, minutes: float, now: float,
          works=children_work, agent_time=lambda _sid: None) -> dict:
    row, item, reason = find_session(board, project, session)
    result = {"project": project, "session": session, "state": "unknown", "reason": reason}
    if item is None:
        return result
    times = [seconds(item.get("last_action_at")), agent_time(item["session_id"])]
    times += [seconds(r.get("last_event_at")) for r in row["runs"]
              if r["state"] == "running" and r.get("session_id") == item["session_id"]]
    known = [t for t in times if t is not None]
    if not known:
        return {**result, "reason": "no action time in the transcript"}
    idle = max(0, int((now - max(known)) // 60))
    tool = item.get("running_tool") or {}
    result.update(idle_minutes=idle, status=item.get("status"), session_id=item["session_id"],
                  pending_tool=tool.get("name"))
    if idle < minutes:
        return {**result, "state": "active", "reason": "recent action"}
    if works(item.get("pid")):
        return {**result, "state": "active", "reason": "a command of the session uses CPU"}
    if item.get("status") == "waiting":
        why = "waits for an answer or a permission"
    elif tool:
        why = "a tool call does not return"
    else:
        why = "idle"
    return {**result, "state": "stalled", "reason": why}


def owner_path(project: str) -> Path:
    if not project or "/" in project or project.startswith("."):
        raise SystemExit("invalid project name")
    root = Path(os.environ.get("SK_STALL_DIR", str(Path.home() / ".local/state/sk/main-owner")))
    return root / f"{project}.json"


def read_owner(project: str) -> dict | None:
    path = owner_path(project)
    return json.loads(path.read_text()) if path.exists() else None


def claim(project: str, session: str, expect: str, reason: str, now: float) -> dict:
    """Write the owner. Refuse when the recorded owner is not the expected one."""
    path = owner_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_suffix(".lock")
    try:
        os.close(os.open(lock, os.O_CREAT | os.O_EXCL))
    except FileExistsError:
        raise SystemExit(f"another claim runs now: {lock}")
    try:
        current = read_owner(project)
        if current and current["session"] != expect:
            raise SystemExit(f"refused: the owner is {current['session']}, not {expect}")
        record = {"project": project, "session": session, "previous": expect, "reason": reason,
                  "since": datetime.fromtimestamp(now).astimezone().isoformat(timespec="seconds")}
        with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as handle:
            json.dump(record, handle, ensure_ascii=False, indent=1)
        os.replace(handle.name, path)
        return record
    finally:
        lock.unlink()


def line(result: dict) -> str:
    idle = f", {result['idle_minutes']} min" if "idle_minutes" in result else ""
    tool = f", tool {result['pending_tool']}" if result.get("pending_tool") else ""
    return f"{result['state']}: {result['project']} / {result['session']}{idle} ({result['reason']}{tool})"


def current_state(args) -> dict:
    from live import build_board
    projects = Path(os.environ.get("LIVE_TRANSCRIPTS_DIR", str(Path.home() / ".claude/projects")))
    return judge(build_board(), args.project, args.session, args.minutes, time.time(),
                 agent_time=lambda sid: subagent_time(sid, projects))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="sk stall", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "watch"):
        sub = commands.add_parser(name)
        sub.add_argument("--project", required=True)
        sub.add_argument("--session", required=True, help="full session name, or the start of its ID")
        sub.add_argument("--minutes", type=float, default=30)
        if name == "watch":
            sub.add_argument("--every", type=float, default=10, help="minutes between checks")
        else:
            sub.add_argument("--json", action="store_true")
    sub = commands.add_parser("claim")
    sub.add_argument("--project", required=True)
    sub.add_argument("--session", required=True, help="the ID of the session that becomes the owner")
    sub.add_argument("--expect", required=True, help="the ID of the session that is the owner now")
    sub.add_argument("--reason", required=True)
    commands.add_parser("owner").add_argument("--project", required=True)
    args = parser.parse_args(argv)

    if args.command == "claim":
        print(json.dumps(claim(args.project, args.session, args.expect, args.reason, time.time()), ensure_ascii=False))
        return 0
    if args.command == "owner":
        record = read_owner(args.project)
        print(json.dumps(record, ensure_ascii=False) if record else "no owner recorded")
        return 0 if record else EXIT_UNKNOWN
    if args.command == "check":
        result = current_state(args)
        print(json.dumps(result, ensure_ascii=False) if args.json else line(result))
        return {"active": EXIT_ACTIVE, "stalled": EXIT_STALLED}.get(result["state"], EXIT_UNKNOWN)
    return watch(lambda: current_state(args), args.every * 60)


def watch(read, pause: float, sleep=time.sleep) -> int:
    """End at the first stalled check, or at the second unknown check in a row."""
    unknown = 0
    while True:
        try:
            result = read()
        except Exception as error:  # a failed check must not look like an active session
            result = {"project": "-", "session": "-", "state": "unknown",
                      "reason": f"check failed: {type(error).__name__}"}
        if result["state"] == "stalled":
            print(line(result), flush=True)
            return EXIT_STALLED
        unknown = unknown + 1 if result["state"] == "unknown" else 0
        if unknown == 2:
            print(line(result), flush=True)
            return EXIT_UNKNOWN
        sleep(pause)


if __name__ == "__main__":
    sys.exit(main())
