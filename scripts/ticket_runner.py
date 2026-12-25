"""CLI entry point for the one-ticket background Claude session runner (`sk runner`).

State file schema is documented in `scripts/ticket_runner_io.py`.
"""

from __future__ import annotations

import argparse
import fcntl
import json
from pathlib import Path
import signal
import sys
from typing import Any

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from ticket_runner_config import (
    load_runner_config,
    poll_interval_seconds,
    resolve_target_repos,
    run_ready_check,
    select_candidates,
    sort_candidates,
    state_dir_path,
)
from ticket_runner_core import TicketRunner
from ticket_runner_io import (
    DEFAULT_MAX_TICKETS,
    DISK_CRIT_PERCENT,
    LOCK_FILENAME,
    STOP_FILENAME,
    ReadFailure,
    RunnerConfigError,
    SignalInterrupt,
    atomic_write_json,
    disk_usage_percent,
    fetch_open_issues,
    format_iso,
    is_runner_locked,
    now_utc,
    parse_iso,
    read_history,
    read_state,
)


def build_queue_items(
    target_repos: list[tuple[str, dict[str, Any]]],
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for repo_name, profile in target_repos:
        issues = fetch_open_issues(repo_name)
        candidates.extend(select_candidates(repo_name, profile, issues))
    ordered = sort_candidates(candidates)
    items: list[dict[str, Any]] = []
    for candidate in ordered:
        check = run_ready_check(candidate["repo"], candidate["ticket"], candidate["kind"])
        items.append(
            {
                "repo": candidate["repo"],
                "ticket": candidate["ticket"],
                "issue": candidate["number"],
                "title": candidate["title"],
                "kind": candidate["kind"],
                "ready": check["ready"],
                "reasons": check["reasons"],
            }
        )
    return items


def cmd_dry_run(
    target_repos: list[tuple[str, dict[str, Any]]],
    max_tickets: int,
) -> int:
    used_percent = disk_usage_percent()
    if used_percent >= DISK_CRIT_PERCENT:
        print(
            f"[演練] 磁碟使用率已達 {used_percent}%（上限 {DISK_CRIT_PERCENT}%），不會啟動新票 / "
            f"[dry-run] Disk usage is {used_percent}% (limit {DISK_CRIT_PERCENT}%); would stop."
        )
        return 0
    items = build_queue_items(target_repos)
    if not items:
        print("[演練] 佇列已空，沒有會執行的票 / [dry-run] Queue is empty; nothing would run.")
        return 0
    planned = 0
    for item in items:
        if not item["ready"]:
            detail = "; ".join(item["reasons"])
            print(
                f"[演練] 略過 {item['repo']} {item['ticket']} (#{item['issue']}, {item['kind']})：{detail} / "
                f"[dry-run] Skip {item['repo']} {item['ticket']} (#{item['issue']}, {item['kind']}): {detail}"
            )
            continue
        if planned >= max_tickets:
            break
        planned += 1
        print(
            f"[演練] 第 {planned} 張：{item['repo']} {item['ticket']} (#{item['issue']}, {item['kind']}) / "
            f"[dry-run] Would run #{planned}: {item['repo']} {item['ticket']} (#{item['issue']}, {item['kind']})"
        )
    if planned == 0:
        print("[演練] 沒有通過派工前檢查的票 / [dry-run] No tickets passed ready-check.")
    return 0


def cmd_start(args: argparse.Namespace) -> int:
    if args.max < 1:
        print("--max 必須為正整數 / --max must be >= 1", file=sys.stderr)
        return 1

    profiles = load_runner_config()
    target_repos = resolve_target_repos(profiles, args.repo)
    poll_seconds = poll_interval_seconds()

    if args.dry_run:
        return cmd_dry_run(target_repos, args.max)

    state_dir = state_dir_path()
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / LOCK_FILENAME
    lock_handle = open(lock_path, "a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(
                "已有排程器正在執行中，同一台機器只能執行一個排程器 / "
                "Another ticket runner is already running on this machine.",
                file=sys.stderr,
            )
            return 1

        previous_state = read_state(state_dir)

        def handle_signal(signum: int, _frame: Any) -> None:
            raise SignalInterrupt(signum)

        prev_int = signal.getsignal(signal.SIGINT)
        prev_term = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGINT, handle_signal)
        signal.signal(signal.SIGTERM, handle_signal)
        try:
            runner = TicketRunner(
                state_dir=state_dir,
                profiles=profiles,
                target_repos=target_repos,
                max_tickets=args.max,
                poll_seconds=poll_seconds,
            )
            return runner.run(previous_state)
        finally:
            signal.signal(signal.SIGINT, prev_int)
            signal.signal(signal.SIGTERM, prev_term)
    finally:
        try:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        lock_handle.close()


