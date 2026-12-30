"""Create a ticket-linked release commit and annotated tag."""

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

if __package__:
    from . import check_version, release_guard, release_safety, tickets
else:
    import check_version
    import release_guard
    import release_safety
    import tickets


ROOT = Path(__file__).resolve().parents[1]
FILES = ("VERSION", "CHANGELOG.md", "docs/development/deliveries.md")
SEMVER = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
TICKET = re.compile(r"RIV-\d{3,}")
REVIEW_TIMEOUT_SECONDS = 60.0


@dataclass(frozen=True)
class ReviewState:
    branch: str
    pr_number: int
    commit: str


@dataclass(frozen=True)
class ReleasePlan:
    version: str
    section: str
    block: str
    old: dict
    new: dict
    selected: list
    review: ReviewState
    superseded_versions: tuple


def git(*args):
    timeout = tickets.remaining_deadline()
    run_kwargs = {"timeout": timeout} if timeout is not None else {}
    try:
        result = subprocess.run(
            ["git", *args], cwd=ROOT, text=True, encoding="utf-8", capture_output=True, **run_kwargs,
        )
    except subprocess.TimeoutExpired as exc:
        command = args[0] if args else "git"
        raise tickets.GhTimeoutError(f"git {command} timed out") from exc
    if result.returncode:
        raise ValueError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout if check_version.is_nul_command(args) else result.stdout.strip()


def ticket_hash(text, ticket):
    # Prefer a commit in the issue note over a subject match.
    note = re.search(r"(?:^|; )commit ([0-9a-f]{7,40})\b", text, re.M)
    if note:
        return note.group(1)[:7]
    for row in git("log", "--format=%h %s", "HEAD").splitlines():
        short_hash, _, subject = row.partition(" ")
        if re.search(rf"(?<![\w-]){re.escape(ticket)}(?!\d)", subject):
            return short_hash
    return ""


def find_open_pr(ticket_ids):
    scope = ", ".join(ticket_ids)
    branch = git("branch", "--show-current")
    if not branch:
        raise ValueError(f"{scope} 目前不在分支上，找不到開啟中的 PR / Not on a branch; no open pull request")
    prs = tickets.gh_json(["pr", "list", "--head", branch, "--state", "open", "--json", "number"])
    if not isinstance(prs, list):
        raise tickets.TicketsUnreadable("PR 清單資料格式錯誤 / Invalid PR list response")
    if not prs:
        raise ValueError(
            f"{scope} 分支 {branch} 沒有開啟中的 PR（PR 未開啟） / "
            f"No open pull request for branch {branch}"
        )
    if len(prs) > 1:
        raise ValueError(f"{scope} 分支 {branch} 有多筆開啟中的 PR / Multiple open pull requests for branch {branch}")
    entry = prs[0]
    if not isinstance(entry, dict) or not isinstance(entry.get("number"), int) or isinstance(entry.get("number"), bool):
        raise tickets.TicketsUnreadable("PR 編號資料格式錯誤 / Invalid PR number response")
    return branch, entry["number"]


def require_clean_product_files(ticket_ids, ignore_paths=()):
    ignored = set(ignore_paths)
    dirty = set()
    for extra in ((), ("--cached",)):
        for path in check_version.git_nul(git, "diff", *extra, "--no-renames", "--name-only"):
            if path not in ignored and check_version.is_product_file(path):
                dirty.add(path)
    for path in check_version.git_nul(git, "ls-files", "--others", "--exclude-standard"):
        if path not in ignored and check_version.is_product_file(path):
            dirty.add(path)
    if dirty:
        scope = ", ".join(ticket_ids)
        names = ", ".join(sorted(dirty))
        raise ValueError(
            f"{scope} 有尚未提交的產品檔案變更：{names}，請先提交或清理 / "
            f"Uncommitted product file changes: {names}; commit or discard them first"
        )


