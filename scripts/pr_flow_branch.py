"""Check the tickets on one branch."""

from datetime import datetime
import os
import re
import subprocess
import sys

if __package__:
    from . import release
else:
    import release

RELEASE_FILES = frozenset((*release.FILES, "TODOS.md"))
WARNING_LIMIT = 5
COMMIT_REQUIRED_FROM = "2027-01-01T16:00:00Z"
RELEASE = re.compile(r"^(release: |docs: ticket snapshot after )")


class TicketFailure(ValueError):
    """A finding that already identifies the affected tickets."""


def ticket_list(args):
    ids = args.ticket if isinstance(args.ticket, list) else [args.ticket]
    if len(ids) != len(set(ids)):
        raise ValueError(f"票號重複 / Duplicate ticket ID {ids}")
    return ids


def open_pr(flow, args):
    git, gh = flow.git, flow.gh
    RIVENDELL = flow.RIVENDELL
    repo = flow.current_repo()
    if repo and repo != RIVENDELL:
        raise ValueError(f"sk pr open 僅限 {RIVENDELL} / sk pr open is for {RIVENDELL} only")
    ids = ticket_list(args)
    for key in ids:
        flow.validate_ticket(key, repo or RIVENDELL)
    if len(ids) > WARNING_LIMIT:
        print(f"警告：超過 {WARNING_LIMIT} 張票 / Warning: more than {WARNING_LIMIT} tickets", file=sys.stderr)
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
    rows = flow.tickets.read_tickets()
    lines = "\n".join(f"Ticket: {key}, refs #{flow.tickets.lookup(rows, key)['number']}." for key in ids)
    body = (f"{lines}\n\n"
            f"## What changes\n{summary.rstrip()}\n\n## Who wrote it\n{args.writer}\n\n"
            f"## Review\nIn the comments.\n\n## Tests\n{args.tests}")
    if footer:
        body += "\n\n" + footer
    if flow.multiple(body) and flow.declared_tickets(body) != set(ids):
        raise ValueError("票號不符 / Unexpected Ticket: line")
    if flow.CLOSING.search(body):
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


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def parse_timestamp(flow, value):
    if not isinstance(value, str):
        raise flow.tickets.TicketsUnreadable("時間資料格式錯誤 / Invalid timestamp response")
    try:
        return timestamp(value)
    except ValueError as exc:
        raise flow.tickets.TicketsUnreadable(f"時間資料格式錯誤 / Invalid timestamp: {value}") from exc


def reviews(flow, key, names, commits, comments, report, multi, *, entries, created, git_dir=None):
    latest = {}
    untagged = False
    for comment in comments:
        if (not isinstance(comment, dict)
                or "body" not in comment
                or (comment["body"] is not None and not isinstance(comment["body"], str))
                or not isinstance(comment.get("created_at"), str)):
            raise flow.tickets.TicketsUnreadable("留言資料格式錯誤 / Invalid comment response")
        body = (comment["body"] or "").strip()
        match = re.match(r"Reviewer:\s*(\w+)", body, re.I)
        if not match:
            continue
        label = flow.form_ticket(body)
        if multi and not label:
            untagged = True
            continue
        if label and label != key:
            continue
        reviewer = match[1].lower()
        if reviewer not in flow.EXECUTORS or not names - {reviewer}:
            continue
        when = parse_timestamp(flow, comment["created_at"])
        if reviewer not in latest or when >= latest[reviewer][0]:
            latest[reviewer] = when, body
    # A single writer cannot review itself. Two writers require two reviewers.
    if not latest and untagged:
        raise ValueError("無票號的審查不計 / Reviews without Ticket: do not count")
    needed = min(2, len(names))
    if len(latest) < needed:
        candidates = sorted(name for name in flow.EXECUTORS if name not in latest and (names - {name}))
        have = "、".join(sorted(latest)) if latest else "無"
        need_names = "、".join(candidates)
        raise ValueError(
            f"缺少交叉審查：需要 {needed} 份、目前 {len(latest)} 份"
            f"（已有：{have}；尚缺 {needed - len(latest)} 份，可由 {need_names} 審查） / "
            f"Missing independent cross review: need {needed}, have {len(latest)} "
            f"(need {needed - len(latest)} from {', '.join(candidates)})"
        )
    report("交叉審查人數通過 / Independent reviewers confirmed")
    for reviewer, (_, body) in latest.items():
        if not flow.parse_form(body)[1]:
            raise ValueError(f"審查要求修改（{reviewer}） / Review requests changes ({reviewer})")
    report("列點全數通過 / All review items passed")
    legacy = {}
    for reviewer, (when, body) in latest.items():
        commit = flow.form_commit(body)
        if commit:
            check_coverage(entries, commit, reviewer, key, multi, git_dir)
            continue
        # An existing comment also puts an upper bound on PR creation time.
        opened = parse_timestamp(flow, created) if created is not None else when
        if opened >= timestamp(COMMIT_REQUIRED_FROM):
            raise ValueError(f"{reviewer} 的審查缺少 Commit:，請用 sk pr form 重新審查後用 sk pr post 發布")
        sys.stderr.write(f"警告：{key} 的 {reviewer} 審查缺少 Commit:，沿用舊版時間檢查\n")
        legacy[reviewer] = when
    if legacy:
        dates = []
        for entry in commits:
            item = entry["commit"]
            if not multi and release_only(item["message"], entry["sha"], git_dir=git_dir):
                continue
            committer = item.get("committer")
            dates.append(parse_timestamp(flow, committer.get("date") if isinstance(committer, dict) else None))
        stale = sorted(name for name, when in legacy.items() if dates and when <= max(dates))
        if stale:
            raise ValueError(
                f"審查已過期（{'、'.join(stale)}） / "
                f"Review predates or matches latest commit ({', '.join(stale)})"
            )
    report("審查時間通過 / Reviews are current")


