"""Read all open GitHub issues and check each one against scripts/ticket_form.py."""

from __future__ import annotations

from collections import Counter
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata

if __package__:
    from . import ticket_form
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ticket_form

FINDING_NAMES: dict[str, str] = {
    "not-ticket": "非票單",
    "rivendell-title-format": "Rivendell 標題格式錯誤",
    "title-missing": "標題空白或換行",
    "title-no-sentence": "標題缺少說明句子",
    "header-format": "標頭格式錯誤",
    "section-duplicate": "章節重複",
    "section-order": "章節順序不符",
    "section-missing": "缺少必填章節",
    "section-empty": "必填章節空白或僅留範本",
    "flow-data": "缺少資料流回答",
    "flow-permission": "缺少權限回答",
    "non-goal": "缺少不做範圍",
    "no-criteria": "缺少驗收核取方塊",
    "too-many-criteria": "驗收核取方塊超過上限",
    "bug-details": "缺少錯誤修復細節",
}

GITHUB_REMOTE_RE = re.compile(
    r"(?:https?://|ssh://)?(?:[^/@]+@)?github(?:\.com|-[\w.-]+)(?::\d+)?[/:]([\w.-]+/[\w.-]+)/?",
    re.I,
)
REPO_RE = re.compile(r"^[\w.-]+/[\w.-]+$")


def resolve_repo(explicit: str | None, root: Path) -> tuple[str, str]:
    """Return (api_repo_path, display_label)."""
    if explicit is not None:
        cleaned = explicit.strip()
        if not REPO_RE.fullmatch(cleaned):
            raise ValueError(f"repo 格式應為 owner/name：{explicit}")
        return cleaned, cleaned
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        result = None
    if result is not None and result.returncode == 0:
        match = GITHUB_REMOTE_RE.fullmatch(result.stdout.strip())
        if match:
            repo = match.group(1).removesuffix(".git")
            return repo, repo
    return "{owner}/{repo}", "current-repo"


def fetch_all_open_issues(repo_path: str, tickets) -> list[dict]:
    """Fetch every page of open issues without writing anything."""
    path = f"repos/{repo_path}/issues?state=open&per_page=100"
    raw = tickets.gh_json(["api", path, "--paginate", "--slurp"])
    if not isinstance(raw, list):
        raise tickets.TicketsUnreadable("GitHub 未回傳票單清單")

    pages: list[list] = []
    if not raw:
        pages = []
    elif all(isinstance(entry, list) for entry in raw):
        pages = raw
    elif all(isinstance(entry, dict) for entry in raw):
        pages = [raw]
    else:
        raise tickets.TicketsUnreadable("分頁回傳格式不完整")

    issues: list[dict] = []
    for page in pages:
        for item in page:
            try:
                checked = ticket_form.check_github_issue(
                    item, required_fields=("type",), skip_pull_requests=True
                )
            except ticket_form.IssueShapeError as exc:
                raise tickets.TicketsUnreadable(str(exc)) from exc
            if checked is None or checked["state"].lower() != "open":
                continue
            issues.append(checked)
    return issues


def check_issues(repo_label: str, issues: list[dict]) -> dict:
    rivendell = repo_label == "current-repo" or repo_label.rsplit("/", 1)[-1].lower() == "rivendell"
    ok_count = 0
    invalid_count = 0
    warn_count = 0
    rows: list[dict] = []

    for issue in issues:
        labels = [entry["name"] for entry in issue["labels"]]
        raw_type = issue["type"]
        issue_type = raw_type["name"] if raw_type is not None else None
        if rivendell and not ticket_form.is_rivendell_candidate(issue["title"]):
            findings = [ticket_form.Finding("not-ticket", "標題", "非票單，匯出時會略過。", "warning")]
        else:
            findings = ticket_form.check_ticket(
                issue["title"],
                issue["body"] or "",
                labels=labels,
                issue_type=issue_type,
                rivendell=rivendell,
            )
        is_ok = not ticket_form.has_errors(findings)
        if is_ok:
            ok_count += 1
        else:
            invalid_count += 1
        if any(item.severity == "warning" for item in findings):
            warn_count += 1
        rows.append(
            {
                "number": issue["number"],
                "title": issue["title"],
                "ok": is_ok,
                "findings": [item.to_dict() for item in findings],
            }
        )

    return {
        "repo": repo_label,
        "status": "checked",
        "total": len(issues),
        "ok": ok_count,
        "invalid": invalid_count,
        "with_warnings": warn_count,
        "summary": summarize_findings(rows),
        "tickets": rows,
    }