def require_branch_reviews(ticket_ids):
    if __package__:
        from . import pr_flow, pr_flow_branch
    else:
        import pr_flow
        import pr_flow_branch
    branch, pr_number = find_open_pr(ticket_ids)
    pr_head = pr_flow_branch.require_reviews(pr_flow, pr_number, ticket_ids, git_dir=ROOT)
    current_branch = git("branch", "--show-current")
    if current_branch != branch:
        scope = ", ".join(ticket_ids)
        raise ValueError(
            f"{scope} 目前分支已變更（原本 {branch}，現在 {current_branch or 'detached HEAD'}），"
            f"拒絕發布 / Branch changed during review check (expected {branch}, "
            f"got {current_branch or 'detached HEAD'})"
        )
    local_head = git("rev-parse", "HEAD")
    if local_head != pr_head:
        scope = ", ".join(ticket_ids)
        raise ValueError(
            f"{scope} 本機分支 HEAD ({local_head[:7]}) 與 PR #{pr_number} 最新提交 ({pr_head[:7]}) 不同，"
            f"請先推送或更新分支 / Local HEAD ({local_head[:7]}) does not match PR #{pr_number} head "
            f"({pr_head[:7]}); push or update the branch first"
        )
    return ReviewState(branch=branch, pr_number=pr_number, commit=pr_head)


def require_regular_release_files(ticket_ids):
    scope = ", ".join(ticket_ids)
    for name in FILES:
        if (ROOT / name).is_symlink():
            raise ValueError(
                f"{scope} 發布檔案 {name} 是符號連結，拒絕發布 / "
                f"Release file {name} is a symbolic link; release refused"
            )


def unlink_quietly(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def cleanup_temp_files(paths):
    for path in list(paths):
        unlink_quietly(path)


def write_temp_file(target, text, label):
    target_stat = os.lstat(target)
    if stat.S_ISLNK(target_stat.st_mode):
        raise ValueError(
            f"發布檔案 {label} 是符號連結，拒絕寫入 / "
            f"Release file {label} is a symbolic link; write refused"
        )
    mode = stat.S_IMODE(target_stat.st_mode)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.release-",
        suffix=".tmp",
        dir=target.parent,
    )
    tmp_path = Path(tmp_name)
    try:
        try:
            handle = os.fdopen(fd, "w", encoding="utf-8")
        except BaseException:
            os.close(fd)
            raise
        with handle:
            handle.write(text)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
        if tmp_path.read_text(encoding="utf-8") != text:
            raise ValueError(
                f"發布檔案暫存寫入驗證失敗：{label} / "
                f"Write verification failed: {label}"
            )
        return tmp_path
    except BaseException:
        unlink_quietly(tmp_path)
        raise


def _check_selected_body(rows, row, version):
    raw_bodies = getattr(rows, "raw_bodies", None)
    if raw_bodies is None and ("zh" not in row or "module" not in row):
        return
    raw_body = raw_bodies.get(row.get("number")) if raw_bodies is not None else None
    tickets.replace_version_line(raw_body, row, version)


def verify_local_before_write(ticket_ids, review, old, *, version=None, ignore_paths=()):
    scope = ", ".join(ticket_ids)
    if version is not None and subprocess.run(
        ["git", "show-ref", "--verify", "--quiet", f"refs/tags/v{version}"],
        cwd=ROOT,
    ).returncode == 0:
        raise ValueError(
            f"{scope} 標籤 v{version} 已存在，未寫入任何檔案；請重新執行發布以取得下一個版本號 / "
            f"Tag v{version} already exists; nothing written; run release again to take the next version number"
        )
    current_branch = git("branch", "--show-current")
    if current_branch != review.branch:
        raise ValueError(
            f"{scope} 目前分支已變更（原本 {review.branch}，現在 {current_branch or 'detached HEAD'}），"
            f"拒絕發布 / Branch changed before write (expected {review.branch}, "
            f"got {current_branch or 'detached HEAD'})"
        )
    current_head = git("rev-parse", "HEAD")
    if current_head != review.commit:
        raise ValueError(
            f"{scope} 本機分支 HEAD 已從已審查提交 {review.commit[:7]} 變更為 {current_head[:7]}，"
            f"拒絕發布 / Local HEAD changed from reviewed commit {review.commit[:7]} "
            f"to {current_head[:7]}"
        )
    require_clean_product_files(ticket_ids, ignore_paths=ignore_paths)
    staged = check_version.git_nul(git, "diff", "--cached", "--no-renames", "--name-only", "--", *FILES, "TODOS.md")
    if staged:
        names = ", ".join(staged)
        raise ValueError(
            f"{scope} 發布檔案有尚未提交的暫存變更：{names} / "
            f"Release files have staged changes: {names}"
        )
    require_regular_release_files(ticket_ids)
    for name in FILES:
        try:
            current_text = (ROOT / name).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(
                f"{scope} 發布檔案 {name} 在安全測試後無法讀取：{exc} / "
                f"Release file {name} could not be read before write: {exc}"
            ) from None
        if current_text != old[name]:
            raise ValueError(
                f"{scope} 發布檔案 {name} 在安全測試期間被修改，拒絕發布 / "
                f"Release file {name} changed after prepare; release refused"
            )


