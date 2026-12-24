"""Open a ticket PR, run a cross review, and publish the review."""

import argparse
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
    body = (f"Ticket: {args.ticket}, refs #{number} (the owner closes the issue; "
            "this pull request does not close it).\n\n"
            f"## What changes\n{summary.rstrip()}\n\n## Who wrote it\n{args.writer}\n\n"
            f"## Review\nIn the comments.\n\n## Tests\n{args.tests}")
    if footer:
        body += "\n\n" + footer
    if re.search(r"\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)\s*:?\s*(?:[\w.-]+/[\w.-]+)?#\d+", body, re.I):
        raise ValueError("只有擁有者能關票 / Only the owner closes issues")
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
    pages = tickets.gh_json(["api", f"{tickets.ISSUES}/{number}/comments", "--paginate", "--slurp"])
    if not isinstance(pages, list):
        raise tickets.TicketsUnreadable()
    for page in pages:
        for comment in page if isinstance(page, list) else [page]:
            if not isinstance(comment, dict) or "body" not in comment:
                raise tickets.TicketsUnreadable()
            if comment["body"] == body:
                return True
    return False


def post(args):
    body = args.file.read_text()
    if not all(re.search("^" + key, body, re.M) for key in ("Reviewer:", "Verdict:")):
        raise ValueError("審查缺少審查者或結論 / Review needs Reviewer: and Verdict: lines")
    issue = issue_number(args)
    try:
        pause = float(os.environ.get("SK_PR_PAUSE", "60"))
        if not 0 <= pause < float("inf"):
            raise ValueError
    except ValueError:
        raise ValueError("等待秒數無效 / Invalid SK_PR_PAUSE") from None
    sent = False
    for label, number in (("PR", args.pr), ("issue", issue)):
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
    for name, action in (("open", open_pr), ("review", review), ("post", post)):
        command = commands.add_parser(name)
        command.set_defaults(action=action)
        command.add_argument("--ticket", required=True)
        if name != "post":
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
            command.add_argument("--file", type=Path, required=True)
    args = parser.parse_args()
    tickets.ROOT = Path.cwd()
    try:
        if hasattr(args, "writer") and not re.fullmatch(r"[\w.-]+ +\([^()\n]+\)", args.writer):
            raise ValueError("請提供執行者和模型 / Supply executor (model)")
        args.action(args)
    except tickets.TicketsUnreadable:
        print("無法讀取 GitHub / Cannot read GitHub", file=sys.stderr)
        return 2
    except (OSError, subprocess.CalledProcessError, UnicodeError):
        print("讀寫檔案或執行指令失敗 / File or command failed", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
