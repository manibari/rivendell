"""Audit default branch history without modifying GitHub."""

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys
from urllib.parse import quote

if __package__:
    from . import tickets, pr_flow, pr_flow_branch
else:
    import tickets, pr_flow, pr_flow_branch


CONFIG = Path(__file__).resolve().parents[1] / "data/rule-audit.json"
EXECUTOR = r"\b(codex|gemini|claude|qwen)\b"
WRITER = re.compile(EXECUTOR + r"\s+\(\s*[^()\s][^()]*\)", re.I)
CLOSES = re.compile(r"\b(?:closes|fixes|resolves)\s*:?\s*(?:[\w.-]+/[\w.-]+)?#\d+", re.I)


def timestamp(value):
    dt = datetime.fromisoformat(value.removesuffix("Z"))
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def window(value):
    try:
        if re.fullmatch(r"\d+h", value):
            start = datetime.now(timezone.utc) - timedelta(hours=int(value[:-1]))
            start = start.replace(microsecond=0)
        else:
            start = timestamp(value)
    except (ValueError, OverflowError):
        raise argparse.ArgumentTypeError("請用 ISO 日期或小時數 / Use ISO time or Nh")
    return start.isoformat().replace("+00:00", "Z")


def writers(text):
    in_section = False
    for line in text.splitlines():
        line = line.strip()
        if re.match(r"^#{1,6}\s", line):
            in_section = line.strip("# ").lower() == "who wrote it"
        elif in_section:
            yield from WRITER.findall(line.lower())
        elif line.startswith("Written by:"):
            match = WRITER.match(line.removeprefix("Written by:").strip())
            if match:
                yield match[1].lower()


REVIEWER = re.compile(r"(?<!not )(?<!no )\breview(?:er|ed by)\b\W{0,4}" + EXECUTOR, re.I)


def review_codes(comments, merged, authors):
    last = None
    first = None
    reviewers = set()
    loose = False
    for comment in comments:
        body = comment["body"] or ""
        # A review is a comment with a verdict line. A list mark before it is fine.
        # A quoted line (">") repeats another text and is not a verdict.
        verdicts = [line.strip().lstrip("-* ").strip() for line in body.splitlines()]
        verdicts = [line for line in verdicts if line.startswith("Verdict:")]
        if not verdicts:
            continue
        created = timestamp(comment["created_at"])
        if first is None:
            first = created
        if created >= merged:
            continue
        # Find the reviewer anywhere in the text, so that a review in another
        # layout is not reported as no review. The layout is its own finding.
        reviewers.update(name.lower() for name in REVIEWER.findall(body))
        if not any(line.startswith("Reviewer:") for line in body.splitlines()):
            loose = True
        last = verdicts[-1]
    if last is None:
        yield "review-after-merge" if first and first > merged else "no-review"
    else:
        if loose:
            yield "review-format"
        if not reviewers:
            # No review names one of the executors, so nobody can check who reviewed.
            yield "no-reviewer"
        # Each writer needs a reviewer that is not that writer.
        if reviewers and any(not reviewers - {author} for author in authors):
            yield "self-review"
        if not re.fullmatch(r"Verdict:\s*pass\.?", last.rstrip("* "), re.I):
            yield "merged-on-changes-needed"


def api(path, paginate=False):
    args = ["api", path]
    if paginate:
        args.append("--paginate")
    return tickets.gh_json(args)