def restore_written_files(written, old, new):
    kept = []
    for name in FILES:
        path = ROOT / name
        if path.is_symlink():
            kept.append(name)
            continue
        try:
            current_text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            kept.append(name)
            continue
        if name in written and current_text == new[name]:
            tmp_path = None
            try:
                tmp_path = write_temp_file(path, old[name], name)
                if path.is_symlink():
                    kept.append(name)
                else:
                    latest_text = path.read_text(encoding="utf-8")
                    if latest_text == new[name]:
                        os.replace(tmp_path, path)
                        tmp_path = None
                    elif latest_text != old[name]:
                        kept.append(name)
            except (OSError, UnicodeDecodeError, ValueError):
                kept.append(name)
            finally:
                if tmp_path is not None:
                    unlink_quietly(tmp_path)
        elif current_text != old[name]:
            kept.append(name)
    return kept


def read_git_blob(rev, path, ticket):
    return release_guard.read_git_blob(ROOT, rev, path, ticket)


def parse_delivery_blocks(text, label_zh, label_en, scope):
    return release_guard.parse_delivery_blocks(text, label_zh, label_en, scope)


def parse_origin_deliveries(text, origin_version, ticket):
    return release_guard.parse_origin_deliveries(text, origin_version, ticket)


def verify_supersede(ticket, old_version, fetched, reviewed_commit="HEAD", origin_main=None, origin_state=None):
    if origin_main is None:
        origin_main = release_guard.resolve_origin_main(ROOT, ticket, fetch=not fetched, git_fn=git)
    old_tag = f"v{old_version}"
    try:
        old_commit = git("rev-parse", "--verify", f"refs/tags/{old_tag}^{{commit}}")
    except ValueError:
        raise ValueError(f"{ticket} 找不到舊版本標籤 {old_tag} / Tag {old_tag} not found") from None
    in_branch = subprocess.run(
        ["git", "merge-base", "--is-ancestor", old_commit, reviewed_commit],
        cwd=ROOT, text=True, capture_output=True,
    )
    if in_branch.returncode != 0:
        raise ValueError(f"{ticket} 舊版本 {old_tag} 不在目前分支上 / Tag {old_tag} is not on the current branch")
    release_guard.check_old_version_not_in_origin_main(
        ROOT,
        ticket,
        old_version,
        old_commit=old_commit,
        origin_main=origin_main,
        git_fn=git,
        origin_state=origin_state,
    )
    changed = check_version.git_nul(git, "diff", "--no-renames", "--name-only", f"{old_commit}..{reviewed_commit}")
    if not check_version.has_product_changes(changed):
        raise ValueError(
            f"{ticket} 在舊版本 {old_tag} 之後沒有產品程式碼變更 / "
            f"No product file changed after {old_tag}"
        )
    return origin_main


def parse_commit_hash(commit_output):
    first_line = commit_output.splitlines()[0] if commit_output else ""
    match = re.match(r"^\[.*?\s([0-9a-f]{7,40})\] release:", first_line)
    if match:
        return git("rev-parse", "--verify", f"{match.group(1)}^{{commit}}")
    return git("rev-parse", "HEAD")


