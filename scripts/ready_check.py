"""Check whether a GitHub ticket is ready for dispatch."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

if __package__:
    from . import tickets
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import tickets


PROFILES = Path(__file__).resolve().parents[1] / "data/ready-check.json"
GITHUB_REMOTE = re.compile(
    r"(?:https?://|ssh://)?(?:[^/@]+@)?github(?:\.com|-[\w.-]+)(?::\d+)?[/:]([\w.-]+/[\w.-]+)/?",
    re.I,
)
HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.*)$")
TASK_BOX_RE = re.compile(r"^[ \t]*-[ \t]+\[[ xX]\][ \t]+\S")
FLOW_KEYS = ("資料流", "權限")


def parse_github_repo(url: str) -> str | None:
    match = GITHUB_REMOTE.fullmatch(url.strip())
    if not match:
        return None
    return match.group(1).removesuffix(".git")


def origin_repo(directory: Path | None = None) -> str | None:
    target = directory if directory is not None else Path.cwd()
    try:
        result = subprocess.run(
            ["git", "-C", str(target), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if result.returncode != 0:
        return None
    return parse_github_repo(result.stdout)


def load_profiles(path: Path | None = None) -> dict[str, dict]:
    target = path or PROFILES
    return json.loads(target.read_text(encoding="utf-8"))


def lookup_profile(repo: str, profiles: dict[str, dict]) -> tuple[str, dict] | None:
    lowered = repo.strip().lower().removeprefix("github.com/").removesuffix(".git")
    for key, profile in profiles.items():
        if key.lower() == lowered:
            return key, profile
    return None


def fetch_open_issues(repo: str) -> list[dict]:
    path = f"repos/{repo}/issues?state=open&per_page=100"
    raw = tickets.gh_json(["api", path, "--paginate", "--slurp"])
    if not isinstance(raw, list):
        raise tickets.TicketsUnreadable("invalid issue list")
    issues: list[dict] = []
    for entry in raw:
        page = entry if isinstance(entry, list) else [entry]
        for item in page:
            if not isinstance(item, dict):
                raise tickets.TicketsUnreadable("invalid issue entry")
            if "pull_request" in item:
                continue
            if (item.get("state") or "open").lower() != "open":
                continue
            issues.append(item)
    return issues


def has_criteria(body: str, heading: str) -> bool:
    lines = body.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    section_level: int | None = None
    for line in lines:
        heading_match = HEADING_RE.match(line)
        if heading_match:
            level = len(heading_match.group(1))
            title = heading_match.group(2).strip()
            if section_level is None:
                if title.startswith(heading):
                    section_level = level
            elif level <= section_level:
                section_level = level if title.startswith(heading) else None
            continue
        if section_level is not None and TASK_BOX_RE.match(line):
            return True
    return False


def has_flow_answer(body: str, key: str) -> bool:
    line_re = re.compile(rf"^[ \t]*(?:[-*+][ \t]+)?{re.escape(key)}[：:][ \t]*(碰到|沒碰)(.*)$")
    for line in body.replace("\r\n", "\n").replace("\r", "\n").splitlines():
        match = line_re.match(line)
        if not match:
            continue
        answer, rest = match.group(1), match.group(2)
        other = "沒碰" if answer == "碰到" else "碰到"
        if re.match(rf"^[ \t]*(?:/|／|\||或)[ \t]*{other}", rest):
            continue
        return True
    return False


def missing_flow_answers(body: str) -> list[str]:
    return [key for key in FLOW_KEYS if not has_flow_answer(body, key)]


def find_ticket_issue(ticket: str, issues: list[dict]) -> dict | None:
    pattern = re.compile(rf"^{re.escape(ticket)}(?=$|[^A-Za-z0-9-])")
    for issue in issues:
        if pattern.match(issue.get("title") or ""):
            return issue
    return None


def count_waiting(issues: list[dict], waiting_label: str | None) -> int:
    if not waiting_label:
        return 0
    total = 0
    for issue in issues:
        labels = [item.get("name") for item in (issue.get("labels") or []) if isinstance(item, dict)]
        if waiting_label in labels:
            total += 1
    return total


def evaluate(
    ticket: str,
    repo: str,
    profile: dict,
    issues: list[dict],
    kind_override: str | None,
    *,
    started: bool = False,
) -> dict:
    waiting_label = profile.get("waiting_label")
    limit = int(profile.get("limit", 15))
    waiting = count_waiting(issues, waiting_label)
    issue = find_ticket_issue(ticket, issues)
    failed: list[dict[str, str]] = []
    notices: list[str] = []
    kind_map = profile.get("kind_from_type")

    if issue is None:
        failed.append({
            "code": "not-found",
            "message": (
                f"{repo} 沒有標題以 '{ticket}' 開頭的開啟中 issue，請開票或確認票號 / "
                f"No open issue in {repo} starts with '{ticket}'. Open the issue or check the ticket ID."
            ),
        })
        return {
            "repo": repo,
            "ticket": ticket,
            "mode": profile.get("mode", "warn"),
            "kind": None if isinstance(kind_map, dict) else kind_override,
            "started": started,
            "ready": False,
            "waiting": waiting,
            "limit": limit,
            "issue": None,
            "failed": failed,
            "notices": notices,
        }

    if re.fullmatch(r"RIV-\d+", ticket):
        try:
            tickets.parse_body(issue.get("body"))
        except ValueError as exc:
            failed.append({"code": "ticket-form", "message": f"#{issue['number']} {ticket}：{exc}"})

    if isinstance(kind_map, dict):
        raw_type = issue.get("type")
        issue_type = raw_type.get("name") if isinstance(raw_type, dict) else None
        kind = kind_map.get(issue_type, "feature")
        if kind_override and kind_override != kind:
            if issue_type:
                notices.append(
                    f"略過 --kind {kind_override}：{repo} 由 issue type「{issue_type}」決定為 {kind} / "
                    f"Ignoring --kind {kind_override}: issue type '{issue_type}' sets kind to {kind} in {repo}."
                )
            else:
                notices.append(
                    f"略過 --kind {kind_override}：{repo} 缺少 issue type，預設為 {kind} / "
                    f"Ignoring --kind {kind_override}: missing issue type defaults to {kind} in {repo}."
                )
    else:
        kind = kind_override

    if not started and kind == "feature" and waiting_label and waiting > limit:
        failed.append({
            "code": "waiting-limit",
            "message": (
                f"有 {waiting} 張開啟中 issue 標為 '{waiting_label}'（上限 {limit}），"
                f"請先驗收待驗收票再開始新功能 / "
                f"{waiting} open issues have label '{waiting_label}' (limit {limit}). "
                "Accept waiting tickets before starting a new feature."
            ),
        })

    body = issue.get("body") or ""
    criteria_heading = profile.get("criteria_heading")
    if criteria_heading and not has_criteria(body, criteria_heading):
        failed.append({
            "code": "no-criteria",
            "message": (
                f"「{criteria_heading}」段落缺少有文字的核取方塊（- [ ] 或 - [x]），"
                f"請補上至少一項驗收標準 / "
                f"Section '{criteria_heading}' has no task box (- [ ] or - [x]) with text. "
                "Add at least one acceptance criterion under that heading."
            ),
        })

    if profile.get("require_flow_answer"):
        missing = missing_flow_answers(body)
        if missing:
            failed.append({
                "code": "no-flow-answer",
                "message": (
                    f"票內容缺少明確回答：{', '.join(missing)}。"
                    "請補上「資料流：碰到」或「資料流：沒碰」與「權限：碰到」或「權限：沒碰」 / "
                    f"Issue body is missing a clear answer for {', '.join(missing)}. "
                    "Add lines '資料流：碰到' or '資料流：沒碰' and '權限：碰到' or '權限：沒碰'."
                ),
            })

    return {
        "repo": repo,
        "ticket": ticket,
        "mode": profile.get("mode", "warn"),
        "kind": kind,
        "started": started,
        "ready": not failed,
        "waiting": waiting,
        "limit": limit,
        "issue": issue.get("number"),
        "failed": failed,
        "notices": notices,
    }


def format_text(report: dict) -> str:
    mode = report["mode"]
    lines: list[str] = []
    if report["ready"]:
        lines.append(
            f"可派工：{report['ticket']}（{report['repo']}，kind={report['kind']}，"
            f"waiting={report['waiting']}/{report['limit']}） / "
            f"Ready: {report['ticket']} in {report['repo']} "
            f"(kind={report['kind']}, waiting={report['waiting']}/{report['limit']})"
        )
    else:
        if mode == "warn":
            lines.append(
                f"警告：{report['repo']} 的 {report['ticket']} 未通過派工前檢查（mode=warn） / "
                f"WARNING: ready-check failed for {report['ticket']} in {report['repo']} (mode=warn)."
            )
        lines.append(
            f"不可派工：{report['ticket']}（{report['repo']}，mode={mode}） / "
            f"Not ready: {report['ticket']} in {report['repo']} (mode={mode})"
        )
        for item in report["failed"]:
            lines.append(f"- {item['code']}: {item['message']}")
    for notice in report.get("notices") or []:
        lines.append(notice)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sk ready",
        description="檢查票是否可派工 / Check if a ticket is ready for dispatch.",
    )
    parser.add_argument(
        "ticket",
        nargs="?",
        help="票號（issue 標題開頭，如 RIV-058、ERP-123） / Ticket ID at the start of the issue title (e.g. RIV-058, ERP-123)",
    )
    parser.add_argument(
        "--repo",
        help="GitHub 倉庫（owner/name）；預設取目錄的 origin / GitHub repository (owner/name); defaults to origin of directory",
    )
    parser.add_argument(
        "--dir",
        type=Path,
        help="用來找 origin 的目錄（預設為目前目錄） / Directory used to resolve git origin (defaults to current directory)",
    )
    parser.add_argument(
        "--kind",
        choices=("feature", "fix"),
        help="票的種類（無 issue type 的倉庫必填） / Ticket kind (required when repo has no issue type)",
    )
    parser.add_argument(
        "--started",
        action="store_true",
        help="此票已成功跑過一輪，略過待驗收上限 / Ticket already has a completed run; skip waiting-limit",
    )
    parser.add_argument(
        "--no-ticket",
        metavar="REASON",
        help="非票工作原因（如探勘、驗收） / Non-empty reason for a non-ticket run (scout, acceptance)",
    )
    parser.add_argument(
        "--resolve",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--json", action="store_true", help="輸出 JSON / Print JSON output")
    args = parser.parse_args(argv)

    ticket = args.ticket
    if ticket is not None:
        ticket = ticket.strip()
        if not ticket:
            print("--ticket 需要非空票號 / --ticket requires a non-empty ticket ID", file=sys.stderr)
            return 1
    no_ticket = args.no_ticket
    if no_ticket is not None:
        no_ticket = no_ticket.strip()
        if not no_ticket:
            print("--no-ticket 需要非空原因 / --no-ticket requires a non-empty reason", file=sys.stderr)
            return 1
    if ticket and no_ticket:
        print(
            "--ticket 與 --no-ticket 不可同時使用 / --ticket and --no-ticket cannot be used together",
            file=sys.stderr,
        )
        return 1

    repo = args.repo.strip() if args.repo else origin_repo(args.dir)
    try:
        profiles = load_profiles()
    except FileNotFoundError:
        print(
            f"找不到 {PROFILES.name}，略過派工前檢查 / {PROFILES.name} not found; skipping ready check",
            file=sys.stderr,
        )
        if args.json:
            payload = {
                "repo": repo,
                "ticket": ticket,
                "mode": None,
                "has_profile": False,
                "ready": True,
                "skipped": True,
                "failed": [],
                "notices": [],
            }
            print(json.dumps(payload, ensure_ascii=False))
        return 0

    matched = lookup_profile(repo, profiles) if repo else None

    if args.resolve:
        canonical_repo = matched[0] if matched else repo
        mode = matched[1].get("mode", "warn") if matched else None
        payload = {
            "repo": canonical_repo,
            "mode": mode,
            "has_profile": matched is not None,
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            if matched is None:
                if repo:
                    print(f"{repo} 沒有派工前檢查設定 / No ready-check profile for {repo}")
                else:
                    print("找不到 GitHub origin / No GitHub origin found")
            else:
                print(f"{canonical_repo}（mode={mode}） / {canonical_repo} (mode={mode})")
        return 0

    if matched is None:
        payload = {
            "repo": repo,
            "ticket": ticket,
            "mode": None,
            "ready": True,
            "skipped": True,
            "failed": [],
            "notices": [],
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            if repo:
                print(f"{repo} 沒有派工前檢查設定，已略過 / No ready-check profile for {repo}; skipping.")
            else:
                print("找不到 GitHub origin，已略過派工前檢查 / No GitHub origin found; skipping ready-check.")
        return 0

    canonical_repo, profile = matched
    mode = profile.get("mode", "warn")

    if no_ticket:
        payload = {
            "repo": canonical_repo,
            "ticket": None,
            "mode": mode,
            "kind": None,
            "ready": True,
            "skipped": True,
            "failed": [],
            "notices": [],
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(
                f"已略過派工前檢查（{canonical_repo}，非票工作：{no_ticket}） / "
                f"Ready-check skipped ({canonical_repo}, non-ticket: {no_ticket})."
            )
        return 0

    if not ticket:
        message = (
            "未指定票號，請提供 --ticket <ID> 或 --no-ticket <REASON> / "
            "Missing ticket: pass --ticket <ID> or --no-ticket <REASON>."
        )
        payload = {
            "repo": canonical_repo,
            "ticket": None,
            "mode": mode,
            "kind": None,
            "ready": False,
            "failed": [{"code": "ticket-required", "message": message}],
            "notices": [],
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            if mode == "warn":
                print(
                    f"警告：略過派工前檢查（{canonical_repo}，mode=warn）：請指定 --ticket <ID> 或 --no-ticket <REASON> / "
                    f"WARNING: ready-check skipped ({canonical_repo}, mode=warn): pass --ticket <ID> or --no-ticket <REASON>"
                )
            else:
                print(
                    f"派工前檢查拒絕（{canonical_repo}，mode={mode}）：請指定 --ticket <ID> 或 --no-ticket <REASON> / "
                    f"ready-check refused ({canonical_repo}, mode={mode}): pass --ticket <ID> or --no-ticket <REASON>"
                )
        return 0 if mode == "warn" else 1

    if not args.kind and not profile.get("kind_from_type"):
        message = (
            f"{canonical_repo} 必須指定 --kind feature|fix（issue 沒有 type） / "
            f"--kind feature|fix is required for {canonical_repo} (issues have no type)."
        )
        if args.json:
            payload = {
                "repo": canonical_repo,
                "ticket": ticket,
                "mode": mode,
                "kind": None,
                "ready": False,
                "failed": [{"code": "kind-required", "message": message}],
                "notices": [],
            }
            print(json.dumps(payload, ensure_ascii=False))
        else:
            if mode == "warn":
                print(
                    f"警告：{canonical_repo} 的 {ticket} 未通過派工前檢查（mode=warn） / "
                    f"WARNING: ready-check failed for {ticket} in {canonical_repo} (mode=warn)."
                )
            print(message)
        return 0 if mode == "warn" else 1

    try:
        issues = fetch_open_issues(canonical_repo)
    except tickets.TicketsUnreadable as exc:
        err = f"無法讀取 {canonical_repo} 的 GitHub 票：{exc} / Cannot read GitHub issues for {canonical_repo}: {exc}"
        print(err, file=sys.stderr)
        if args.json:
            payload = {
                "repo": canonical_repo,
                "ticket": ticket,
                "mode": mode,
                "kind": args.kind if not profile.get("kind_from_type") else None,
                "ready": False,
                "error": err,
                "failed": [],
                "notices": [],
            }
            print(json.dumps(payload, ensure_ascii=False))
        return 2

    report = evaluate(ticket, canonical_repo, profile, issues, args.kind, started=args.started)
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
        for notice in report["notices"]:
            print(notice, file=sys.stderr)
    else:
        print(format_text(report))

    if report["ready"] or mode == "warn":
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
