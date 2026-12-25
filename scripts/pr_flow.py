"""Open a ticket PR, run a cross review, and publish the review."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time

if __package__:
    from . import tickets
else:
    import tickets


CLOSING = re.compile(r"\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)\s*:?\s*(?:[\w.-]+/[\w.-]+)?#\d+", re.I)
EXECUTORS = {"codex", "gemini", "claude", "qwen"}
REQUIRED = {"scope", "guards", "tests", "claims", "possible bugs"}
RIVENDELL = "manibari/rivendell"
DEFAULT_TICKET = r"[A-Z][A-Z0-9]*-\d+"
GATE_REPOS = Path(__file__).resolve().parents[1] / "skills/agents/agent-code-dispatch/scripts/gate-repos.json"


EVIDENCE = re.compile(r"(?<!\S)\S*[/.]\S*:\d|`\s*[^\s`][^`]*`|[\w-]+\.\w+\b")


def parse_form(text, *, acceptance=False, legacy=False):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    role, end, negative = (("Acceptor", "Acceptance", "fail") if acceptance
                           else ("Reviewer", "Verdict", "changes needed"))
    if (len(lines) < 2 or not lines[0].startswith(role + ":")
            or lines[-1] not in (end + ": pass", end + ": " + negative)):
        raise ValueError(f"缺少身分或結論 / Expected {role} and {end}")
    if legacy and not any(re.match(r"^-\s*\[", line) for line in lines[1:-1]):
        if not lines[0].split(":", 1)[1].strip():
            raise ValueError("缺少審查者 / Missing reviewer")
        print("警告：舊審查無列點，無法合併 / Warning: legacy review cannot authorize merge",
              file=sys.stderr)
        return
    identity = re.fullmatch(role + r": (\w+) \((.+)\)", lines[0])
    if not identity or not identity[2].strip() or identity[1].lower() not in EXECUTORS:
        raise ValueError("執行者或模型無效 / Invalid executor or model")
    items = set()
    passed = lines[-1] == end + ": pass"
    for line in lines[1:-1]:
        match = re.fullmatch(r"- \[(pass|fail)\] (.+?) —( .*|)", line)
        if not match or not match[2].strip():
            raise ValueError("列點格式錯誤或缺少證據 / Invalid item or missing evidence")
        item = match[2].strip()
        if item.lower() in items:
            raise ValueError(f"重複項目 {item} / Duplicate item {item}")
        if not EVIDENCE.search(match[3]):
            raise ValueError(f"項目 {item} 缺少有效證據 / Invalid evidence for item {item}")
        if passed and match[1] != "pass":
            raise ValueError("有未通過項目 / Failed item in passing form")
        items.add(item.lower())
    if not items or (not acceptance and not REQUIRED.issubset(items)):
        raise ValueError("缺少必要列點 / Missing required items")
    return identity[1].lower(), passed, len(items)


def writer_names(value):
    # Model descriptions can contain commas and executor names.
    value = re.sub(r"\([^()]*\)", "", value.strip().lstrip("-* "))
    value = re.sub(r"^(?:Written by|Changed in review by):", "", value, flags=re.I)
    value = re.split(r"[.:]", value, maxsplit=1)[0]
    names = set()
    for part in re.split(r"[,，、;&+/]|\band\b", value.lower()):
        word = re.match(r"\s*(\w+)\b", part)
        if not word or word[1] not in EXECUTORS:
            raise ValueError("無法辨識作者 / Unknown writer")
        names.add(word[1])
    return names


def pages(path):
    result = tickets.gh_json(["api", path, "--paginate", "--slurp"])
    if not isinstance(result, list):
        raise tickets.TicketsUnreadable()
    for page in result:
        yield from page if isinstance(page, list) else [page]


def normalize_repo(value):
    return value.strip().lower().removeprefix("github.com/").removesuffix(".git")


def current_repo(directory=None):
    env_repo = os.environ.get("GH_REPO", "").strip()
    if env_repo:
        return normalize_repo(env_repo)
    target_dir = directory if directory is not None else tickets.ROOT
    if not isinstance(target_dir, (str, os.PathLike)):
        target_dir = Path.cwd()
    for git_args in (("config", "--get", "remote.origin.url"), ("remote", "get-url", "origin")):
        try:
            result = subprocess.run(["git", *git_args], cwd=target_dir, capture_output=True, text=True)
        except OSError:
            return None
        match = re.fullmatch(
            r"(?:https?://|ssh://)?(?:[^/@]+@)?github(?:\.com|-[\w.-]+)(?::\d+)?[/:]([\w.-]+/[\w.-]+)/?",
            result.stdout.strip(), re.I)
        if match:
            return normalize_repo(match[1])
    return None


def load_gate_repos():
    override = os.environ.get("SK_GATE_REPOS")
    path = Path(override) if override else GATE_REPOS
    if not override and not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return {repo.lower(): {"actions": ["merge", "close", "approve"]} for repo in data}
    if isinstance(data, dict):
        return {repo.lower(): entry for repo, entry in data.items()}
    raise ValueError("gate-repos.json 格式錯誤 / Invalid gate-repos.json")


def ticket_pattern(repo):
    entry = load_gate_repos().get(repo) if repo else None
    if isinstance(entry, dict) and entry.get("ticket"):
        return entry["ticket"]
    return DEFAULT_TICKET


def validate_ticket(ticket, repo):
    pattern = ticket_pattern(repo)
    if not re.fullmatch(pattern, ticket):
        raise ValueError(
            f"票號 {ticket} 不符合此儲存庫格式 {pattern} / Ticket {ticket} does not match pattern {pattern}")


def body_issue(body):
    match = re.search(r"^refs[ \t]+#(\d+)\b", body, re.M | re.I)
    if not match:
        match = re.search(r"^Ticket:[ \t]+\S+,[ \t]*refs[ \t]+#(\d+)\b", body, re.M | re.I)
    return int(match[1]) if match else None


def check_pr_ticket(body, ticket):
    if re.search(rf"^Ticket:[ \t]+{re.escape(ticket)}(?:, refs #\d+\.)?[ \t]*\r?$", body, re.M):
        return
    has_refs = bool(re.search(r"^refs[ \t]+#\d+\b", body, re.M | re.I))
    top_lines = "\n".join(body.splitlines()[:10])
    has_ticket = bool(re.search(rf"(?<![A-Za-z0-9_-]){re.escape(ticket)}(?![A-Za-z0-9_-])", top_lines))
    if has_refs and has_ticket:
        return
    if has_refs:
        raise ValueError(
            f"PR 前 10 行未包含票號 {ticket} / PR does not name this ticket ({ticket}) in the first 10 lines")
    if has_ticket:
        raise ValueError(
            f"PR 未指明此票：缺少 Ticket: {ticket} 或 refs #<n> 行 / "
            f"PR does not name this ticket: missing Ticket: {ticket} or refs #<n> line")
    raise ValueError(
        f"PR 未指明此票：缺少 Ticket: {ticket}，亦無 refs #<n> 行與前 10 行票號 / "
        f"PR does not name this ticket: missing Ticket: {ticket}, refs #<n> line, and {ticket} in the first 10 lines")


def pull(number, ticket, merging=False):
    validate_ticket(ticket, current_repo())
    pr = tickets.gh_json(["pr", "view", str(number), "--json", "state,body,headRefOid"])
    body = pr["body"] or ""
    check_pr_ticket(body, ticket)
    if merging and (pr["state"] != "OPEN" or CLOSING.search(body)):
        raise ValueError("PR 未開啟或有關票關鍵字 / PR not open or contains closing keyword")
    return pr


def writers(number, pr):
    names = set()
    section = False
    for line in pr["body"].splitlines():
        line = line.strip()
        if line.startswith("#"):
            section = line.lower() == "## who wrote it"
        elif section and line:
            names.update(writer_names(line))
    commits = list(pages(f"repos/{{owner}}/{{repo}}/pulls/{number}/commits"))
    if not commits or commits[-1]["sha"] != pr["headRefOid"]:
        raise ValueError("提交不完整 / Missing or outdated PR commits")
    for entry in commits:
        for value in re.findall(r"^[ \t]*(?:Written by|Changed in review by):([^\n]*)",
                                entry["commit"]["message"], re.M | re.I):
            names.update(writer_names(value))
    if not names:
        raise ValueError("缺少作者 / Missing writers")
    return names, [entry["commit"] for entry in commits]


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def merge_checks(args, report):
    number = str(args.pr)
    pr = pull(number, args.ticket, merging=True)
    report("PR 與票號通過 / PR and ticket passed")
    names, commits = writers(number, pr)
    report("作者已確認 / Writers identified")
    latest = {}
    for comment in pages(f"{tickets.ISSUES}/{number}/comments"):
        body = (comment["body"] or "").strip()
        match = re.match(r"Reviewer:\s*(\w+)", body, re.I)
        if not match:
            continue
        reviewer = match[1].lower()
        if reviewer not in EXECUTORS or not names - {reviewer}:
            continue
        when = timestamp(comment["created_at"])
        if reviewer not in latest or when >= latest[reviewer][0]:
            latest[reviewer] = when, body
    # A single writer cannot review itself. Two writers require two reviewers.
    if len(latest) < min(2, len(names)):
        raise ValueError("缺少交叉審查 / Missing independent cross review")
    report("交叉審查人數通過 / Independent reviewers confirmed")
    for _, body in latest.values():
        if not parse_form(body)[1]:
            raise ValueError("審查要求修改 / Review requests changes")
    report("列點全數通過 / All review items passed")
    dates = [timestamp(c["committer"]["date"]) for c in commits
             if not re.match(r"^(release: |docs: ticket snapshot after )", c["message"])]
    if dates and min(when for when, _ in latest.values()) <= max(dates):
        raise ValueError("審查已過期 / Review predates or matches latest commit")
    report("審查時間通過 / Reviews are current")
    return pr["headRefOid"]


def merge(args):
    step = 1

    def report(message):
        nonlocal step
        if args.dry_run:
            print(f"{step}. {message}")
        step += 1

    try:
        head = merge_checks(args, report)
    except (ValueError, tickets.TicketsUnreadable):
        if args.dry_run:
            report("未通過 / Failed")
            while step <= 5:
                report("未檢查 / Skipped")
        raise
    if args.dry_run:
        return
    number = str(args.pr)
    if gh("pr", "merge", number, "--merge", "--match-head-commit", head).returncode:
        raise ValueError("合併失敗 / Merge failed")
    result = tickets.gh_json(["pr", "view", number, "--json", "mergeCommit"])
    if not result.get("mergeCommit"):
        raise ValueError("尚無合併提交 / Merge commit unavailable")
    print("合併提交 / Merge commit", result["mergeCommit"]["oid"])


def git(*args):
    result = subprocess.run(["git", *args], capture_output=True, text=True, check=True)
    return result.stdout.strip()


def gh(*args):
    return subprocess.run([os.environ.get("SK_GH_BIN", "gh"), *args],
                          capture_output=True, text=True)


def issue_number(args):
    try:
        return tickets.lookup(tickets.read_tickets(), args.ticket)["number"]
    except ValueError:
        raise ValueError("找不到唯一的票 / Expected one matching ticket") from None


def open_pr(args):
    repo = current_repo()
    if repo and repo != RIVENDELL:
        raise ValueError(f"sk pr open 僅限 {RIVENDELL} / sk pr open is for {RIVENDELL} only")
    validate_ticket(args.ticket, repo or RIVENDELL)
    branch = git("branch", "--show-current")
    try:
        default = git("symbolic-ref", "refs/remotes/origin/HEAD").removeprefix("refs/remotes/origin/")
    except subprocess.CalledProcessError:
        default = "main"
    if not branch or branch == default:
        raise ValueError("請切換到票的分支 / Switch to the ticket branch")
    if git("status", "--porcelain", "--untracked-files=no"):
        raise ValueError("追蹤的檔案有未提交的變更 / Commit tracked changes first")
    subjects = git("log", "--reverse", "--format=%s", f"origin/{default}..HEAD")
    if not subjects:
        raise ValueError("分支沒有新提交 / No new commits on this branch")
    summary = args.summary_file.read_text()
    footer = args.footer_file.read_text() if args.footer_file else ""
    number = issue_number(args)
    body = (f"Ticket: {args.ticket}, refs #{number}.\n\n"
            f"## What changes\n{summary.rstrip()}\n\n## Who wrote it\n{args.writer}\n\n"
            f"## Review\nIn the comments.\n\n## Tests\n{args.tests}")
    if footer:
        body += "\n\n" + footer
    if CLOSING.search(body):
        raise ValueError("請移除關票關鍵字 / Remove issue closing keywords")
    git("push", "-u", "origin", branch)
    result = gh("pr", "create", "--base", default, "--head", branch,
                "--title", subjects.splitlines()[0], "--body", body)
    if result.returncode:
        raise ValueError("無法建立 PR / Could not create PR")
    print(result.stdout.strip())


def run_model(log_text):
    fields = {}
    for line in log_text.splitlines()[:30]:
        if line.strip() in ("user", "codex", "assistant"):
            break
        key, _, value = line.partition(":")
        if key.strip() in ("model", "reasoning effort") and value.strip():
            fields.setdefault(key.strip(), value.strip())
    return fields.get("model", "model unknown"), fields.get("reasoning effort", "model unknown")


def review(args):
    validate_ticket(args.ticket, current_repo())
    if args.writer.lower().startswith("codex"):
        raise ValueError("codex 寫的由 claude 審 / claude reviews code that codex wrote")
    base = shlex.quote(args.base + "...HEAD")
    focus = args.focus_file.read_text() if args.focus_file else ""
    question = f"""Review {args.ticket}. Read only. No network. Do not edit files.