def verify_release_commit(ticket_ids, release_commit, reviewed_commit):
    scope = ", ".join(ticket_ids)
    parent_parts = git("rev-list", "--parents", "-n", "1", release_commit).split()
    parents = parent_parts[1:] if len(parent_parts) > 1 else []
    if not parent_parts or parent_parts[0] != release_commit or parents != [reviewed_commit]:
        parent_desc = ", ".join(parent[:7] for parent in parents) if parents else "none"
        raise ValueError(
            f"{scope} 發布提交 {release_commit[:7]} ({release_commit}) 的父提交為 {parent_desc}，"
            f"不是已審查提交 {reviewed_commit[:7]}；未建立標籤、未寫入 GitHub、也未移動分支，"
            f"請檢查提交 {release_commit} / "
            f"Release commit {release_commit[:7]} ({release_commit}) has parent {parent_desc}, "
            f"not reviewed commit {reviewed_commit[:7]}; no tag created, nothing written to GitHub, "
            f"branch not moved; inspect commit {release_commit}"
        )
    committed_files = set(check_version.git_nul(
        git, "diff-tree", "--no-commit-id", "--name-only", "--no-renames", "-r", release_commit,
    ))
    if committed_files != set(FILES):
        detail = ", ".join(sorted(committed_files)) or "none"
        raise ValueError(
            f"{scope} 發布提交 {release_commit[:7]} ({release_commit}) 包含非預期的檔案變更（{detail}）；"
            f"未建立標籤、未寫入 GitHub、也未移動分支，請檢查提交 {release_commit} / "
            f"Release commit {release_commit[:7]} ({release_commit}) changed unexpected files ({detail}); "
            f"no tag created, nothing written to GitHub, branch not moved; inspect commit {release_commit}"
        )


def mark_changelog_not_shipped(changelog, old_version, new_version):
    match = re.search(rf"(?m)^## {re.escape(old_version)}(?:\s|$)[^\n]*$", changelog)
    if not match:
        raise ValueError(f"CHANGELOG.md 找不到舊版本段落 {old_version} / CHANGELOG.md missing ## {old_version}")
    next_heading = re.search(r"(?m)^## ", changelog[match.end():])
    end = match.end() + next_heading.start() if next_heading else len(changelog)
    body = changelog[match.end():end].strip()
    note = f"此版本未上線，由 {new_version} 取代。"
    new_body = f"\n\n{note}\n\n{body}" if body else f"\n\n{note}"
    tail = "\n\n" + changelog[end:].lstrip("\n") if end < len(changelog) else "\n"
    return changelog[:match.end()] + new_body + tail


def _release_commit_hint(version):
    try:
        return git("rev-parse", "--short", f"refs/tags/v{version}^{{commit}}")
    except ValueError:
        return "<commit>"


def check_unrecorded_release(ticket, origin_records, branch_records):
    matches = []
    for source_zh, source_en, records in (
        ("origin/main", "origin/main", origin_records),
        ("目前分支", "current branch", branch_records),
    ):
        for record in records:
            if ticket in record["work_ids"] and record.get("not_shipped") is not True:
                matches.append((len(matches), record, source_zh, source_en))
    if not matches:
        return
    _, latest, source_zh, source_en = max(
        matches,
        key=lambda item: (
            (1, tuple(int(part) for part in item[1]["version"].split(".")), item[0])
            if SEMVER.fullmatch(item[1]["version"])
            else (0, (), item[0])
        ),
    )
    recorded_version = latest["version"]
    commit_hint = _release_commit_hint(recorded_version)
    command = f"python3 scripts/tickets.py mark-released {ticket} {recorded_version} {commit_hint}"
    raise ValueError(
        f"{ticket} 在 {source_zh} 的交付紀錄已有未標記未上線的版本 {recorded_version}，"
        f"代表該次發布更新票單失敗，拒絕再次發布；請先執行：{command} / "
        f"{ticket} is already named in {source_en} delivery records for version {recorded_version} "
        f"(not marked not_shipped); the issue update of that release failed; run: {command}"
    )


