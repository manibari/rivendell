"""Machine-wide queue lock for heavy test suites and builds."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


HOLDER_FILENAME = "suite.holder.json"
HELD_ENV_VAR = "SK_SUITE_HELD"
COMMAND_MAX_CHARS = 200
DEFAULT_WAIT_MIN = 60.0
REPORT_INTERVAL_SECONDS = 60.0
POLL_INTERVAL_SECONDS = 0.05
TIMEOUT_EXIT_CODE = 75
STOP_GRACE_SECONDS = 2.0
HANDLED_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class StopRequested(BaseException):
    """Raised when SIGINT, SIGTERM, or SIGHUP arrives during lock wait or run."""

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


def resolve_lock_path() -> Path:
    """Return the lock file path from SK_SUITE_LOCK or the default state dir."""
    override = os.environ.get("SK_SUITE_LOCK", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".local" / "state" / "sk" / "suite.lock"


def canonical_lock_path(lock_path: Path) -> str:
    """Return an absolute, symlink-resolved path string for comparing locks."""
    return os.path.realpath(os.path.abspath(os.path.expanduser(str(lock_path))))


def holder_path_for(lock_path: Path) -> Path:
    """Return the holder metadata path next to the lock file."""
    return lock_path.parent / HOLDER_FILENAME


def is_pid_alive(pid: object) -> bool:
    """Return True when pid refers to an existing process."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def read_holder(holder_path: Path) -> tuple[bool, dict[str, object] | None]:
    """Read holder metadata. Returns (file_exists, parsed_dict_or_none)."""
    if not holder_path.exists():
        return False, None
    try:
        raw = holder_path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError):
        return True, None
    if not isinstance(data, dict):
        return True, None
    return True, data


def write_holder(holder_path: Path, payload: dict[str, object]) -> None:
    """Atomically write holder metadata JSON."""
    tmp_path = holder_path.with_name(f".{HOLDER_FILENAME}.{os.getpid()}.tmp")
    content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, holder_path)


def remove_holder(holder_path: Path) -> None:
    """Remove the holder metadata file if present."""
    try:
        holder_path.unlink()
    except FileNotFoundError:
        pass


def probe_lock_held(lock_path: Path) -> bool:
    """Return True when another open file description holds the flock."""
    if not lock_path.exists():
        return False
    try:
        lock_fd = os.open(lock_path, os.O_RDONLY)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(lock_fd)


def is_nested_held(lock_path: Path) -> bool:
    """Return True when SK_SUITE_HELD names this lock and the flock is held."""
    held_value = os.environ.get(HELD_ENV_VAR, "").strip()
    if not held_value:
        return False
    if canonical_lock_path(Path(held_value)) != canonical_lock_path(lock_path):
        return False
    return probe_lock_held(lock_path)


def format_holder_summary(holder: dict[str, object] | None) -> tuple[str, str]:
    """Return Traditional Chinese and English summaries of the current holder."""
    if holder is None:
        return "不明持有者", "unknown holder"
    name = str(holder.get("name") or "unknown")
    pid = holder.get("pid", "?")
    started = str(holder.get("started_at") or "?")
    zh_text = f"{name}（PID {pid}，自 {started}）"
    en_text = f"{name} (pid {pid}, since {started})"
    return zh_text, en_text


def format_minutes(wait_min: float) -> str:
    """Format minute limits cleanly without trailing .0 for whole numbers."""
    if wait_min.is_integer():
        return str(int(wait_min))
    return f"{wait_min:g}"


