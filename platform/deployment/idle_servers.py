"""Stop the dev servers that are done or idle.

The owner (2026-11-28), after four review and console servers held about 15 GB
for 7 to 10 days: 「如果完成或是沒在動就要自動關閉」, and this is rivendell's
job. `sk maintain` runs this every night with --stop; `sk check servers`
without --stop is a dry run.

A dev server is a listening node / next-server / vite / uvicorn / python
process whose working folder is under ~/Code or ~/Work (SK_SERVER_ROOTS
overrides). Not touched:
    - a process that launchd runs (it or an ancestor has a LaunchAgent PID),
      for example the dashboard, the CRM front end and the Yellow-Chick API
    - a server with an inbound connection now (somebody uses it)

Stopped:
    done    its folder is gone (a removed worktree)
    idle    it has run for HOURS or more, and its git checkout has had no
            commit and no changed file (git status) in the last HOURS
A folder that is not in git is reported as 未判讀 and is not stopped.

Stopping sends TERM to the server's process group when every process in the
group is a dev tool (so `npm exec next dev` goes with its next-server), else
to the server and its child processes. KILL follows after GRACE_S seconds.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from port_registry import _lsof, listeners  # noqa: E402

HOURS = 24
GRACE_S = 6
SERVER_COMMANDS = ("node", "next-server", "vite", "uvicorn", "python", "Python", "bun", "deno")
# Commands that may share a process group with a server and go down with it.
GROUP_OK = SERVER_COMMANDS + ("npm", "npx", "pnpm", "yarn", "esbuild", "sh", "bash", "zsh", "uv")


@dataclass
class Proc:
    pid: int
    ppid: int
    pgid: int
    age_s: int
    comm: str


@dataclass
class Server:
    pid: int
    ports: list[int]
    cwd: str | None
    comm: str
    age_s: int


@dataclass
class Decision:
    pid: int
    ports: list[int]
    folder: str
    comm: str
    action: str                 # "stop" | "keep" | "skip" | "unknown"
    reason: str = ""
    last_activity: str = ""     # YYYY-MM-DD HH:MM
    idle_hours: int | None = None
    age_hours: int = 0
    pids: list[int] = field(default_factory=list)   # what --stop signals
    group: int | None = None


def roots() -> list[str]:
    raw = os.environ.get("SK_SERVER_ROOTS", "~/Code:~/Work")
    return [os.path.realpath(os.path.expanduser(r)) for r in raw.split(":") if r]


def _under(path: str, prefixes: list[str]) -> bool:
    return any(path == p or path.startswith(p + "/") for p in prefixes)


def parse_etime(value: str) -> int:
    """ps etime `[[DD-]HH:]MM:SS` in seconds."""
    days, _, rest = value.strip().rpartition("-")
    parts = [int(x) for x in rest.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    h, m, s = parts
    return (int(days) if days else 0) * 86400 + h * 3600 + m * 60 + s


def ps_table() -> dict[int, Proc]:
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,pgid=,etime=,comm="],
                         capture_output=True, text=True, timeout=10).stdout
    table = {}
    for line in out.splitlines():
        cols = line.split(None, 4)
        if len(cols) == 5 and cols[0].isdigit():
            table[int(cols[0])] = Proc(int(cols[0]), int(cols[1]), int(cols[2]),
                                       parse_etime(cols[3]), os.path.basename(cols[4]))
    return table


def launchd_pids() -> set[int]:
    """PIDs of LaunchAgents and daemons; GUI apps (application.*) do not count."""
    out = subprocess.run(["launchctl", "list"], capture_output=True, text=True, timeout=10).stdout
    pids = set()
    for line in out.splitlines()[1:]:
        cols = line.split("\t")
        if len(cols) == 3 and cols[0].isdigit() and not cols[2].startswith("application."):
            pids.add(int(cols[0]))
    return pids


def managed(pid: int, procs: dict[int, Proc], lpids: set[int]) -> bool:
    seen = set()
    while pid > 1 and pid in procs and pid not in seen:
        if pid in lpids:
            return True
        seen.add(pid)
        pid = procs[pid].ppid
    return False


def is_server_command(comm: str) -> bool:
    return any(comm == c or comm.startswith(c) for c in SERVER_COMMANDS)


def servers(procs: dict[int, Proc]) -> tuple[list[Server], str | None]:
    occ, err = listeners()
    if err:
        return [], err
    by_pid: dict[int, Server] = {}
    for port, o in occ.items():
        if not o.pid.isdigit():
            continue
        pid = int(o.pid)
        p = procs.get(pid)
        if p is None or not is_server_command(p.comm):
            continue
        s = by_pid.setdefault(pid, Server(pid, [], o.cwd, p.comm, p.age_s))
        s.ports.append(port)
    for s in by_pid.values():
        s.ports.sort()
    return sorted(by_pid.values(), key=lambda s: s.ports), None


def established() -> list[tuple[int, str, str]]:
    """Every established TCP socket as (pid, local, remote)."""
    lsof = _lsof()
    if not lsof:
        return []
    out = subprocess.run([lsof, "-nP", "-iTCP", "-sTCP:ESTABLISHED", "-Fpn"],
                         capture_output=True, text=True, timeout=10).stdout
    socks, pid = [], 0
    for ln in out.splitlines():
        if ln.startswith("p"):
            pid = int(ln[1:])
        elif ln.startswith("n") and "->" in ln:
            local, remote = ln[1:].split("->", 1)
            socks.append((pid, local, remote))
    return socks


def cwds(pids: set[int]) -> dict[int, str]:
    lsof = _lsof()
    if not lsof or not pids:
        return {}
    out = subprocess.run([lsof, "-a", "-d", "cwd", "-Fpn", "-p", ",".join(map(str, sorted(pids)))],
                         capture_output=True, text=True, timeout=10).stdout
    found, pid = {}, 0
    for ln in out.splitlines():
        if ln.startswith("p"):
            pid = int(ln[1:])
        elif ln.startswith("n") and pid:
            found[pid] = os.path.realpath(ln[1:])
    return found


def inbound_counts(servers_: list[Server], socks: list[tuple[int, str, str]] | None = None,
                   peer_cwd: Callable[[set[int]], dict[int, str]] = cwds,
                   root_of: Callable[[str], str] | None = None) -> dict[int, int]:
    """{pid: inbound connections from outside the server's own checkout}.

    A worker or front end of the same checkout that polls its own API is not a
    user (TWstock_invest preview-main: engine.worker held 5 connections to 8040
    for 12 days). A connection from another folder, a browser, or another
    machine counts.
    """
    socks = established() if socks is None else socks
    root_of = root_of or (lambda folder: folder_activity(folder)[0] or folder)
    ports = {s.pid: set(s.ports) for s in servers_}
    owner = {(local, remote): pid for pid, local, remote in socks}
    links: list[tuple[int, int | None]] = []
    for pid, local, remote in socks:
        m = re.search(r":(\d+)$", local)
        if m and int(m.group(1)) in ports.get(pid, set()):
            links.append((pid, owner.get((remote, local))))
    peers = {p for _, p in links if p is not None}
    folders = peer_cwd(peers | set(ports))
    roots: dict[int, str] = {}
    counts: dict[int, int] = {}
    for pid, peer in links:
        if peer is not None and peer in folders and pid in folders:
            if pid not in roots:
                roots[pid] = root_of(folders[pid])
            if _under(folders[peer], [roots[pid]]):
                continue
        counts[pid] = counts.get(pid, 0) + 1
    return counts


def folder_activity(folder: str) -> tuple[str | None, datetime | None]:
    """(git checkout, newest of its HEAD commit and its changed files) or (None, None)."""
    top = subprocess.run(["git", "-C", folder, "rev-parse", "--show-toplevel"],
                         capture_output=True, text=True, timeout=10)
    if top.returncode != 0 or not top.stdout.strip():
        return None, None
    root = top.stdout.strip()
    stamps = []
    log = subprocess.run(["git", "-C", root, "log", "-1", "--format=%ct", "HEAD"],
                         capture_output=True, text=True, timeout=10).stdout.strip()
    if log.isdigit():
        stamps.append(int(log))
    status = subprocess.run(["git", "-C", root, "status", "--porcelain", "-z"],
                            capture_output=True, text=True, timeout=30).stdout
    for entry in status.split("\0"):
        if len(entry) > 3:
            try:
                stamps.append(int(os.stat(os.path.join(root, entry[3:])).st_mtime))
            except OSError:
                pass
    return root, (datetime.fromtimestamp(max(stamps), tz=timezone.utc) if stamps else None)


def kill_plan(pid: int, procs: dict[int, Proc]) -> tuple[int | None, list[int]]:
    """(process group to signal, or None; the PIDs that go down)."""
    me = procs[pid]
    members = [p for p in procs.values() if p.pgid == me.pgid]
    if me.pgid > 1 and all(any(p.comm == c or p.comm.startswith(c) for c in GROUP_OK)
                           for p in members):
        return me.pgid, sorted(p.pid for p in members)
    tree, todo = [], [pid]
    while todo:
        cur = todo.pop()
        tree.append(cur)
        todo.extend(p.pid for p in procs.values() if p.ppid == cur)
    return None, sorted(tree)


def classify(servers_: list[Server], procs: dict[int, Proc], lpids: set[int],
             inbound: dict[int, int], now: datetime, hours: int = HOURS,
             activity_of: Callable[[str], tuple[str | None, datetime | None]] = folder_activity,
             scope: list[str] | None = None) -> list[Decision]:
    scope = roots() if scope is None else scope
    out = []
    for s in servers_:
        cwd = os.path.realpath(s.cwd) if s.cwd else ""
        if not cwd or not _under(cwd, scope):
            continue
        d = Decision(s.pid, s.ports, cwd, s.comm, "keep", age_hours=s.age_s // 3600)
        if managed(s.pid, procs, lpids):
            d.action, d.reason = "skip", "launchd 常駐服務"
        elif inbound.get(s.pid):
            d.reason = f"有 {inbound[s.pid]} 個連線在用"
        elif not os.path.isdir(cwd):
            d.action, d.reason = "stop", "資料夾已刪除（完成）"
        else:
            root, last = activity_of(cwd)
            if root is None:
                d.action, d.reason = "unknown", "不在 git 裡，無法判斷有沒有在動"
            else:
                d.folder = root
                if last:
                    d.last_activity = last.astimezone().strftime("%Y-%m-%d %H:%M")
                    d.idle_hours = int((now - last).total_seconds() // 3600)
                if s.age_s < hours * 3600:
                    d.reason = f"啟動不到 {hours} 小時"
                elif last and now - last < timedelta(hours=hours):
                    d.reason = f"{hours} 小時內有改動"
                else:
                    d.action, d.reason = "stop", f"跑了 {d.age_hours} 小時，{hours} 小時內沒有改動"
        if d.action == "stop":
            d.group, d.pids = kill_plan(s.pid, procs)
        out.append(d)
    order = {"stop": 0, "unknown": 1, "keep": 2, "skip": 3}
    return sorted(out, key=lambda d: (order[d.action], d.folder, d.ports))


def stop(decisions: list[Decision]) -> list[int]:
    """Signal each stop decision; return the server PIDs still alive after KILL."""
    targets = [d for d in decisions if d.action == "stop"]
    for d in targets:
        for sig_target in ([-d.group] if d.group else d.pids):
            try:
                if sig_target < 0:
                    os.killpg(-sig_target, signal.SIGTERM)
                else:
                    os.kill(sig_target, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
    deadline = time.time() + GRACE_S
    alive = lambda p: subprocess.run(["kill", "-0", str(p)], capture_output=True).returncode == 0  # noqa: E731
    while time.time() < deadline and any(alive(d.pid) for d in targets):
        time.sleep(0.5)
    for d in targets:
        for p in d.pids:
            if alive(p):
                try:
                    os.kill(p, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
    time.sleep(0.5)
    return [d.pid for d in targets if alive(d.pid)]


LABEL = {"stop": "停止", "keep": "保留", "skip": "略過", "unknown": "未判讀"}


def render(decisions: list[Decision]) -> str:
    home = os.path.expanduser("~")
    lines = []
    for d in decisions:
        ports = ",".join(map(str, d.ports))
        folder = d.folder.replace(home, "~", 1)
        lines.append(f"  {LABEL[d.action]:<4} {ports:<11} {d.comm[:12]:<12} {folder}")
        detail = d.reason
        if d.last_activity:
            detail += f"；最後改動 {d.last_activity}"
        lines.append(f"       {'':<11} {detail}")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    do_stop = "--stop" in argv
    hours = int(argv[argv.index("--hours") + 1]) if "--hours" in argv else HOURS
    procs = ps_table()
    found, err = servers(procs)
    if err:
        print(f"  (讀不到連接埠：{err} —— 略過)")
        return 0
    decisions = classify(found, procs, launchd_pids(), inbound_counts(found),
                         datetime.now(timezone.utc), hours)
    to_stop = [d for d in decisions if d.action == "stop"]
    still = stop(decisions) if do_stop and to_stop else []
    if "--json" in argv:
        print(json.dumps({"hours": hours, "stop": do_stop, "still_running": still,
                          "servers": [asdict(d) for d in decisions]}, ensure_ascii=False, indent=2))
        return 1 if still else 0
    print(render(decisions) if decisions else "  沒有開發伺服器")
    if not to_stop:
        print(f"\n  沒有要停的伺服器（規則：跑超過 {hours} 小時且 {hours} 小時內沒有改動，或資料夾已刪除）")
    elif do_stop:
        print(f"\n  已停止 {len(to_stop) - len(still)} 個伺服器")
        if still:
            print(f"  停不掉：{' '.join(map(str, still))}")
    else:
        print(f"\n  試跑：會停 {len(to_stop)} 個。加 --stop 才會真的停")
    return 1 if still else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