def read_tagged_delivery_work_ids(old_version, superseded_tickets):
    scope = ", ".join(superseded_tickets)
    old_tag = f"v{old_version}"
    try:
        old_commit = git("rev-parse", "--verify", f"refs/tags/{old_tag}^{{commit}}")
    except ValueError:
        raise ValueError(f"{scope} 找不到舊版本標籤 {old_tag} / Tag {old_tag} not found") from None
    tagged_text = release_guard.read_git_blob(
        ROOT,
        old_commit,
        "docs/development/deliveries.md",
        scope,
        source_zh=f"標籤 {old_tag}",
        source_en=f"tag {old_tag}",
    )
    parsed = parse_delivery_blocks(
        tagged_text,
        f"標籤 {old_tag} 的 docs/development/deliveries.md",
        f"tag {old_tag} docs/development/deliveries.md",
        scope,
    )
    matches = [record for _, record in parsed if record["version"] == old_version]
    if not matches:
        raise ValueError(
            f"標籤 {old_tag} 的交付紀錄找不到舊版本 {old_version}（票號：{scope}） / "
            f"tag {old_tag} deliveries.md missing old version {old_version} for {scope}"
        )
    if len(matches) > 1:
        involved = ", ".join(dict.fromkeys([
            *superseded_tickets,
            *(ticket_id for record in matches for ticket_id in record["work_ids"]),
        ]))
        raise ValueError(
            f"標籤 {old_tag} 的交付紀錄有 {len(matches)} 筆舊版本 {old_version}（票號：{involved}），拒絕重標 / "
            f"tag {old_tag} deliveries.md has {len(matches)} records for old version {old_version} ({involved})"
        )
    return matches[0]["work_ids"]


def mark_delivery_not_shipped(
    deliveries, old_version, superseded_tickets, release_tickets=None, tagged_work_ids=None,
):
    if release_tickets is None:
        release_tickets = superseded_tickets
    scope = ", ".join(superseded_tickets)
    parsed = parse_delivery_blocks(
        deliveries,
        "docs/development/deliveries.md",
        "docs/development/deliveries.md",
        scope,
    )
    matches = [(match, record) for match, record in parsed if record["version"] == old_version]
    if not matches:
        raise ValueError(
            f"交付紀錄找不到舊版本 {old_version}（票號：{scope}） / "
            f"deliveries.md missing old version {old_version} for {scope}"
        )
    if len(matches) > 1:
        involved = ", ".join(dict.fromkeys([
            *superseded_tickets,
            *(ticket_id for _, record in matches for ticket_id in record["work_ids"]),
        ]))
        raise ValueError(
            f"交付紀錄有 {len(matches)} 筆舊版本 {old_version}（票號：{involved}），拒絕重標 / "
            f"deliveries.md has {len(matches)} records for old version {old_version} ({involved})"
        )
    target_match, target_record = matches[0]
    branch_work_ids = target_record["work_ids"]
    if tagged_work_ids is not None:
        if set(branch_work_ids) != set(tagged_work_ids):
            branch_text = ", ".join(dict.fromkeys(branch_work_ids)) or "無"
            tagged_text = ", ".join(dict.fromkeys(tagged_work_ids)) or "無"
            raise ValueError(
                f"分支交付紀錄的舊版本 {old_version} 票號（{branch_text}）"
                f"與標籤 v{old_version} 紀錄（{tagged_text}）不符，拒絕取代 / "
                f"Branch deliveries.md record for {old_version} ({branch_text}) does not match "
                f"tag v{old_version} record ({tagged_text}); supersede refused"
            )
        work_ids = tagged_work_ids
    else:
        work_ids = branch_work_ids
    missing = [ticket_id for ticket_id in superseded_tickets if ticket_id not in work_ids]
    if missing:
        missing_text = ", ".join(missing)
        recorded_text = ", ".join(dict.fromkeys(work_ids)) or "無"
        raise ValueError(
            f"交付紀錄的舊版本 {old_version} 未包含被取代票號 {missing_text}（紀錄內為：{recorded_text}） / "
            f"deliveries.md record for {old_version} is missing superseded tickets {missing_text} "
            f"(has {recorded_text})"
        )
    release_set = set(release_tickets)
    extra = list(dict.fromkeys(ticket_id for ticket_id in work_ids if ticket_id not in release_set))
    if extra:
        extra_text = ", ".join(extra)
        release_text = ", ".join(release_tickets)
        raise ValueError(
            f"交付紀錄的舊版本 {old_version} 包含未在本次發布中的票號 {extra_text}（本次發布：{release_text}），"
            f"否則該票號會保留未上線版本 / "
            f"deliveries.md record for {old_version} also names tickets not in this release: "
            f"{extra_text} (release has {release_text})"
        )
    target_record["not_shipped"] = True
    replacement = "```json\n" + json.dumps(target_record, ensure_ascii=False, indent=2) + "\n```"
    return deliveries[:target_match.start()] + replacement + deliveries[target_match.end():]


