"""Open a ticket PR, run a cross review, and publish the review."""

import argparse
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


OPEN_REASONS = {
    "production": ("要看正式站", "有正式站權限的人"),
    "test-env": ("測試站做不出來", "準備測試資料的人"),
    "full-tests": ("要全套測試結果", "跑測試的人"),
    "not-built": ("還沒做", "開發"),
    "owner": ("要你看過", "你"),
}


def form_ticket(text):
    lines = text.strip().splitlines()
    if len(lines) > 1 and (match := re.fullmatch(r"Ticket: (\S+)", lines[1].strip())):
        return match[1]


def form_commit(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    indices = [i for i, line in enumerate(lines) if line.startswith("Commit:")]
    if not indices:
        return None
    match = re.fullmatch(r"Commit: ([0-9a-fA-F]{40}|[0-9a-fA-F]{64})", lines[indices[0]])
    if indices != [2 if form_ticket(text) else 1] or not match:
        raise ValueError("審查表須在身分或票號後填一行 Commit: 完整提交雜湊值")
    return match[1].lower()


def declared_tickets(body):
    return set(re.findall(r"^Ticket:[ \t]+([^,\s]+)(?:, refs #\d+\.)?[ \t]*\r?$", body, re.M))


def multiple(body):
    lines = re.findall(r"^Ticket:.*$", body, re.M)
    if len(lines) < 2:
        return False
    if len(declared_tickets(body)) != len(lines):
        raise ValueError("票號重複或格式錯誤 / Duplicate or malformed Ticket: lines")
    return True


def parse_form(text, *, acceptance=False, legacy=False):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    role, end, negative = (("Acceptor", "Acceptance", "fail") if acceptance
                           else ("Reviewer", "Verdict", "changes needed"))
    if (len(lines) < 2 or not lines[0].startswith(role + ":")
            or (lines[-1] not in (end + ": pass", end + ": " + negative)
                and not (acceptance and lines[-1] == "Acceptance: open"))):
        raise ValueError(f"缺少身分或結論 / Expected {role} and {end}")
    if form_ticket(text):
        del lines[1]
    if not acceptance and form_commit(text):
        del lines[1]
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
    pending = acceptance and lines[-1] == "Acceptance: open"
    open_count = 0
    statuses = r"pass|fail|open: [a-z-]+" if acceptance else "pass|fail"
    for line in lines[1:-1]:
        if acceptance and line.startswith("- [open"):
            reason = re.match(r"- \[open: ([a-z-]+)\] ", line)
            if not reason or reason[1] not in OPEN_REASONS:
                raise ValueError("請用 - [open: 原因]，原因限於：" + "、".join(OPEN_REASONS))
            if passed:
                raise ValueError("有未判讀項目，不能填 Acceptance: pass")
            open_count += 1
        match = re.fullmatch(rf"- \[({statuses})\] (.+?) —( .*|)", line)
        if not match or not match[2].strip():
            raise ValueError("列點格式錯誤或缺少證據 / Invalid item or missing evidence")
        item = match[2].strip()
        if item.lower() in items:
            raise ValueError(f"重複項目 {item} / Duplicate item {item}")
        if not EVIDENCE.search(match[3]):
            raise ValueError(f"項目 {item} 缺少有效證據 / Invalid evidence for item {item}")
        if pending and match[1] == "fail":
            raise ValueError("有未通過項目，請填 Acceptance: fail")
        if passed and match[1] != "pass":
            raise ValueError("有未通過項目 / Failed item in passing form")
        items.add(item.lower())
    if not items or (not acceptance and not REQUIRED.issubset(items)):
        raise ValueError("缺少必要列點 / Missing required items")
    if pending and not open_count:
        raise ValueError("Acceptance: open 須有未判讀項目")
    return identity[1].lower(), None if pending else passed, len(items)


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
        raise tickets.TicketsUnreadable("分頁資料格式錯誤")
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
    repo = current_repo()
    for key in ticket if isinstance(ticket, list) else [ticket]:
        validate_ticket(key, repo)
    pr = tickets.gh_json(["pr", "view", str(number), "--json", "state,body,headRefOid,baseRefName,createdAt"])
    if (not isinstance(pr, dict)
            or "body" not in pr
            or (pr["body"] is not None and not isinstance(pr["body"], str))
            or not isinstance(pr.get("headRefOid"), str)
            or (merging and not isinstance(pr.get("state"), str))):
        raise tickets.TicketsUnreadable("PR 資料格式錯誤 / Invalid PR response")
    body = pr["body"] or ""
    if multiple(body) or isinstance(ticket, list) and len(ticket) > 1:
        ids = declared_tickets(body)
        if isinstance(ticket, list):
            missing, extra = sorted(ids - set(ticket)), sorted(set(ticket) - ids)
            if missing or extra:
                raise ValueError(f"缺少 {missing}，多出 {extra} / Missing {missing}, extra {extra}")
        elif ticket not in ids:
            raise ValueError(f"{ticket} 未列在 PR / Ticket absent from PR")
        else:
            pr["selected_ticket"] = ticket
    else:
        check_pr_ticket(body, ticket[0] if isinstance(ticket, list) else ticket)
    if merging and (pr["state"] != "OPEN" or CLOSING.search(body)):
        raise ValueError("PR 未開啟或有關票關鍵字 / PR not open or contains closing keyword")
    return pr


def body_writers(pr):
    names = set()
    section = False
    for line in (pr["body"] or "").splitlines():
        line = line.strip()
        if line.startswith("#"):
            section = line.lower() == "## who wrote it"
        elif section and line:
            names.update(writer_names(line))
    return names


def commit_writers(message):
    names = set()
    for value in re.findall(r"^[ \t]*(?:Written by|Changed in review by):([^\n]*)", message, re.M | re.I):
        names.update(writer_names(value))
    return names


def pull_entries(number, pr):
    commits = list(pages(f"repos/{{owner}}/{{repo}}/pulls/{number}/commits"))
    for entry in commits:
        commit = entry.get("commit") if isinstance(entry, dict) else None
        if (not isinstance(entry, dict)
                or not isinstance(entry.get("sha"), str)
                or not isinstance(commit, dict)
                or not isinstance(commit.get("message"), str)):
            raise tickets.TicketsUnreadable("PR 提交資料格式錯誤 / Invalid PR commits response")
    if not commits or commits[-1]["sha"] != pr["headRefOid"]:
        raise ValueError("提交不完整 / Missing or outdated PR commits")
    return commits


def writers(number, pr, *, git_dir=None, entries=None):
    names = body_writers(pr)
    commits = pull_entries(number, pr) if entries is None else entries
    if multiple(pr["body"] or ""):
        groups = branch_flow().group(sys.modules[__name__], pr, names, commits, git_dir=git_dir)
        return groups[pr["selected_ticket"]] if "selected_ticket" in pr else groups
    for entry in commits:
        names.update(commit_writers(entry["commit"]["message"]))
    if not names:
        raise ValueError("缺少作者 / Missing writers")
    return names, commits


def branch_flow():
    # Standalone acceptance also runs with only tickets.py and pr_flow.py.
    if __package__:
        from . import pr_flow_branch
    else:
        import pr_flow_branch
    return pr_flow_branch


def merge(args):
    branch_flow().merge(sys.modules[__name__], args)


def git(*args):
    result = subprocess.run(["git", *args], capture_output=True, text=True, check=True)
    return result.stdout.strip()


def gh(*args):
    return subprocess.run([os.environ.get("SK_GH_BIN", "gh"), *args],
                          capture_output=True, text=True)


def open_pr(args):
    branch_flow().open_pr(sys.modules[__name__], args)


def run_model(log_text):
    return branch_flow().run_model(log_text)


def clean_head():
    head = git("rev-parse", "HEAD")
    if git("status", "--porcelain", "--untracked-files=no", "--ignore-submodules=none"):
        raise ValueError("追蹤中的檔案有未提交的變更，請先處理再審查")
    return head


def form(args):
    validate_ticket(args.ticket, current_repo())
    reviewer = re.fullmatch(r"(\w+) \(([^\r\n]+)\)", args.reviewer)
    if not reviewer or reviewer[1].lower() not in EXECUTORS or not reviewer[2].strip():
        raise ValueError("請提供有效的審查者與模型")
    head = clean_head()
    try:
        with args.out.open("x") as stream:
            stream.write(f"Reviewer: {args.reviewer}\nTicket: {args.ticket}\nCommit: {head}\n")
            for item in ("scope", "guards", "tests", "claims", "possible bugs"):
                stream.write(f"- [ ] {item} — \n")
    except FileExistsError:
        raise ValueError("審查表檔案已存在，請指定新檔案") from None


def review(args):
    validate_ticket(args.ticket, current_repo())
    if args.writer.lower().startswith("codex"):
        raise ValueError("codex 寫的由 claude 審 / claude reviews code that codex wrote")
    head = clean_head()
    base = shlex.quote(args.base + "...HEAD")
    focus = args.focus_file.read_text() if args.focus_file else ""
    hashes = branch_flow().review_commits(args)
    question = f"""Judge only the part for {args.ticket}. Ticket commits: {hashes or "none labeled"}. Read only. No network. Do not edit files.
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
    text = "\n".join(line for line in text.splitlines()
                     if not re.match(r"\s*(Reviewer|Ticket|Commit)\s*:", line, re.I))
    if clean_head() != head:
        raise ValueError("審查期間 HEAD 已變更，請重新審查")
    args.out.write_text(f"Reviewer: codex ({model}, reasoning {effort}; from the run log)\n"
                        f"Ticket: {args.ticket}\nCommit: {head}\n{text}")
    if not re.search(r"^Verdict:", text, re.M):
        raise ValueError("審查缺少結論 / Review has no Verdict: line")


def posted(number, body):
    for comment in pages(f"{tickets.ISSUES}/{number}/comments"):
        if not isinstance(comment, dict) or "body" not in comment:
            raise tickets.TicketsUnreadable("留言資料格式錯誤")
        if comment["body"] == body:
            return True
    return False


def post(args):
    repo = current_repo()
    validate_ticket(args.ticket, repo)
    body = args.file.read_text()
    commit = form_commit(body)
    if not commit:
        raise ValueError("缺少 Commit:，請先用 sk pr form 建立審查表再重新審查")
    legacy = parse_form(body, legacy=True) is None
    pr = pull(args.pr, args.ticket)
    branch = branch_flow()
    issue = branch.post_target(sys.modules[__name__], args, repo, body, legacy, pr)
    entries = pull_entries(args.pr, pr)
    branch.check_coverage(entries, commit, body.splitlines()[0], args.ticket,
                          multiple(pr["body"] or ""), None)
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
    for name, action in (("open", open_pr), ("review", review), ("form", form), ("post", post), ("merge", merge)):
        command = commands.add_parser(name)
        command.set_defaults(action=action)
        command.add_argument("--ticket", required=True, action="append" if name in ("open", "merge") else "store")
        if name in ("open", "review"):
            command.add_argument("--writer", required=True)
        if name == "open":
            command.add_argument("--summary-file", type=Path, required=True)
            command.add_argument("--tests", required=True)
            command.add_argument("--footer-file", type=Path)
        elif name == "form":
            command.add_argument("--reviewer", required=True)
            command.add_argument("--out", type=Path, required=True)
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
    except tickets.InvalidForm:
        return 1
    except tickets.DuplicateTickets as exc:
        print(exc, file=sys.stderr)
        return 1 if args.action == merge else 2
    except tickets.TicketsUnreadable as exc:
        print(args.ticket, f"無法讀取 GitHub：{exc}", file=sys.stderr)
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