def merge(flow, args):
    step = 1
    ids = ticket_list(args)
    scope = ", ".join(ids)

    def report(message):
        nonlocal step
        if args.dry_run:
            print(f"{step}. {message}")
        step += 1

    try:
        head = merge_checks(flow, args, ids, report)
    except (ValueError, flow.tickets.TicketsUnreadable) as exc:
        if args.dry_run:
            report(f"{scope} 未通過 / Failed")
            while step <= 5:
                report("未檢查 / Skipped")
        if isinstance(exc, ValueError) and not isinstance(exc, TicketFailure):
            raise ValueError(f"{scope} {exc}") from None
        raise
    if args.dry_run:
        return
    number = str(args.pr)
    if flow.gh("pr", "merge", number, "--merge", "--match-head-commit", head).returncode:
        raise ValueError(f"{scope} 合併失敗 / Merge failed")
    result = flow.tickets.gh_json(["pr", "view", number, "--json", "mergeCommit"])
    if not result.get("mergeCommit"):
        raise ValueError(f"{scope} 尚無合併提交 / Merge commit unavailable")
    print("合併提交 / Merge commit", result["mergeCommit"]["oid"])


def mentions(message, key):
    return re.search(rf"(?<![\w-]){re.escape(key)}(?![\w-])", message)


def review_commits(args):
    result = subprocess.run(["git", "log", "-z", "--format=%H %B", "--end-of-options",
                             args.base + "..HEAD"], capture_output=True, text=True, check=True)
    return ", ".join(row.partition(" ")[0] for row in result.stdout.split("\0")
                     if mentions(row.partition(" ")[2], args.ticket))


def post_target(flow, args, repo, body, legacy, pr):
    key = args.ticket
    description = pr["body"] or ""
    multi = flow.multiple(description)
    label = flow.form_ticket(body)
    if (multi or label) and label != key:
        raise ValueError(f"{key} 審查票號不符 / Expected Ticket: {key}")
    if multi:
        if key not in flow.declared_tickets(description):
            raise ValueError(f"{key} 未列在 PR / Ticket absent from PR")
        if legacy:
            flow.parse_form(body)
        description = next(line for line in description.splitlines()
                           if key in flow.declared_tickets(line))
    if repo in (None, flow.RIVENDELL):
        return flow.tickets.lookup(flow.tickets.read_tickets(), key)["number"]
    issue = flow.body_issue(description)
    if multi and not issue:
        raise ValueError(f"{key} 缺少議題 / Missing issue reference")
    return issue


def release_only(message, sha, *, git_dir=None):
    if not RELEASE.match(message) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
        return False
    try:
        # Include both sides of renames and compare merges with every parent.
        kwargs = {"cwd": git_dir} if git_dir is not None else {}
        result = subprocess.run(
            ["git", "diff-tree", "--root", "-m", "-r", "--no-renames", "--no-commit-id",
             "--name-only", "-z", sha, "--"],
            capture_output=True, check=True, env=dict(os.environ, GIT_NO_LAZY_FETCH="1"),
            **kwargs,
        )
        paths = result.stdout.decode().split("\0")
        return paths[-1] == "" and set(paths[:-1]) <= RELEASE_FILES
    except (OSError, subprocess.CalledProcessError, UnicodeError):
        return False


def clean_merge(entry, *, git_dir=None):
    parents = entry.get("parents", [])
    if len(parents) != 2:
        return False
    try:
        kwargs = {"cwd": git_dir} if git_dir is not None else {}
        result = subprocess.run(["git", "merge-tree", "--write-tree", *(p["sha"] for p in parents)],
                                capture_output=True, text=True, env=dict(os.environ, GIT_NO_LAZY_FETCH="1"),
                                **kwargs)
        return result.returncode == 0 and result.stdout.strip() == entry["commit"]["tree"]["sha"]
    except (OSError, KeyError, UnicodeError):
        return False


