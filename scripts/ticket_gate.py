"""Gate (門下省) CLI commands and output formatting."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys

import ticket_gate_core
import ticket_gate_io


@dataclass(frozen=True)
class NextCandidate:
    issue: dict
    comments: list[dict] | None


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


def select_next_issues(
    court: ticket_gate_io.CourtConfig,
    open_issues: list[dict],
    max_count: int,
    state_records: list[dict],
) -> list[NextCandidate]:
    selected: list[NextCandidate] = []
    skip_set = set(ticket_gate_core.SKIP_STATUS_LABELS)
    for issue in open_issues:
        if len(selected) >= max_count:
            break
        labels = set(ticket_gate_core.issue_labels(issue))
        if skip_set & labels or ticket_gate_core.OWNER_DECIDE_LABEL in labels:
            continue
        ticket_id = ticket_gate_core.ticket_id_for(issue)
        if court.passed_label in labels:
            if ticket_gate_io.has_body_changed(issue, ticket_id, state_records):
                selected.append(NextCandidate(issue=issue, comments=None))
            continue
        if court.returned_label in labels:
            comments = ticket_gate_io.fetch_issue_comments(court.repo, int(issue["number"]))
            if ticket_gate_core.has_new_content(issue, comments, ticket_id, state_records):
                selected.append(NextCandidate(issue=issue, comments=comments))
            continue
        selected.append(NextCandidate(issue=issue, comments=None))
    return selected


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
    outcome = ticket_gate_core.review_one(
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
    candidates = select_next_issues(court, open_issues, args.max, state_records)
    results: list[dict] = []
    for candidate in candidates:
        outcome = ticket_gate_core.review_one(
            court,
            candidate.issue,
            open_issues,
            kind=args.kind,
            dry_run=args.dry_run,
            json_mode=args.json,
            state_records=state_records,
            prefetched_comments=candidate.comments,
        )
        results.append(outcome.result)
    if args.json:
        payload = {
            "project": court.project,
            "repo": court.repo,
            "dry_run": args.dry_run,
            "results": results,
        }
        print(json.dumps(payload, ensure_ascii=False))
    elif results:
        print("\n".join(format_result_text(item) for item in results))
    else:
        print("沒有待審的票 / No tickets waiting for gate review")
    return 0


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