def plan_release(args):
    if len(set(args.ticket)) != len(args.ticket):
        raise ValueError("Duplicate ticket ID")
    scope = ", ".join(args.ticket)
    staged = check_version.git_nul(git, "diff", "--cached", "--no-renames", "--name-only", "--", *FILES, "TODOS.md")
    if staged:
        raise ValueError(f"Release files have staged changes: {', '.join(staged)}")
    require_regular_release_files(args.ticket)
    old = {name: (ROOT / name).read_text(encoding="utf-8") for name in FILES}
    previous = old["VERSION"].strip()
    if not SEMVER.fullmatch(previous):
        raise ValueError(f"{scope} VERSION 格式錯誤，須為 MAJOR.MINOR.PATCH / VERSION must use MAJOR.MINOR.PATCH")
    major, minor, patch = map(int, previous.split("."))
    version = f"{major}.{minor + 1}.0" if args.kind == "feature" else f"{major}.{minor}.{patch + 1}"
    if subprocess.run(["git", "show-ref", "--verify", "--quiet", f"refs/tags/v{version}"],
                      cwd=ROOT).returncode == 0:
        raise ValueError(
            f"{scope} 標籤 v{version} 已存在，未寫入任何檔案；請重新執行發布以取得下一個版本號 / "
            f"Tag v{version} already exists; nothing written; run release again to take the next version number"
        )

    rows = tickets.read_tickets()
    selected = [tickets.lookup(rows, key) for key in args.ticket]
    tickets.require_complete(rows)
    require_clean_product_files(args.ticket)
    review = require_branch_reviews(args.ticket)
    origin_main = release_guard.resolve_origin_main(ROOT, scope, fetch=True, git_fn=git)
    origin_state = release_guard.read_origin_main_state(ROOT, origin_main, scope)
    _, _, origin_records = origin_state
    branch_records = [
        record
        for _, record in parse_delivery_blocks(
            old["docs/development/deliveries.md"],
            "docs/development/deliveries.md",
            "docs/development/deliveries.md",
            scope,
        )
    ]
    bullets = []
    superseded_versions = set()
    superseded_tickets = []
    for row in selected:
        ticket = row["id"]
        if row["status"] not in tickets.ACTIVE:
            raise ValueError(f"{ticket} is closed")
        if row["version"] != "-" and not tickets.older(row["version"], version):
            raise ValueError(f"{ticket} has version {row['version']}, which is not older than {version}")
        if row["version"] == "-":
            check_unrecorded_release(ticket, origin_records, branch_records)
        if not tickets.releasable(row):
            verify_supersede(
                ticket,
                row["version"],
                True,
                review.commit,
                origin_main=origin_main,
                origin_state=origin_state,
            )
            superseded_versions.add(row["version"])
            superseded_tickets.append(ticket)
        short_hash = ticket_hash(row["note"], ticket)
        bullets.append("- " + tickets.heading(row) + (f" ({short_hash})" if short_hash else ""))
    if len(superseded_versions) > 1:
        names = ", ".join(sorted(superseded_versions))
        raise ValueError(
            f"不能在同一次發布同時取代多個未上線版本：{names} / "
            f"Cannot supersede multiple unshipped versions: {names}"
        )
    superseded_version = next(iter(superseded_versions), None)
    release_guard.check_version_not_in_origin_main(
        ROOT,
        scope,
        version,
        origin_main=origin_main,
        origin_state=origin_state,
    )

    changelog = old["CHANGELOG.md"]
    if superseded_version:
        changelog = mark_changelog_not_shipped(changelog, superseded_version, version)
    match = re.search(r"(?m)^## Unreleased\s*$", changelog)
    if not match:
        raise ValueError("CHANGELOG.md needs ## Unreleased")
    next_heading = re.search(r"(?m)^## ", changelog[match.end():])
    end = match.end() + next_heading.start() if next_heading else len(changelog)
    unreleased = changelog[match.end():end].strip()
    today = datetime.now().astimezone().date().isoformat()
    section = f"## {version} — {args.title} — {today}\n\n" + "\n".join(bullets)
    if unreleased:
        section += "\n" + unreleased
    changelog = changelog[:match.end()] + "\n\n" + section + "\n\n" + changelog[end:].lstrip("\n")

    release_meta = {
        "previous_version": previous,
        "kind": "minor" if args.kind == "feature" else "patch",
        "requirement_source": selected[0]["url"],
    }
    if superseded_version:
        release_meta["supersedes"] = superseded_version
    delivery = {
        "id": f"{args.ticket[0].lower()}-{today[5:7]}{today[8:10]}",
        "title": args.title, "version": version, "delivered_on": today,
        "verified_on": None, "work_ids": args.ticket, "sources": [row["url"] for row in selected],
        "deployments": ([{"environment": "local-development", "deployed_on": today,
                         "evidence": args.deployed}] if args.deployed else []),
        "release": release_meta,
    }
    block = "```json\n" + json.dumps(delivery, ensure_ascii=False, indent=2) + "\n```"
    deliveries_base = old["docs/development/deliveries.md"]
    if superseded_version:
        tagged_work_ids = read_tagged_delivery_work_ids(superseded_version, superseded_tickets)
        deliveries_base = mark_delivery_not_shipped(
            deliveries_base,
            superseded_version,
            superseded_tickets,
            args.ticket,
            tagged_work_ids=tagged_work_ids,
        )
    deliveries = deliveries_base.rstrip() + "\n\n" + block + "\n"
    for row in selected:
        tickets.check_released(row, version, deliveries)
        _check_selected_body(rows, row, version)
    new = {"VERSION": version + "\n", "CHANGELOG.md": changelog,
           "docs/development/deliveries.md": deliveries}
    if any(new[name] == old[name] for name in FILES):
        raise ValueError("A release file did not change")
    return ReleasePlan(
        version=version,
        section=section,
        block=block,
        old=old,
        new=new,
        selected=selected,
        review=review,
        superseded_versions=tuple(sorted(superseded_versions)),
    )