def exempt(entry, git_dir):
    if len(entry.get("parents", [])) >= 2:
        return clean_merge(entry, git_dir=git_dir)
    return release_only(entry["commit"]["message"], entry["sha"], git_dir=git_dir)


def uncovered(entries, commit, git_dir):
    by_sha = {entry["sha"]: entry for entry in entries}
    reached = set()
    pending = [commit]
    while pending:
        sha = pending.pop()
        if sha in reached or sha not in by_sha:
            continue
        reached.add(sha)
        pending.extend(parent["sha"] for parent in by_sha[sha].get("parents", []))
    return [entry for entry in entries if entry["sha"] not in reached and not exempt(entry, git_dir)]


def check_coverage(entries, commit, reviewer, key, multi, git_dir):
    missing = uncovered(entries, commit, git_dir)
    if multi:
        missing = [entry for entry in missing if mentions(entry["commit"]["message"], key)]
    if missing or not any(entry["sha"] == commit for entry in entries):
        details = "、".join(entry["sha"] + " " + entry["commit"]["message"].partition("\n")[0]
                           for entry in missing)
        raise ValueError(f"{key} 審查者 {reviewer} 已讀 {commit}，"
                         + (f"尚未審查：{details}" if details else "該提交不在 PR 中"))


def group(flow, pr, body_names, entries, *, git_dir=None):
    groups = {key: (set(), []) for key in sorted(flow.declared_tickets(pr["body"]))}
    errors = []
    if not body_names:
        errors.append("缺少 PR 作者 / Missing PR writers")
    for entry in entries:
        commit = entry["commit"]
        message = commit["message"]
        if exempt(entry, git_dir):
            continue
        ref = entry["sha"][:7] + " " + message.partition("\n")[0]
        keys = [key for key in groups if mentions(message, key)]
        if not keys:
            errors.append(f"缺少票號 / Missing ticket: {ref}")
            continue
        try:
            names = flow.commit_writers(message)
        except ValueError:
            names = set()
        if not names:
            errors.append(f"{keys} 作者不明 / Missing or unknown writer: {ref}")
        for key in keys:
            groups[key][0].update(names)
            groups[key][1].append(entry)
    # A writer listed only in the body has no narrower attribution.
    unknown = body_names.difference(*(names for names, _ in groups.values()))
    for key, (names, commits) in groups.items():
        names.update(unknown)
        if not commits:
            errors.append(f"{key} 沒有提交 / No commits")
    if errors:
        raise TicketFailure("\n".join(f"{', '.join(groups)} {error}" for error in errors))
    return groups


def require_reviews(flow, pr_number, ids, report=None, *, git_dir=None):
    """Verify that a pull request has every review required to merge."""
    scope = ", ".join(ids)
    notify = report or (lambda _message: None)
    try:
        number = str(pr_number)
        pr = flow.pull(number, ids, merging=True)
        repo = flow.tickets.gh_json(["repo", "view", "--json", "defaultBranchRef"])
        ref = repo.get("defaultBranchRef") if isinstance(repo, dict) else None
        default = ref.get("name") if isinstance(ref, dict) else None
        base = pr.get("baseRefName")
        if not isinstance(default, str) or not default or base != default:
            raise ValueError(
                f"PR #{number} 的目標分支「{base or '未知'}」必須是儲存庫的預設分支「{default or '未知'}」"
            )
        notify("PR 與票號通過 / PR and ticket passed")
        entries = flow.pull_entries(number, pr)
        groups = flow.writers(number, pr, git_dir=git_dir, entries=entries)
        multi = len(ids) > 1
        if not multi:
            groups = {ids[0]: groups}
        notify("作者已確認 / Writers identified")
        comments = list(flow.pages(f"{flow.tickets.ISSUES}/{number}/comments"))
        failures = []
        for key, (names, commits) in groups.items():
            def progress(message):
                notify(f"{key} {message}" if multi else message)
            try:
                reviews(flow, key, names, commits, comments, progress, multi, entries=entries,
                        created=pr.get("createdAt"), git_dir=git_dir)
            except ValueError as exc:
                if not multi:
                    raise
                failures.append(f"{key} {exc}")
                progress(f"未通過 / Failed: {exc}")
        if failures:
            raise TicketFailure("\n".join(failures))
        return pr["headRefOid"]
    except ValueError as exc:
        if not isinstance(exc, TicketFailure):
            raise TicketFailure(f"{scope} {exc}") from None
        raise


def merge_checks(flow, args, ids, report):
    return require_reviews(flow, args.pr, ids, report)