def summarize_findings(rows: list[dict]) -> list[dict]:
    counts: Counter[str] = Counter()
    for row in rows:
        for code in {item["code"] for item in row["findings"]}:
            counts[code] += 1
    return [
        {"code": code, "name": FINDING_NAMES.get(code, code), "tickets": count}
        for code, count in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))
    ]


def _display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(char) in ("W", "F") else 1 for char in text)


def _pad_right(text: str, width: int) -> str:
    return text + " " * max(0, width - _display_width(text))


def _silence_broken_pipe() -> None:
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, sys.stdout.fileno())
        finally:
            os.close(devnull)
    except (AttributeError, io.UnsupportedOperation, OSError):
        pass


def print_text_report(report: dict, *, summary_only: bool = False) -> None:
    suffix = f"，含警告 {report['with_warnings']} 張" if report["with_warnings"] else ""
    print(
        f"{report['repo']} 共讀 {report['total']} 張，合格 {report['ok']} 張，"
        f"不合格 {report['invalid']} 張{suffix}"
    )
    summary = report.get("summary")
    if summary is None:
        summary = summarize_findings(report.get("tickets") or [])
    if summary:
        code_header, name_header, count_header = "代碼", "項目", "票數"
        code_width = max(_display_width(code_header), *(len(item["code"]) for item in summary))
        name_width = max(_display_width(name_header), *(_display_width(item["name"]) for item in summary))
        count_width = max(_display_width(count_header), *(len(str(item["tickets"])) for item in summary))
        print(
            f"{_pad_right(code_header, code_width)}  "
            f"{_pad_right(name_header, name_width)}  "
            f"{' ' * max(0, count_width - _display_width(count_header))}{count_header}"
        )
        for item in summary:
            count_text = str(item["tickets"])
            print(
                f"{_pad_right(item['code'], code_width)}  "
                f"{_pad_right(item['name'], name_width)}  "
                f"{count_text.rjust(count_width)}"
            )
    if summary_only:
        return
    for row in report["tickets"]:
        if not row["findings"]:
            continue
        print(f"#{row['number']} {row['title']}")
        for item in row["findings"]:
            tag = "警告" if item["severity"] == "warning" else "錯誤"
            print(f"  [{tag}] [{item['code']}] ({item['section']}) {item['message']}")


def run(args, tickets) -> int:
    repo_path, repo_label = resolve_repo(args.repo, tickets.ROOT)
    try:
        issues = fetch_all_open_issues(repo_path, tickets)
    except tickets.TicketsUnreadable as exc:
        msg = f"未判讀：無法完整讀取 {repo_label} 的票單（{exc}）"
        if args.json:
            print(json.dumps({"repo": repo_label, "status": "未判讀", "error": str(exc)}, ensure_ascii=False))
        print(msg, file=sys.stderr)
        return 2

    report = check_issues(repo_label, issues)
    try:
        if args.json:
            print(json.dumps(report, ensure_ascii=False))
        else:
            print_text_report(report, summary_only=getattr(args, "summary", False))
        sys.stdout.flush()
    except BrokenPipeError:
        _silence_broken_pipe()
        return 0
    return 1 if report["invalid"] else 0


FormRejected = ticket_form.FormRejected


def prepare_new_body(args) -> str:
    if args.body_file is None:
        print("缺少 --body-file <檔案.md>，請依以下格式填寫票單：", file=sys.stderr)
        print(ticket_form.empty_form(), end="", file=sys.stderr)
        raise FormRejected()
    try:
        body_text = args.body_file.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"無法讀取票單檔案 {args.body_file}：{exc}", file=sys.stderr)
        raise FormRejected() from exc
    if (
        not re.fullmatch("[A-Z0-9-]+", args.slug)
        or not re.fullmatch(r"[^\r\n;,]+", args.module)
        or re.search(r"[\r\n]", args.zh + args.title)
    ):
        raise ValueError("代碼、模組或標題格式錯誤")
    content = body_text.rstrip("\n")
    if args.note:
        content = f"{content}\n\n{args.note}" if content else args.note
    findings = ticket_form.check_ticket(f"RIV-000 {args.slug}: {args.title}", content)
    if ticket_form.has_errors(findings):
        print("票單格式未通過，未建立 GitHub issue：", file=sys.stderr)
        print(ticket_form.format_findings(findings), file=sys.stderr)
        raise FormRejected()
    if findings:
        print(ticket_form.format_findings(findings), file=sys.stderr)
    return content