Confirm the writer and model from git log and the supplied --writer value: {args.writer}.
Check the run record when supplied. Report any identity mismatch.
Review git diff {base} for logic errors, edge cases, error paths, data written to the wrong place,
and security issues. List required changes.
{focus}
Write one line each for scope, guards, tests, claims and possible bugs. Do not repeat items.
Each item needs evidence with a path:line, text in backticks, or a filename with an extension.
Use - [pass] item — evidence or - [fail] item — evidence. Include no other prose.
End with a line that reads Verdict: pass or Verdict: changes needed.
"""
    log_path = Path(str(args.out) + ".log")
    with tempfile.TemporaryDirectory() as tmp:
        answer = Path(tmp) / "review"
        command = [os.environ.get("SK_CODEX_BIN", "codex"), "exec", "-s", "read-only",
                   "-C", str(Path.cwd()), "-o", str(answer), "-"]
        with log_path.open("w") as stream:
            subprocess.run(command, input=question, text=True, stdout=stream,
                           stderr=subprocess.STDOUT, check=True)
        text = answer.read_text().strip()
    model, effort = run_model(log_path.read_text(errors="replace"))
    text = re.sub(r"^Reviewer:[^\n]*(?:\n|$)", "", text, count=1, flags=re.M)
    args.out.write_text(f"Reviewer: codex ({model}, reasoning {effort}; from the run log)\n{text}")
    if not re.search(r"^Verdict:", text, re.M):
        raise ValueError("審查缺少結論 / Review has no Verdict: line")


def posted(number, body):
    for comment in pages(f"{tickets.ISSUES}/{number}/comments"):
        if not isinstance(comment, dict) or "body" not in comment:
            raise tickets.TicketsUnreadable()
        if comment["body"] == body:
            return True
    return False


def post(args):
    repo = current_repo()
    validate_ticket(args.ticket, repo)
    body = args.file.read_text()
    parse_form(body, legacy=True)
    if repo is None or repo == RIVENDELL:
        targets = [("PR", args.pr), ("issue", issue_number(args))]
    else:
        pr = tickets.gh_json(["pr", "view", str(args.pr), "--json", "body"])
        issue = body_issue(pr.get("body") or "")
        targets = [("PR", args.pr)]
        if issue is not None and issue != args.pr:
            targets.append(("issue", issue))
    try:
        pause = float(os.environ.get("SK_PR_PAUSE", "60"))
        if not 0 <= pause < float("inf"):
            raise ValueError
    except ValueError:
        raise ValueError("等待秒數無效 / Invalid SK_PR_PAUSE") from None
    sent = False
    for label, number in targets:
        try:
            exists = posted(number, body)
        except tickets.TicketsUnreadable:
            print(f"無法確認 {label} #{number} 的留言 / Cannot verify comments on {label} #{number}",
                  file=sys.stderr)
            raise
        if exists:
            continue
        if sent:
            time.sleep(pause / 3)
        for attempt in range(5):
            try:
                result = gh("issue", "comment", str(number), "--body-file", str(args.file))
            except OSError:
                raise ValueError(f"無法留言至 {label} #{number} / Cannot comment on {label} #{number}") from None
            if not result.returncode:
                sent = True
                break
            if attempt == 4 or "was submitted too quickly" not in (result.stderr + result.stdout):
                raise ValueError(f"{label} #{number} 缺少留言 / Missing comment on {label} #{number}")
            time.sleep(pause)


def main():
    parser = argparse.ArgumentParser(prog="sk pr")
    commands = parser.add_subparsers(required=True)
    for name, action in (("open", open_pr), ("review", review), ("post", post), ("merge", merge)):
        command = commands.add_parser(name)
        command.set_defaults(action=action)
        command.add_argument("--ticket", required=True)
        if name in ("open", "review"):
            command.add_argument("--writer", required=True)
        if name == "open":
            command.add_argument("--summary-file", type=Path, required=True)
            command.add_argument("--tests", required=True)
            command.add_argument("--footer-file", type=Path)
        elif name == "review":
            command.add_argument("--base", default="origin/main")
            command.add_argument("--focus-file", type=Path)
            command.add_argument("--out", type=Path, required=True)
        else:
            command.add_argument("--pr", type=int, required=True)
            if name == "merge":
                command.add_argument("--dry-run", action="store_true")
            else:
                command.add_argument("--file", type=Path, required=True)
    args = parser.parse_args()
    tickets.ROOT = Path.cwd()
    try:
        if hasattr(args, "writer") and not re.fullmatch(r"[\w.-]+ +\([^()\n]+\)", args.writer):
            raise ValueError("請提供執行者和模型 / Supply executor (model)")
        args.action(args)
    except tickets.TicketsUnreadable:
        print("無法讀取 GitHub / Cannot read GitHub", file=sys.stderr)
        return 1 if args.action == merge else 2
    except (OSError, subprocess.CalledProcessError, UnicodeError):
        print("讀寫檔案或執行指令失敗 / File or command failed", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
