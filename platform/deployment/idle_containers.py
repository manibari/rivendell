"""Stop the docker containers of projects with no recent commit.

The owner (2026-11-27): this machine is a development machine, not a deployment
machine. Keep only the containers of projects in recent development
(「docker 只留近期有開發的」, 7 days, stop without asking). `sk maintain` runs
this every night with --stop; `sk check containers` without --stop is a dry run.

How a running container finds its project (first match wins):
    1. its docker compose working_dir label, when that folder still exists
    2. a ports.conf claim with OWNER docker:<container>; the project folder is
       the path OWNER of another claim of that project
    3. another running container of the same compose project that resolved
A container with no project folder, or a folder with no git history, is
reported as 未判讀 and is not stopped.

A container that started less than RECENT_START_H hours ago is kept, because
somebody just started it (the Air's trip-atlas auto-cycle starts its OTP here
over ssh when it needs it). A container in a crash loop gets no such pass.
`docker stop` keeps the data; `docker start <name>` brings a container back.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from port_registry import CONF, Claim, parse_conf  # noqa: E402

DAYS = 7
RECENT_START_H = 24
# A crash loop: restarting now, or restarted this many times. One restart is
# not a loop (trip-atlas-otp restarted once; the AutoML workers did 4,000 times).
CRASH_LOOP = 5


@dataclass
class Container:
    name: str
    folder: str | None = None          # docker compose working_dir label
    compose_project: str | None = None
    started_at: datetime | None = None
    restarting: bool = False


@dataclass
class Decision:
    name: str
    action: str                        # "stop" | "keep" | "unknown"
    project: str = ""                  # repo folder name
    root: str = ""                     # repo folder
    last_commit: str = ""              # YYYY-MM-DD
    age_days: int | None = None
    reason: str = ""


def _parse_time(value: str | None) -> datetime | None:
    if not value or value.startswith("0001-"):
        return None
    try:
        return datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def running_containers() -> tuple[list[Container], str | None]:
    try:
        ids = subprocess.run(["docker", "ps", "-q"], capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        return [], "docker not installed"
    except Exception as exc:  # noqa: BLE001
        return [], str(exc)
    if ids.returncode != 0:
        return [], (ids.stderr or "docker ps failed").strip()
    if not ids.stdout.split():
        return [], None
    try:
        data = json.loads(subprocess.run(["docker", "inspect", *ids.stdout.split()],
                                         capture_output=True, text=True, timeout=60).stdout or "[]")
    except Exception as exc:  # noqa: BLE001
        return [], str(exc)
    out = []
    for c in data:
        labels = (c.get("Config") or {}).get("Labels") or {}
        state = c.get("State") or {}
        out.append(Container(
            name=(c.get("Name") or "").lstrip("/"),
            folder=labels.get("com.docker.compose.project.working_dir"),
            compose_project=labels.get("com.docker.compose.project"),
            started_at=_parse_time(state.get("StartedAt")),
            restarting=bool(state.get("Restarting")) or int(c.get("RestartCount") or 0) >= CRASH_LOOP,
        ))
    return out, None


def repo_root(folder: str) -> str | None:
    """The checkout that holds `folder`.

    A review or lane worktree (under a `.worktrees` or `worktrees` folder) maps
    to its main checkout. A project that is itself a linked worktree of another
    repo (Yggdrasil of Yellow-Chick) keeps its own folder. `git log --all` sees
    the same history from either one.
    """
    try:
        out = subprocess.run(
            ["git", "-C", folder, "rev-parse", "--show-toplevel",
             "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True, timeout=8)
    except Exception:  # noqa: BLE001
        return None
    lines = out.stdout.split("\n")
    if out.returncode != 0 or len(lines) < 2 or not lines[0]:
        # A folder that is no repo but holds repos (NPI-DFM-Agent: platform, packs).
        return os.path.realpath(folder) if child_repos(folder) else None
    top, common = Path(lines[0]), Path(lines[1])
    if any(part in (".worktrees", "worktrees") for part in top.parts):
        return str(common.parent if common.name == ".git" else common)
    return str(top)


def child_repos(folder: str) -> list[str]:
    try:
        return [str(p) for p in sorted(Path(folder).iterdir()) if (p / ".git").exists()]
    except OSError:
        return []


def last_commit(root: str) -> datetime | None:
    """Newest commit on any branch; for a folder of repos, the newest of them."""
    if not (Path(root) / ".git").exists():
        stamps = [t for t in (last_commit(r) for r in child_repos(root)) if t]
        return max(stamps) if stamps else None
    try:
        out = subprocess.run(["git", "-C", root, "log", "--all", "-1", "--format=%ct"],
                             capture_output=True, text=True, timeout=20)
    except Exception:  # noqa: BLE001
        return None
    stamp = out.stdout.strip()
    return datetime.fromtimestamp(int(stamp), tz=timezone.utc) if stamp.isdigit() else None


def _existing(path: str) -> str | None:
    p = os.path.realpath(os.path.expanduser(path))
    return p if os.path.isdir(p) else None


def project_folders(claims: list[Claim]) -> dict[str, str]:
    """{project: the first path OWNER of that project that exists}."""
    out: dict[str, str] = {}
    for c in claims:
        if c.project in out or not c.owner.startswith(("~", "/")):
            continue
        folder = _existing(c.owner)
        if folder:
            out[c.project] = folder
    return out


def resolve(containers: list[Container], claims: list[Claim],
            root_of: Callable[[str], str | None] = repo_root) -> dict[str, tuple[str | None, str]]:
    """{container: (repo root or None, how it was found or why not)}."""
    by_docker = {c.owner[len("docker:"):]: c.project for c in claims if c.owner.startswith("docker:")}
    folders = project_folders(claims)
    found: dict[str, tuple[str | None, str]] = {}
    for c in containers:
        if c.folder and _existing(c.folder):
            root = root_of(_existing(c.folder) or "")
            found[c.name] = (root, "compose label") if root else (None, f"{c.folder} 不是 git repo")
            continue
        project = by_docker.get(c.name)
        if project and project in folders:
            root = root_of(folders[project])
            found[c.name] = (root, "ports.conf") if root else (None, f"{folders[project]} 不是 git repo")
            continue
        found[c.name] = (None, "")
    by_compose = {c.compose_project: found[c.name][0] for c in containers
                  if c.compose_project and found[c.name][0]}
    for c in containers:
        if found[c.name][0] is None and not found[c.name][1]:
            sibling = by_compose.get(c.compose_project) if c.compose_project else None
            if sibling:
                found[c.name] = (sibling, "same compose project")
            else:
                where = f"compose 資料夾 {c.folder} 已不存在" if c.folder else "沒有 compose 標籤"
                found[c.name] = (None, f"找不到所屬專案（{where}，ports.conf 也沒有 docker:{c.name}）")
    return found


def classify(containers: list[Container], claims: list[Claim], now: datetime, days: int = DAYS,
             root_of: Callable[[str], str | None] = repo_root,
             commit_of: Callable[[str], datetime | None] = last_commit) -> list[Decision]:
    found = resolve(containers, claims, root_of)
    commits: dict[str, datetime | None] = {}
    out = []
    for c in containers:
        root, why = found[c.name]
        if not root:
            out.append(Decision(c.name, "unknown", reason=why))
            continue
        if root not in commits:
            commits[root] = commit_of(root)
        last = commits[root]
        d = Decision(c.name, "keep", project=Path(root).name, root=root)
        if last is None:
            d.action, d.reason = "unknown", f"{root} 沒有 commit 紀錄"
            out.append(d)
            continue
        d.last_commit = last.astimezone().strftime("%Y-%m-%d")
        d.age_days = (now - last).days
        if d.age_days < days:
            d.reason = "近期有開發"
        elif (c.started_at and not c.restarting
              and now - c.started_at < timedelta(hours=RECENT_START_H)):
            d.reason = f"{RECENT_START_H} 小時內剛啟動"
        else:
            d.action, d.reason = "stop", f"超過 {days} 天沒有 commit"
        out.append(d)
    order = {"stop": 0, "unknown": 1, "keep": 2}
    return sorted(out, key=lambda d: (order[d.action], d.project, d.name))


LABEL = {"stop": "停止", "keep": "保留", "unknown": "未判讀"}


def render(decisions: list[Decision]) -> str:
    lines = []
    for d in decisions:
        if d.action == "unknown":
            lines.append(f"  {LABEL[d.action]:<4} {d.name:<34} {d.reason}")
        else:
            lines.append(f"  {LABEL[d.action]:<4} {d.name:<34} {d.project:<22} "
                         f"最後 commit {d.last_commit}（{d.age_days} 天前，{d.reason}）")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    stop = "--stop" in argv
    as_json = "--json" in argv
    days = DAYS
    if "--days" in argv:
        days = int(argv[argv.index("--days") + 1])
    containers, err = running_containers()
    if err:
        print(f"  (docker 沒有在跑或讀不到：{err} —— 略過)")
        return 0
    decisions = classify(containers, parse_conf(CONF), datetime.now(timezone.utc), days)
    to_stop = [d.name for d in decisions if d.action == "stop"]
    rc = 0
    stopped: list[str] = []
    if stop and to_stop:
        res = subprocess.run(["docker", "stop", *to_stop], capture_output=True, text=True, timeout=300)
        stopped = res.stdout.split()
        if res.returncode != 0:
            rc = 1
    if as_json:
        print(json.dumps({"days": days, "stop": stop, "stopped": stopped,
                          "containers": [asdict(d) for d in decisions]}, ensure_ascii=False, indent=2))
        return rc
    print(render(decisions) if decisions else "  沒有執行中的容器")
    if not to_stop:
        print(f"\n  沒有要停的容器（規則：專案 {days} 天內沒有 commit 就停）")
    elif stop:
        failed = [n for n in to_stop if n not in stopped]
        print(f"\n  已停止 {len(stopped)} 個容器。要用時：docker start <名稱>")
        if failed:
            print(f"  停止失敗：{' '.join(failed)}")
    else:
        print(f"\n  試跑：會停 {len(to_stop)} 個。加 --stop 才會真的停")
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