def cmd_stop(_args: argparse.Namespace) -> int:
    state_dir = state_dir_path()
    if not is_runner_locked(state_dir):
        print("目前沒有執行中的排程器 / No ticket runner is currently running.")
        return 0
    stop_path = state_dir / STOP_FILENAME
    atomic_write_json(stop_path, {"requested_at": format_iso(now_utc())})
    print(
        "已送出停止請求，排程器將在目前這張票結束後停止 / "
        "Stop requested; runner will stop after the current ticket finishes."
    )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    state_dir = state_dir_path()
    running = is_runner_locked(state_dir)
    state = read_state(state_dir)
    recent = read_history(state_dir, limit=10)
    stop_requested = (state_dir / STOP_FILENAME).exists()

    payload = {
        "running": running,
        "stop_requested": stop_requested,
        "state": state,
        "recent": recent,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
        return 0

    status_label = "執行中 / running" if running else "未執行 / not running"
    if state:
        pid = state.get("pid")
        stop_reason = state.get("stop_reason")
        print(
            f"排程器狀態：{status_label}（state={state.get('status')}, pid={pid}, "
            f"stop_reason={stop_reason}） / "
            f"Runner: {status_label} (state={state.get('status')}, pid={pid}, "
            f"stop_reason={stop_reason})"
        )
        if stop_requested:
            print("停止請求：等待目前票結束後停止 / Stop requested: will stop after current ticket")
        current = state.get("current")
        if isinstance(current, dict) and current.get("session_id"):
            started_dt = parse_iso(current.get("started_at"))
            elapsed_text = ""
            if started_dt is not None:
                elapsed_min = max(0.0, (now_utc() - started_dt).total_seconds()) / 60.0
                elapsed_text = f", {elapsed_min:.1f} min"
            print(
                f"目前執行：{current.get('repo')} {current.get('ticket')} (#{current.get('issue')}, "
                f"{current.get('kind')})，工作階段 {current.get('session_id')} "
                f"（state={current.get('session_state')}{elapsed_text}），"
                f"接續：claude attach {current.get('session_id')} / "
                f"Current: {current.get('repo')} {current.get('ticket')} (#{current.get('issue')}, "
                f"{current.get('kind')}), session {current.get('session_id')} "
                f"(state={current.get('session_state')}{elapsed_text}), "
                f"attach: claude attach {current.get('session_id')}"
            )
        elif isinstance(current, dict) and current.get("ticket"):
            print(
                f"目前執行：{current.get('repo')} {current.get('ticket')} (#{current.get('issue')}, "
                f"{current.get('kind')})，正在啟動工作階段（{current.get('session_name')}） / "
                f"Current: {current.get('repo')} {current.get('ticket')} (#{current.get('issue')}, "
                f"{current.get('kind')}), starting session ({current.get('session_name')})"
            )
        else:
            print("目前執行：無 / Current: none")
    else:
        print(f"排程器狀態：{status_label}（尚無狀態檔） / Runner: {status_label} (no state file yet)")

    if recent:
        print("最近結果 / Recent results:")
        for item in recent:
            print(
                f"- {item.get('repo')} {item.get('ticket')} (#{item.get('issue')}, "
                f"{item.get('kind')}): {item.get('result')} ({item.get('minutes')} min, "
                f"session {item.get('session_id')}) - {item.get('reason')}"
            )
    else:
        print("最近結果：無 / Recent results: none")
    return 0


def cmd_queue(args: argparse.Namespace) -> int:
    profiles = load_runner_config()
    target_repos = resolve_target_repos(profiles, args.repo)
    items = build_queue_items(target_repos)
    if args.json:
        print(json.dumps({"queue": items}, ensure_ascii=False))
        return 0
    if not items:
        print("佇列目前為空 / Queue is empty.")
        return 0
    for index, item in enumerate(items, start=1):
        if item["ready"]:
            print(
                f"{index}. {item['repo']} {item['ticket']} (#{item['issue']}, {item['kind']}) "
                f"[可派工 / ready]"
            )
        else:
            detail = "; ".join(item["reasons"])
            print(
                f"{index}. {item['repo']} {item['ticket']} (#{item['issue']}, {item['kind']}) "
                f"[不可派工 / not ready: {detail}]"
            )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sk runner",
        description="單票背景 Claude 排程執行器 / One-ticket background Claude runner.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    start_parser = subparsers.add_parser(
        "start",
        help="啟動排程器 / Start the ticket runner in the foreground",
    )
    start_parser.add_argument(
        "--repo",
        help="指定倉庫（owner/name） / Target repository (owner/name)",
    )
    start_parser.add_argument(
        "--max",
        type=int,
        default=DEFAULT_MAX_TICKETS,
        help=f"最多執行張數（預設 {DEFAULT_MAX_TICKETS}） / Maximum tickets to run (default {DEFAULT_MAX_TICKETS})",
    )
    start_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="僅演練，不啟動工作階段也不寫檔 / Preview without starting sessions or writing files",
    )

    subparsers.add_parser(
        "stop",
        help="要求執行中的排程器於目前這張票結束後停止 / Ask running runner to stop after current ticket",
    )

    status_parser = subparsers.add_parser(
        "status",
        help="查看排程器狀態、目前工作階段與最近結果 / Show runner status, current session, and recent results",
    )
    status_parser.add_argument("--json", action="store_true", help="輸出 JSON / Print JSON")

    queue_parser = subparsers.add_parser(
        "queue",
        help="列出依序會執行的票與派工前檢查結果 / List queued tickets with ready-check results",
    )
    queue_parser.add_argument(
        "--repo",
        help="指定倉庫（owner/name） / Target repository (owner/name)",
    )
    queue_parser.add_argument("--json", action="store_true", help="輸出 JSON / Print JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "start":
            return cmd_start(args)
        if args.command == "stop":
            return cmd_stop(args)
        if args.command == "status":
            return cmd_status(args)
        if args.command == "queue":
            return cmd_queue(args)
    except RunnerConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except ReadFailure as exc:
        print(
            f"無法讀取 GitHub 或 claude：{exc} / Cannot read GitHub or claude: {exc}",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