def acquire_lock(
    lock_path: Path,
    holder_path: Path,
    wait_min: float,
    report_interval: float = REPORT_INTERVAL_SECONDS,
) -> int | None:
    """Acquire the exclusive flock, waiting up to wait_min minutes."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    acquired = False
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
            return lock_fd
        except BlockingIOError:
            pass

        limit_label = format_minutes(wait_min)
        if wait_min <= 0:
            _, holder = read_holder(holder_path)
            zh_holder, en_holder = format_holder_summary(holder)
            print(
                f"等待套件鎖定逾時（上限 {limit_label} 分鐘）：目前由 {zh_holder} 持有"
                f" / Timed out waiting for suite lock (limit {limit_label} min): held by {en_holder}",
                file=sys.stderr,
                flush=True,
            )
            return None

        start_mono = time.monotonic()
        deadline = start_mono + wait_min * 60.0
        _, holder = read_holder(holder_path)
        zh_holder, en_holder = format_holder_summary(holder)
        print(
            f"等待套件鎖定：目前由 {zh_holder} 持有"
            f" / Waiting for suite lock: held by {en_holder}",
            file=sys.stderr,
            flush=True,
        )
        last_report = start_mono

        while True:
            now = time.monotonic()
            remaining = deadline - now
            if remaining <= 0:
                _, holder = read_holder(holder_path)
                zh_holder, en_holder = format_holder_summary(holder)
                print(
                    f"等待套件鎖定逾時（上限 {limit_label} 分鐘）：目前由 {zh_holder} 持有"
                    f" / Timed out waiting for suite lock (limit {limit_label} min): held by {en_holder}",
                    file=sys.stderr,
                    flush=True,
                )
                return None

            time.sleep(min(POLL_INTERVAL_SECONDS, remaining))
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                return lock_fd
            except BlockingIOError:
                pass

            now = time.monotonic()
            if now >= deadline:
                _, holder = read_holder(holder_path)
                zh_holder, en_holder = format_holder_summary(holder)
                print(
                    f"等待套件鎖定逾時（上限 {limit_label} 分鐘）：目前由 {zh_holder} 持有"
                    f" / Timed out waiting for suite lock (limit {limit_label} min): held by {en_holder}",
                    file=sys.stderr,
                    flush=True,
                )
                return None

            if now - last_report >= report_interval:
                elapsed_sec = int(now - start_mono)
                _, holder = read_holder(holder_path)
                zh_holder, en_holder = format_holder_summary(holder)
                print(
                    f"仍在等待套件鎖定（已等 {elapsed_sec} 秒）：目前由 {zh_holder} 持有"
                    f" / Still waiting for suite lock ({elapsed_sec}s elapsed): held by {en_holder}",
                    file=sys.stderr,
                    flush=True,
                )
                last_report = now
    finally:
        if not acquired:
            os.close(lock_fd)


def send_signal_to_group(pgid: int, signum: int) -> None:
    """Send a signal to a process group if it still exists."""
    try:
        os.killpg(pgid, signum)
    except (ProcessLookupError, PermissionError):
        pass


def stop_process_group(proc: subprocess.Popen[bytes], initial_signal: int) -> None:
    """Stop the child process group with escalating signals."""
    pgid = proc.pid
    send_signal_to_group(pgid, initial_signal)
    try:
        proc.wait(timeout=STOP_GRACE_SECONDS)
        return
    except subprocess.TimeoutExpired:
        pass

    if initial_signal != signal.SIGTERM:
        send_signal_to_group(pgid, signal.SIGTERM)
        try:
            proc.wait(timeout=STOP_GRACE_SECONDS)
            return
        except subprocess.TimeoutExpired:
            pass

    send_signal_to_group(pgid, signal.SIGKILL)
    try:
        proc.wait(timeout=STOP_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        pass


def ignore_handled_signals() -> None:
    """Ignore handled termination signals during cleanup."""
    for sig in HANDLED_SIGNALS:
        signal.signal(sig, signal.SIG_IGN)


def run_nested_command(command: list[str]) -> int:
    """Run command directly when the outer process already holds the same lock."""
    proc: subprocess.Popen[bytes] | None = None
    try:
        proc = subprocess.Popen(command)
        returncode = proc.wait()
        if returncode < 0:
            return 128 + (-returncode)
        return returncode
    except FileNotFoundError:
        print(
            f"找不到指令：{command[0]} / Command not found: {command[0]}",
            file=sys.stderr,
        )
        return 127
    except PermissionError:
        print(
            f"指令沒有執行權限：{command[0]} / Permission denied: {command[0]}",
            file=sys.stderr,
        )
        return 126
    except StopRequested as stop:
        ignore_handled_signals()
        if proc is not None and proc.poll() is None:
            initial_signal = signal.SIGINT if stop.signum == signal.SIGINT else signal.SIGTERM
            try:
                proc.send_signal(initial_signal)
                proc.wait(timeout=STOP_GRACE_SECONDS)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                if proc.poll() is None:
                    try:
                        proc.kill()
                        proc.wait(timeout=STOP_GRACE_SECONDS)
                    except (ProcessLookupError, subprocess.TimeoutExpired):
                        pass
        return 128 + stop.signum


def cmd_run(name: str | None, wait_min: float, command: list[str]) -> int:
    """Acquire the suite lock, run command, release lock, and return its exit code."""
    if wait_min < 0:
        print(
            "等待分鐘數不可為負數 / --wait-min must be zero or positive",
            file=sys.stderr,
        )
        return 2
    if not command:
        print(
            "請在 -- 後提供要執行的指令 / Supply a command after --",
            file=sys.stderr,
        )
        return 2

    def handle_signal(signum: int, _frame: object) -> None:
        raise StopRequested(signum)

    prev_handlers = {sig: signal.getsignal(sig) for sig in HANDLED_SIGNALS}
    for sig in HANDLED_SIGNALS:
        signal.signal(sig, handle_signal)

    lock_path = resolve_lock_path()
    holder_path = holder_path_for(lock_path)

    try:
        if is_nested_held(lock_path):
            return run_nested_command(command)

        try:
            lock_fd = acquire_lock(lock_path, holder_path, wait_min)
        except StopRequested as stop:
            return 128 + stop.signum

        if lock_fd is None:
            return TIMEOUT_EXIT_CODE

        holder_name = name.strip() if name and name.strip() else Path.cwd().name
        payload: dict[str, object] = {
            "pid": os.getpid(),
            "name": holder_name,
            "cwd": os.getcwd(),
            "command": shlex.join(command)[:COMMAND_MAX_CHARS],
            "started_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        }
        child_env = os.environ.copy()
        child_env[HELD_ENV_VAR] = canonical_lock_path(lock_path)
        proc: subprocess.Popen[bytes] | None = None

        try:
            write_holder(holder_path, payload)
            proc = subprocess.Popen(
                command,
                start_new_session=True,
                pass_fds=(lock_fd,),
                env=child_env,
            )
            returncode = proc.wait()
            if returncode < 0:
                return 128 + (-returncode)
            return returncode
        except FileNotFoundError:
            print(
                f"找不到指令：{command[0]} / Command not found: {command[0]}",
                file=sys.stderr,
            )
            return 127
        except PermissionError:
            print(
                f"指令沒有執行權限：{command[0]} / Permission denied: {command[0]}",
                file=sys.stderr,
            )
            return 126
        except StopRequested as stop:
            ignore_handled_signals()
            if proc is not None:
                initial_signal = signal.SIGTERM if stop.signum == signal.SIGHUP else stop.signum
                stop_process_group(proc, initial_signal)
            return 128 + stop.signum
        finally:
            ignore_handled_signals()
            remove_holder(holder_path)
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(lock_fd)
    finally:
        for sig, handler in prev_handlers.items():
            signal.signal(sig, handler)


def cmd_status() -> int:
    """Print the current lock holder or free status and exit 0."""
    lock_path = resolve_lock_path()
    holder_path = holder_path_for(lock_path)
    holder_exists, holder = read_holder(holder_path)
    held = probe_lock_held(lock_path)

    if not holder_exists:
        if held:
            print("鎖定狀態：使用中（持有者資料未寫入） / Lock status: held (holder info unavailable)")
        else:
            print("鎖定狀態：閒置 / Lock status: free")
        return 0

    if holder is None:
        if held:
            print("鎖定狀態：使用中（持有者檔案格式錯誤） / Lock status: held (unreadable holder file)")
        else:
            print("鎖定狀態：閒置（殘留且損毀的持有者檔案） / Lock status: free (stale, unreadable holder file)")
        return 0

    pid = holder.get("pid")
    name = str(holder.get("name") or "unknown")
    alive = is_pid_alive(pid)
    if not held:
        if not alive:
            print(
                f"鎖定狀態：閒置（殘留的持有者檔案，PID {pid} 已結束，名稱：{name}）"
                f" / Lock status: free (stale holder file, pid {pid} is not alive, name: {name})"
            )
        else:
            print(
                f"鎖定狀態：閒置（殘留的持有者檔案，未持有鎖定，PID {pid}，名稱：{name}）"
                f" / Lock status: free (stale holder file, lock is not held, pid {pid}, name: {name})"
            )
        return 0

    if not alive:
        print(
            f"鎖定狀態：使用中（持有程序 PID {pid} 已結束，但指令仍在執行）"
            f" / Lock status: held (holder pid {pid} ended, but its command still runs)"
        )
    else:
        print("鎖定狀態：使用中 / Lock status: held")
    print(f"名稱 / Name: {name}")
    print(f"PID / PID: {pid}")
    print(f"開始時間 / Started: {holder.get('started_at', '')}")
    print(f"目錄 / CWD: {holder.get('cwd', '')}")
    print(f"指令 / Command: {holder.get('command', '')}")
    return 0


def build_parser() -> tuple[argparse.ArgumentParser, argparse.ArgumentParser]:
    """Build the top-level and run subcommand parsers."""
    scope_note = (
        "僅用於完整測試套件與建置（完整 pytest、完整前端測試、docker build、cargo build）；"
        "單檔測試不需要加鎖。"
        " / Use for full suites and builds (a full pytest, a full frontend test run, "
        "docker build, cargo build). A test of one file does not need it."
    )
    parser = argparse.ArgumentParser(
        prog="sk suite",
        description="全機重型測試與建置佇列鎖定 / Machine-wide queue lock for heavy suites and builds",
        epilog=scope_note,
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    run_parser = subparsers.add_parser(
        "run",
        help="取得鎖定並執行指令 / Acquire the lock and run a command",
        description="取得全機套件鎖定後執行指令 / Acquire the machine-wide suite lock and run a command",
        epilog=scope_note,
    )
    run_parser.add_argument(
        "--name",
        default=None,
        help="此次執行的名稱（寫入持有者資訊） / Label for this run in holder metadata",
    )
    run_parser.add_argument(
        "--wait-min",
        type=float,
        default=DEFAULT_WAIT_MIN,
        help="最長等待分鐘數（預設 60；逾時回傳 75） / Max wait in minutes (default 60; exits 75 on timeout)",
    )
    run_parser.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="於 -- 之後提供要執行的指令 / Command to run after --",
    )

    subparsers.add_parser(
        "status",
        help="顯示鎖定持有者或閒置狀態 / Show the current holder or free status",
        description="檢查全機套件鎖定狀態 / Check the machine-wide suite lock status",
    )
    return parser, run_parser


def split_run_args(rest: list[str]) -> tuple[list[str], list[str] | None]:
    """Split run arguments at the first option-ending '--' separator."""
    index = 0
    while index < len(rest):
        token = rest[index]
        if token == "--":
            return rest[:index], rest[index + 1 :]
        if token in ("--name", "--wait-min"):
            index += 2
            continue
        index += 1
    return rest, None


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parser, run_parser = build_parser()

    if raw_argv and raw_argv[0] == "run":
        option_tokens, command_tokens = split_run_args(raw_argv[1:])
        if command_tokens is not None:
            parsed = run_parser.parse_args(option_tokens)
            if parsed.command:
                run_parser.error(
                    f"未知參數：{' '.join(parsed.command)} / unrecognized arguments: {' '.join(parsed.command)}"
                )
            return cmd_run(parsed.name, parsed.wait_min, command_tokens)

    args = parser.parse_args(raw_argv)
    if args.subcommand == "status":
        return cmd_status()
    if args.subcommand == "run":
        command = list(args.command)
        if command and command[0] == "--":
            command = command[1:]
        return cmd_run(args.name, args.wait_min, command)
    return 2


if __name__ == "__main__":
    sys.exit(main())
