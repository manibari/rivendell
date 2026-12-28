"""Run one interactive Claude Code process per verified talk."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import pwd
import re
import shlex
import shutil
import subprocess
import time
import uuid

from . import drafter_guard as guard, talks, trust
from .talk_store import registered, lookup

HERE = Path(__file__).resolve().parent
PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
BIN_DIRS = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin")
NAME = re.compile(r"drafter-(issue|need)-([0-9a-f]{32})")


class DrafterError(RuntimeError):
    pass


def executable(name):
    path = shutil.which(name, path=os.pathsep.join(os.path.expanduser(d) for d in BIN_DIRS))
    if not path:
        raise DrafterError(f"找不到 {name}，請先安裝。")
    return os.path.abspath(path)


def environment(claude=None):
    user = pwd.getpwuid(os.getuid()).pw_name
    path = PATH if not claude else f"{PATH}:{Path(claude).parent}"
    return dict(HOME=str(Path.home()), USER=user, LOGNAME=user, SHELL="/bin/sh",
                PATH=path, LANG="en_US.UTF-8", TERM="xterm-256color",
                TMPDIR="/tmp", GH_PAGER="cat", GIT_PAGER="cat", PAGER="cat")


def tmux(*args):
    return [executable("tmux"), "-L", "sk-drafter", "-f", str(HERE / "tmux.conf"), *args]


def settings(session):
    path = guard.state_dir().parent / "hooks" / (session + ".json")
    command = shlex.join(["/usr/bin/python3", "-I", "-S", str(HERE / "drafter_guard.py")])
    hook = {"type": "command", "command": command}
    guard.atomic_json(path, {"hooks": {name: [{"hooks": [hook]}] for name in guard.EVENTS}})
    return str(path)


def arguments(talk, claude):
    args = [claude, "--agent", "drafter", "--permission-mode", "manual",
            "--settings", settings(talk.session_id), "--name", talk.tmux_name]
    projects = Path.home() / ".claude/projects"
    if any(p.is_file() for p in projects.glob(f"*/{talk.session_id}.jsonl")):
        return args + ["--resume", talk.session_id]
    args += ["--session-id", talk.session_id]
    if talk.kind == "issue":
        args.append(f"請先讀 issue #{talk.key}，用三句話說明你的理解，再問我問題。")
    return args


@contextmanager
def locked(session):
    folder = guard.state_dir()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder.parent / (session + ".lock")).open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def identity(name):
    match = NAME.fullmatch(name)
    if match:
        session = uuid.UUID(hex=match[2])
        if session.version == 5:
            return str(session)
    return None


def target(talk):
    if not identity(talk.tmux_name) or identity(talk.tmux_name) != talk.session_id:
        raise DrafterError("對話識別碼無效。")
    return "=" + talk.tmux_name


def idle(session, cutoff):
    path = guard.state_dir() / (session + ".json")
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024:
            return False
        data = json.loads(path.read_bytes(), object_pairs_hook=guard.unique)
        stamp = data["time"]
        return (set(data) == {"state", "event", "time"} and data["state"] == "idle"
                and data["event"] in ("Stop", "SessionStart", "Notification")
                and type(stamp) in (float, int) and math.isfinite(stamp)
                and 0 < stamp <= cutoff)
    except (ValueError, OSError, KeyError, TypeError, OverflowError, RecursionError):
        return False


class Driver:
    def __init__(self, runner=subprocess.run, wait=time.sleep, read_project=registered,
                 *, pause=time.sleep):
        self.runner = runner
        self.wait = wait
        self.pause = pause
        self.read_project = read_project

    def run(self, *args, env=None):
        cmd = tmux(*args)
        try:
            return self.runner(cmd, env=env or environment(), text=True, timeout=3,
                               stdin=subprocess.DEVNULL, capture_output=True)
        except subprocess.TimeoutExpired:
            return None
        except (OSError, subprocess.SubprocessError, UnicodeError):
            raise DrafterError("無法執行 tmux。") from None

    def status(self, talk):
        for attempt in range(2):
            result = self.run("has-session", "-t", target(talk))
            if result is None or not result.returncode:
                return "unknown" if result is None else "running"
            message = result.stderr.strip().lower()
            if not (message in ("server exited", "server exited unexpectedly", "lost server",
                                "error connecting to") or message.startswith("error connecting to ")):
                break
            if attempt:
                return "stopped"
            self.pause(0.05)
        if any(message in result.stderr.lower() for message in (
                "can't find session", "no server running", "no such file or directory",
                "no sessions", "connection refused")):
            return "stopped"
        raise DrafterError("無法查詢 tmux 對話。")

    def start(self, talk):
        try:
            entry = lookup(talk.project, self.read_project)
        except Exception:
            raise trust.Refused("無法確認專案登記資料") from None

        def reader(name):
            return entry

        ok, reason = trust.may_start(talk.project, read_project=reader)
        if not ok:
            raise trust.Refused(reason)
        folder = trust.start_folder(talk.project, read_project=reader)
        target(talk)
        if (talk != talks._talk(entry, talk.key) or
                (talk.kind == "issue" and (type(talk.key) is not int or
                                           not re.fullmatch(guard.NUMBER, str(talk.key))))):
            raise DrafterError("對話與專案不符。")
        try:
            with locked(talk.session_id):
                state = self.status(talk)
                if state == "unknown":
                    raise DrafterError("tmux 未回應，無法啟動對話。")
                if state == "stopped":
                    self.launch(talk, folder, entry.repo)
                return self.attach_command(talk)
        except OSError:
            raise DrafterError("無法準備對話檔案。") from None

    def launch(self, talk, folder, repo):
        claude = executable("claude")
        env = environment(claude)
        # Start clean even when the tmux server inherited a different environment.
        extra = dict(DRAFTER_FOLDER=str(folder), DRAFTER_REPO=repo,
                     DRAFTER_SESSION_ID=talk.session_id, PATH=env["PATH"])
        pane = ["/usr/bin/env", "-i", *(f"{k}={v}" for k, v in {**env, **extra}.items())]
        (guard.state_dir() / (talk.session_id + ".json")).unlink(missing_ok=True)
        result = self.run("new-session", "-d", "-E", "-s", talk.tmux_name,
                          "-c", str(folder).replace("#", "##"), "--", *pane,
                          *arguments(talk, claude), env=env)
        if result is None or result.returncode or "error creating " in result.stderr:
            raise DrafterError("無法在 tmux 啟動對話。")
        self.wait(2)
        if self.status(talk) != "running":
            raise DrafterError("無法確認 claude 仍在執行，請檢查啟動設定。")

    def attach_command(self, talk):
        return tmux("attach-session", "-E", "-t", target(talk)), environment()

    def stop(self, talk):
        match = target(talk)
        with locked(talk.session_id):
            return self.kill(match)

    def kill(self, match):
        result = self.run("kill-session", "-t", match)
        if result is None:
            raise DrafterError("tmux 未回應，無法結束對話。")
        return not result.returncode

    def end_idle(self, now):
        cutoff = now - 1800
        ended = []
        result = self.run("list-sessions", "-F", "#{session_name}")
        if result is None or result.returncode or not math.isfinite(cutoff):
            return ended
        for name in result.stdout.splitlines():
            session = identity(name)
            if not session:
                continue
            with locked(session):
                if not idle(session, cutoff):
                    continue
                match = "=" + name
                clients = self.run("list-clients", "-t", match, "-F", "#{client_activity}")
                if clients is None or clients.returncode:
                    continue
                if any(not re.fullmatch(r"[0-9]{1,12}", stamp) or int(stamp) > cutoff
                       for stamp in clients.stdout.splitlines()):
                    continue
                if idle(session, cutoff) and self.kill(match):
                    ended.append(name)
        return ended


_driver = Driver()
start = _driver.start
status = _driver.status
attach_command = _driver.attach_command
stop = _driver.stop
end_idle = _driver.end_idle
