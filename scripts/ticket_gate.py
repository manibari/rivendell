"""Gate (門下省) CLI commands and output formatting."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import time
import json
from pathlib import Path
import re
import sys

import ticket_gate_core
import ticket_gate_io
import tickets


CONSECUTIVE_GH_READ_STOP = 2
GH_STOP_MSG = (
    "連續 2 張票無法讀取 GitHub，停止繼續審查 / "
    "Stopped: GitHub could not be read for 2 tickets in a row"
)


def find_issue(ticket: str, issues: list[dict]) -> dict | None:
    key = ticket.strip()
    pattern = re.compile(rf"^{re.escape(key)}(?=$|[^A-Za-z0-9-])")
    for issue in issues:
        if pattern.match(issue.get("title") or ""):
            return issue
    cleaned = key.lstrip("#")
    if not cleaned.isdigit():
        return None
    target_num = int(cleaned)
    for issue in issues:
        if int(issue.get("number", -1)) == target_num:
            return issue
    return None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="門下省審票 / Gate ticket review")
    sub = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dir", type=Path, default=Path.cwd(), help="專案目錄 / Project directory")
    common.add_argument("--json", action="store_true", help="輸出 JSON / Output JSON")

    run_opts = argparse.ArgumentParser(add_help=False)
    run_opts.add_argument("--kind", choices=("feature", "fix"), default="feature")
    run_opts.add_argument(
        "--dry-run", action="store_true", help="只印結果不寫入 / Print verdict, write nothing"
    )

    review_cmd = sub.add_parser("review", parents=[common, run_opts], help="審查單張票 / Review one ticket")
    review_cmd.add_argument("ticket", help="票號 / Ticket ID")

    next_cmd = sub.add_parser("next", parents=[common, run_opts], help="審查待審票 / Review pending tickets")
    next_cmd.add_argument("--max", type=int, default=5, help="最多審查張數 / Max tickets to review")

    sub.add_parser("status", parents=[common], help="門下省狀態 / Show gate status")
    return parser


def _error_result(issue: dict, ticket_id: str, exc: ticket_gate_io.GateError) -> dict:
    return {
        "ticket": ticket_id,
        "number": issue.get("number"),
        "verdict": "error",
        "message": str(exc),
    }


def review_ticket(court, issue, open_issues, *, kind, dry_run, json_mode,
                  state_records=None, prefetched_comments=None):
    key = ticket_gate_core.ticket_id_for(issue)
    if re.fullmatch(r"RIV-\d+", key):
        try:
            tickets.parse_body(issue.get("body"), labels=ticket_gate_core.issue_labels(issue))
        except ValueError as exc:
            return return_bad_form(court, issue, key, str(exc), dry_run,
                                   state_records, prefetched_comments)
    return ticket_gate_core.review_one(
        court, issue, open_issues, kind=kind, dry_run=dry_run, json_mode=json_mode,
        state_records=state_records, prefetched_comments=prefetched_comments,
    )


def return_bad_form(court, issue, key, reason, dry_run, records, comments):
    started = time.monotonic()
    labels = ticket_gate_core.issue_labels(issue)
    if records is None:
        records = ticket_gate_io.read_state(court.project)
    early = ticket_gate_core._preflight_outcome(court, issue, key, labels, records)
    if early is not None:
        return early
    number = int(issue["number"])
    if comments is None:
        comments = ticket_gate_io.fetch_issue_comments(court.repo, number)
    block = ticket_gate_core.rereview_block_message(court, issue, labels, comments, key, records)
    if block is not None:
        return ticket_gate_core.ReviewOutcome(
            dict(ticket=key, number=number, verdict="unchanged", message=block), 0
        )
    items = [dict(id="ticket-form", result="fail", reason=reason)]
    answer = ticket_gate_core.ModelAnswer(items, "票的格式錯誤", "form check", 0, 0)
    info = ticket_gate_core.build_verdict(court, comments, answer)
    record = dict(ticket=key, verdict=info.verdict, failed_ids=info.failed_ids,
                  tokens={"input": 0, "output": 0}, seconds=round(time.monotonic() - started, 2))
    if not dry_run:
        ticket_gate_io.apply_gate_write(
            court.repo, number, labels, info.add_labels, info.remove_labels, info.comment_body
        )
        ticket_gate_io.append_state(court.project, dict(
            record, time=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            body_sha256=ticket_gate_io.body_sha256(issue),
        ))
    return ticket_gate_core.ReviewOutcome(dict(
        record, number=number, items=items, summary=answer.summary, model=answer.model,
        return_count=info.return_count, owner_decide=info.owner_decide, dry_run=dry_run,
        notices=[], comment=info.comment_body,
    ), 0)


def run_next_batch(
    court: ticket_gate_io.CourtConfig,
    open_issues: list[dict],
    max_count: int,
    state_records: list[dict],
    *,
    kind: str,
    dry_run: bool,
    json_mode: bool,
) -> tuple[list[dict], int, bool]:
    results: list[dict] = []
    highest_code = 0
    gh_read_streak = 0
    stopped_early = False
    skip_set = set(ticket_gate_core.SKIP_STATUS_LABELS)
    for issue in open_issues:
        if len(results) >= max_count:
            break
        labels = set(ticket_gate_core.issue_labels(issue))
        if skip_set & labels:
            continue
        ticket_id = ticket_gate_core.ticket_id_for(issue)
        comments: list[dict] | None = None
        if court.passed_label in labels:
            if not ticket_gate_io.has_body_changed(issue, ticket_id, state_records):
                continue
        elif court.returned_label in labels or ticket_gate_core.OWNER_DECIDE_LABEL in labels:
            try:
                comments = ticket_gate_io.fetch_issue_comments(court.repo, int(issue["number"]))
            except ticket_gate_io.GateError as exc:
                results.append(_error_result(issue, ticket_id, exc))
                highest_code = max(highest_code, exc.exit_code)
                gh_read_streak = gh_read_streak + 1 if exc.github_read else 0
                if gh_read_streak >= CONSECUTIVE_GH_READ_STOP:
                    stopped_early = True
                    break
                continue
            if ticket_gate_core.rereview_block_message(
                court, issue, labels, comments, ticket_id, state_records
            ) is not None:
                gh_read_streak = 0
                continue
        try:
            outcome = review_ticket(
                court,
                issue,
                open_issues,
                kind=kind,
                dry_run=dry_run,
                json_mode=json_mode,
                state_records=state_records,
                prefetched_comments=comments,
            )
        except ticket_gate_io.GateError as exc:
            results.append(_error_result(issue, ticket_id, exc))
            highest_code = max(highest_code, exc.exit_code)
            gh_read_streak = gh_read_streak + 1 if exc.github_read else 0
            if gh_read_streak >= CONSECUTIVE_GH_READ_STOP:
                stopped_early = True
                break
            continue
        results.append(outcome.result)
        highest_code = max(highest_code, outcome.exit_code)
        gh_read_streak = 0
    return results, highest_code, stopped_early


def build_status_payload(
    court: ticket_gate_io.CourtConfig,
    open_issues: list[dict],
    state_records: list[dict],
) -> dict:
    pending: list[dict] = []
    passed: list[dict] = []
    changed: list[dict] = []
    returned: list[dict] = []
    owner_decide: list[dict] = []
    skip_set = set(ticket_gate_core.SKIP_STATUS_LABELS)
    for issue in open_issues:
        labels = set(ticket_gate_core.issue_labels(issue))
        ticket_id = ticket_gate_core.ticket_id_for(issue)
        entry = {
            "number": issue.get("number"),
            "ticket": ticket_id,
            "title": issue.get("title") or "",
        }
        if court.passed_label in labels:
            if not (skip_set & labels) and ticket_gate_io.has_body_changed(
                issue, ticket_id, state_records
            ):
                changed.append(entry)
            else:
                passed.append(entry)
        elif court.returned_label in labels:
            is_decide = ticket_gate_core.OWNER_DECIDE_LABEL in labels
            returned.append({**entry, "owner_decide": is_decide})
            if is_decide:
                owner_decide.append(entry)
        elif ticket_gate_core.OWNER_DECIDE_LABEL in labels:
            owner_decide.append(entry)
        elif not (skip_set & labels):
            pending.append(entry)
    return {
        "project": court.project,
        "repo": court.repo,
        "model": court.model,
        "max_returns": court.max_returns,
        "counts": {
            "pending": len(pending),
            "passed": len(passed),
            "returned": len(returned),
            "owner_decide": len(owner_decide),
        },
        "pending": pending,
        "returned": returned,
        "passed": passed,
        "changed": changed,
        "recent_reviews": state_records[-5:],
    }


def format_result_text(result: dict) -> str:
    if result["verdict"] == "error":
        return f"錯誤 / error {result['ticket']}：{result['message']}"
    if result["verdict"] in ("skipped", "refused", "unchanged"):
        return result["message"]
    prefix = "[試跑 / DRY-RUN] " if result.get("dry_run") else ""
    label = "放行 / passed" if result["verdict"] == "passed" else "退回 / returned"
    return f"{prefix}{result['ticket']}：{label}\n{result['comment']}"


def format_status_text(payload: dict) -> str:
    counts = payload["counts"]
    changed = payload["changed"]
    header = (
        f"門下省狀態（{payload['project']} / {payload['repo']}） / "
        f"Gate status ({payload['project']} / {payload['repo']})"
    )
    summary = (
        f"待審 / pending: {counts['pending']}, "
        f"放行 / passed: {counts['passed']}, "
        f"已變更 / changed: {len(changed)}, "
        f"退回 / returned: {counts['returned']}, "
        f"待決定 / owner:decide: {counts['owner_decide']}"
    )
    lines = [header, summary]
    for item in payload["pending"]:
        lines.append(f"- [待審] {item['ticket']}: {item['title']}")
    for item in changed:
        lines.append(f"- [已變更 / changed] {item['ticket']}: {item['title']}")
    return "\n".join(lines)


def cmd_review(
    args: argparse.Namespace,
    court: ticket_gate_io.CourtConfig,
    open_issues: list[dict],
) -> int:
    issue = find_issue(args.ticket, open_issues)
    if issue is None:
        raise ticket_gate_io.GateError(
            f"找不到開啟中的票 {args.ticket} / Open ticket {args.ticket} not found", 1
        )
    outcome = review_ticket(
        court,
        issue,
        open_issues,
        kind=args.kind,
        dry_run=args.dry_run,
        json_mode=args.json,
    )
    print(json.dumps(outcome.result, ensure_ascii=False) if args.json else format_result_text(outcome.result))
    return outcome.exit_code


def cmd_next(
    args: argparse.Namespace,
    court: ticket_gate_io.CourtConfig,
    open_issues: list[dict],
) -> int:
    if args.max < 1:
        raise ticket_gate_io.GateError("--max 必須至少為 1 / --max must be at least 1", 1)
    state_records = ticket_gate_io.read_state(court.project)
    results, highest_code, stopped_early = run_next_batch(
        court,
        open_issues,
        args.max,
        state_records,
        kind=args.kind,
        dry_run=args.dry_run,
        json_mode=args.json,
    )
    if args.json:
        payload = {
            "project": court.project,
            "repo": court.repo,
            "dry_run": args.dry_run,
            "results": results,
        }
        print(json.dumps(payload, ensure_ascii=False))
        if stopped_early:
            print(GH_STOP_MSG, file=sys.stderr)
    elif results:
        lines = [format_result_text(item) for item in results]
        if stopped_early:
            lines.append(GH_STOP_MSG)
        print("\n".join(lines))
    else:
        print("沒有待審的票 / No tickets waiting for gate review")
    return highest_code


def cmd_status(
    args: argparse.Namespace,
    court: ticket_gate_io.CourtConfig,
    open_issues: list[dict],
) -> int:
    state_records = ticket_gate_io.read_state(court.project)
    payload = build_status_payload(court, open_issues, state_records)
    print(json.dumps(payload, ensure_ascii=False) if args.json else format_status_text(payload))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        court = ticket_gate_io.load_court(args.dir.resolve())
        open_issues = ticket_gate_io.fetch_open_issues(court.repo)
        if args.command == "review":
            return cmd_review(args, court, open_issues)
        if args.command == "next":
            return cmd_next(args, court, open_issues)
        return cmd_status(args, court, open_issues)
    except ticket_gate_io.GateError as exc:
        print(str(exc), file=sys.stderr)
        return exc.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