def plan_release_in_lock(args, *, timeout=None):
    limit = REVIEW_TIMEOUT_SECONDS if timeout is None else timeout
    try:
        with tickets.gh_deadline(limit):
            return plan_release(args)
    except tickets.GhTimeoutError:
        seconds_text = f"{limit:g}"
        raise tickets.TicketsUnreadable(
            f"發布鎖定內同步與讀取逾時（超過 {seconds_text} 秒），已釋放鎖定且未寫入任何檔案 / "
            f"Release lock network read timed out after {seconds_text}s; lock released and nothing written"
        ) from None


def _ticket_plan_state(selected):
    return tuple((row["id"], row.get("number"), row["version"], row["status"]) for row in selected)


def compare_plans(ticket_ids, first, second):
    changes = []
    if first.review.commit != second.review.commit:
        changes.append(
            f"已審查提交（{first.review.commit[:7]} -> {second.review.commit[:7]}） / reviewed commit"
        )
    if first.review.branch != second.review.branch:
        changes.append(f"分支（{first.review.branch} -> {second.review.branch}） / branch")
    if first.review.pr_number != second.review.pr_number:
        changes.append(f"PR 編號（#{first.review.pr_number} -> #{second.review.pr_number}） / PR number")
    if first.version != second.version:
        changes.append(f"版本號（{first.version} -> {second.version}） / version")
    if _ticket_plan_state(first.selected) != _ticket_plan_state(second.selected):
        changes.append("票單狀態或版本 / selected tickets")
    if first.superseded_versions != second.superseded_versions:
        before_sup = ", ".join(first.superseded_versions) or "無"
        after_sup = ", ".join(second.superseded_versions) or "無"
        changes.append(f"被取代版本（{before_sup} -> {after_sup}） / superseded versions")
    for name in FILES:
        if first.new[name] != second.new[name]:
            changes.append(f"發布檔案 {name} / release file {name}")
    if changes:
        scope = ", ".join(ticket_ids)
        detail = "、".join(changes)
        raise ValueError(
            f"{scope} 發布計畫在安全測試或等待鎖定期間已變更（{detail}），"
            f"未寫入任何檔案，請重新執行發布 / "
            f"Release plan changed before write ({detail}); nothing written; a new run is needed"
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ticket", action="append", required=True, type=lambda value: value if TICKET.fullmatch(value) else parser.error("ticket must be RIV-NNN"))
    parser.add_argument("--kind", choices=("feature", "fix"), required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--deployed")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        plan = plan_release(args)
        release_safety.require_pass(ROOT, git)
        if args.dry_run:
            print(plan.version, plan.section, plan.block, sep="\n\n")
            return 0
        with release_guard.acquire_release_lock(ROOT, args.ticket, git_fn=git):
            second_plan = plan_release_in_lock(args)
            compare_plans(args.ticket, plan, second_plan)
            require_regular_release_files(args.ticket)
            staged_temps = {}
            try:
                for name in FILES:
                    staged_temps[name] = write_temp_file(ROOT / name, second_plan.new[name], name)
                temp_relpaths = tuple(path.relative_to(ROOT).as_posix() for path in staged_temps.values())
                verify_local_before_write(
                    args.ticket,
                    second_plan.review,
                    plan.old,
                    version=second_plan.version,
                    ignore_paths=temp_relpaths,
                )
                replaced = set()
                try:
                    for name in FILES:
                        os.replace(staged_temps[name], ROOT / name)
                        staged_temps.pop(name, None)
                        replaced.add(name)
                except OSError as exc:
                    cleanup_temp_files(staged_temps.values())
                    staged_temps.clear()
                    kept = restore_written_files(replaced, plan.old, second_plan.new)
                    if kept:
                        names = ", ".join(kept)
                        raise ValueError(
                            f"{exc}；下列檔案內容已變更或無法復原，未覆寫：{names} / "
                            f"{exc}; left files untouched because content differed or could not be restored: {names}"
                        ) from None
                    raise
            finally:
                cleanup_temp_files(staged_temps.values())
            commit_output = git(
                "commit", "--only", "-m", f"release: {second_plan.version} — {args.title}", "--", *FILES,
            )
            release_commit = parse_commit_hash(commit_output)
            verify_release_commit(args.ticket, release_commit, second_plan.review.commit)
            git("tag", "-a", f"v{second_plan.version}", "-m", f"{second_plan.version} — {args.title}", release_commit)
        # From here the release commit and the tag exist. Each failure below gives
        # the recovery commands and exit 3; the release must not run again.
        commit = release_commit[:7] or f"v{second_plan.version}"  # the tag names the commit if the lookup below fails
        try:
            commit = git("rev-parse", "--short", release_commit)
            for row in second_plan.selected:
                tickets.released(row, second_plan.version, commit)
            tickets.export()
            if check_version.git_nul(git, "status", "--porcelain", "--no-renames", "--", "TODOS.md"):
                git("commit", "--only", "-m", f"docs: ticket snapshot after {second_plan.version}", "--", "TODOS.md")
        except (tickets.TicketsUnreadable, OSError, ValueError) as exc:
            ids = " ".join(row["id"] for row in second_plan.selected)
            print(f"版本 {second_plan.version} 已建立，但後續步驟失敗：{exc} / "
                  f"Release {second_plan.version} exists, but a later step failed: {exc}\n"
                  f"每張票執行（可重複執行）/ Run for each ticket, safe to repeat ({ids}): "
                  f"python3 scripts/tickets.py mark-released RIV-NNN {second_plan.version} {commit}\n"
                  f"然後 / Then: git commit --only -m 'docs: ticket snapshot after {second_plan.version}' -- TODOS.md",
                  file=sys.stderr)
            return 3
        print(f"已建立版本 {second_plan.version} / Created release {second_plan.version}")
        return 0
    except tickets.InvalidForm:
        print("票單不完整，已停止出版本", file=sys.stderr)
        return 1
    except tickets.TicketsUnreadable as exc:
        print(f"{', '.join(args.ticket)} 無法讀取 GitHub：{exc} / Tickets not readable: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"拒絕發布：{exc} / Release refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