def pull_codes(root, pull, ticket):
    number = pull["number"]
    body = pull["body"] or ""
    if not re.search(ticket, body):
        yield "no-ticket"
    if CLOSES.search(body):
        yield "closes-issue"
    authors = set(writers(body))
    commits = api(f"{root}/pulls/{number}/commits", paginate=True)
    ids = sorted(pr_flow.declared_tickets(body))
    if len(ids) > 1:
        by_ticket = {key: set() for key in ids}
        for entry in commits:
            message = entry["commit"]["message"]
            for key in ids:
                if pr_flow_branch.mentions(message, key):
                    try:
                        by_ticket[key].update(pr_flow.commit_writers(message))
                    except ValueError:
                        yield "no-writer", key
        extra = authors.difference(*by_ticket.values())
        comments = sorted(api(f"{root}/issues/{number}/comments", paginate=True),
                          key=lambda c: timestamp(c["created_at"]))
        for key, names in by_ticket.items():
            if not names:
                yield "no-writer", key
            selected = [c for c in comments if pr_flow.form_ticket(c["body"] or "") == key]
            for code in review_codes(selected, timestamp(pull["merged_at"]), names | extra):
                yield code, key
        return
    for commit in commits:
        authors.update(writers(commit["commit"]["message"]))
    if not authors:
        yield "no-writer"
    comments = api(f"{root}/issues/{number}/comments", paginate=True)
    yield from review_codes(comments, timestamp(pull["merged_at"]), authors)


def audit(repo, since, profile):
    root = f"repos/{repo}"
    branch = quote(api(root)["default_branch"], safe="")
    commits = api(f"{root}/commits?sha={branch}&since={since}&per_page=100", paginate=True)
    findings = []
    seen = set()
    for commit in commits:
        sha = commit["sha"]
        pulls = api(f"{root}/commits/{sha}/pulls")
        merged = [pull for pull in pulls if pull["merged_at"]]
        # Release commits also need a merged pull request.
        if not merged:
            subject = commit["commit"]["message"].partition("\n")[0]
            findings.append(dict(code="direct-push", pr=None, sha=sha, subject=subject))
        for pull in merged:
            number = pull["number"]
            if number in seen:
                continue
            seen.add(number)
            for code in pull_codes(root, pull, profile["ticket"]):
                code, key = code if isinstance(code, tuple) else (code, None)
                finding = dict(code=code, pr=number, sha=sha, subject=pull["title"])
                if key:
                    finding["ticket"] = key
                findings.append(finding)
    return dict(since=since, commits=len(commits), pulls=len(seen), findings=findings)


def show(repo, report, limit=20):
    since = report["since"]
    commits = report["commits"]
    pulls = report["pulls"]
    rows = report["findings"]
    print(f"{repo} 自 {since} 起，{commits} 筆提交，{pulls} 個 PR，{len(rows)} 項違規 / "
          f"Since {since}, {commits} commits, {pulls} pull requests, {len(rows)} findings")
    if not rows:
        print("未發現違規 / No findings")
    kinds = {}
    for row in rows:
        kinds[row["code"]] = kinds.get(row["code"], 0) + 1
    if rows:
        # The counts first: a night with many findings must stay readable.
        print("  " + "，".join(f"{code} {count}" for code, count in sorted(kinds.items(), key=lambda x: -x[1])))
    for row in rows[:limit]:
        ref = f"#{row['pr']}" if row["pr"] is not None else row["sha"][:7]
        if "ticket" in row:
            ref += " " + row["ticket"]
        print(f"  {row['code']} {ref} {row['subject'][:60]}")
    if len(rows) > limit:
        print(f"  ……還有 {len(rows) - limit} 項，用 --json 或 --limit 看全部 / "
              f"{len(rows) - limit} more; use --json or --limit")


def main():
    profiles = json.loads(CONFIG.read_text())
    parser = argparse.ArgumentParser(description="稽核預設分支 / Audit default branches")
    parser.add_argument("--repo", choices=profiles)
    parser.add_argument("--since", type=window, default="24h", metavar="ISO|Nh")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()
    if args.limit < 0:
        parser.error("--limit 不可小於 0 / --limit must not be negative")
    reports = {}
    failed = False
    for repo in [args.repo] if args.repo else profiles:
        try:
            reports[repo] = audit(repo, args.since, profiles[repo])
        except (tickets.TicketsUnreadable, KeyError, TypeError, ValueError, AttributeError):
            print(f"{repo} 無法讀取 GitHub / Cannot read GitHub", file=sys.stderr)
            failed = True
            continue
        if not args.json:
            show(repo, reports[repo], args.limit)
    if args.json:
        print(json.dumps(reports, ensure_ascii=False))
    if failed:
        return 2
    return int(any(report["findings"] for report in reports.values()))


if __name__ == "__main__":
    sys.exit(main())
