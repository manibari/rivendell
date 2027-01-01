"""Create a ticket-linked release commit and annotated tag."""

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

if __package__:
    from . import check_version, release_guard, release_ledger, release_safety, tickets
else:
    import check_version
    import release_guard
    import release_ledger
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


def git(*args, input_text=None, env=None):
    timeout = tickets.remaining_deadline()
    run_kwargs = {"timeout": timeout} if timeout is not None else {}
    if input_text is not None:
        run_kwargs["input"] = input_text
    if env is not None:
        run_kwargs["env"] = env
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


def git_bytes(*args, input_bytes=None):
    timeout = tickets.remaining_deadline()
    run_kwargs = {"timeout": timeout} if timeout is not None else {}
    if input_bytes is not None:
        run_kwargs["input"] = input_bytes
    try:
        result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, **run_kwargs)
    except subprocess.TimeoutExpired as exc:
        command = args[0] if args else "git"
        raise tickets.GhTimeoutError(f"git {command} timed out") from exc
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(detail or f"git {' '.join(args)} failed")
    return result.stdout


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


def validate_title(title):
    if not isinstance(title, str) or not title.strip() or title.splitlines() != [title]:
        raise ValueError(
            "標題不可為空白或包含換行 / Title must not be empty, whitespace-only, or contain line breaks"
        )


def require_clean_product_files(ticket_ids):
    dirty = set()
    for extra in ((), ("--cached",)):
        for path in check_version.git_nul(git, "diff", *extra, "--no-renames", "--name-only"):
            if check_version.is_product_file(path):
                dirty.add(path)
    for path in check_version.git_nul(git, "ls-files", "--others", "--exclude-standard"):
        if check_version.is_product_file(path):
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


def _check_selected_body(rows, row, version):
    raw_bodies = getattr(rows, "raw_bodies", None)
    if raw_bodies is None and ("zh" not in row or "module" not in row):
        return
    raw_body = raw_bodies.get(row.get("number")) if raw_bodies is not None else None
    tickets.replace_version_line(raw_body, row, version)


def verify_local_before_write(ticket_ids, review, old, *, version=None):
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
    require_clean_product_files(ticket_ids)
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


def _read_tree_modes(reviewed_commit, ticket_ids):
    scope = ", ".join(ticket_ids)
    output = git("ls-tree", "-z", reviewed_commit, "--", *FILES)
    modes = {}
    for entry in output.split("\0"):
        if not entry:
            continue
        meta, _, path = entry.partition("\t")
        parts = meta.split()
        if len(parts) != 3 or parts[1] != "blob" or parts[0] not in ("100644", "100755"):
            raise ValueError(
                f"{scope} 已審查提交中的發布檔案 {path} 不是一般檔案 / "
                f"Release file {path} in reviewed commit is not a regular file"
            )
        modes[path] = parts[0]
    missing = [name for name in FILES if name not in modes]
    if missing:
        names = ", ".join(missing)
        raise ValueError(
            f"{scope} 已審查提交缺少發布檔案：{names} / "
            f"Reviewed commit is missing release files: {names}"
        )
    return modes


def _build_release_objects(ticket_ids, plan, title):
    reviewed = plan.review.commit
    modes = _read_tree_modes(reviewed, ticket_ids)
    blobs = {
        name: git("hash-object", "-w", "--stdin", input_text=plan.new[name])
        for name in FILES
    }
    with tempfile.TemporaryDirectory(prefix="rivendell-release-index-") as tmpdir:
        index_env = {**os.environ, "GIT_INDEX_FILE": os.path.join(tmpdir, "index")}
        git("read-tree", reviewed, env=index_env)
        for name in FILES:
            git("update-index", "--cacheinfo", f"{modes[name]},{blobs[name]},{name}", env=index_env)
        tree_sha = git("write-tree", env=index_env)
    commit_msg = f"release: {plan.version} — {title}\n"
    release_commit = git("commit-tree", tree_sha, "-p", reviewed, input_text=commit_msg)
    tagger = git("var", "GIT_COMMITTER_IDENT")
    tag_text = (
        f"object {release_commit}\n"
        f"type commit\n"
        f"tag v{plan.version}\n"
        f"tagger {tagger}\n"
        f"\n"
        f"{plan.version} — {title}\n"
    )
    tag_object = git("mktag", input_text=tag_text)
    verify_release_commit(ticket_ids, release_commit, reviewed)
    return release_commit, tag_object, modes, blobs


def _publish_release_refs(ticket_ids, plan, title, release_commit, tag_object):
    transaction = (
        f"create refs/tags/v{plan.version} {tag_object}\n"
        f"update refs/heads/{plan.review.branch} {release_commit} {plan.review.commit}\n"
    )
    try:
        git("update-ref", "-m", f"release: {plan.version} — {title}", "--stdin", input_text=transaction)
    except ValueError as exc:
        scope = ", ".join(ticket_ids)
        raise ValueError(
            f"{scope} 無法原子建立標籤 v{plan.version} 與更新分支 {plan.review.branch}，未寫入任何變更：{exc} / "
            f"Atomic ref transaction failed for tag v{plan.version} and branch {plan.review.branch}; "
            f"nothing written: {exc}"
        ) from None


def _write_atomic(path, content, mode):
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        try:
            os.fchmod(fd, mode)
            handle = os.fdopen(fd, "w", encoding="utf-8")
        except BaseException:
            os.close(fd)
            raise
        with handle:
            handle.write(content)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def _sync_release_worktree(ticket_ids, old, new, modes, blobs):
    for name in FILES:
        git("update-index", "--cacheinfo", f"{modes[name]},{blobs[name]},{name}")
    kept = []
    for name in FILES:
        path = ROOT / name
        if path.is_symlink():
            kept.append(name)
            continue
        try:
            current_text, mode = release_guard.read_worktree_file(path)
        except (OSError, UnicodeDecodeError):
            kept.append(name)
            continue
        if current_text != old[name]:
            kept.append(name)
            continue
        _write_atomic(path, new[name], mode)
    if kept:
        scope = ", ".join(ticket_ids)
        names = ", ".join(kept)
        raise ValueError(
            f"{scope} 發布檔案在本地檢查後已變更，未覆寫：{names} / "
            f"Release files changed after local checks; left untouched: {names}"
        )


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


def verify_release_commit(ticket_ids, release_commit, reviewed_commit):
    return release_guard.verify_release_commit(
        ROOT, ticket_ids, release_commit, reviewed_commit, git_fn=git,
    )


def mark_changelog_not_shipped(changelog, old_version, new_version):
    return release_ledger.mark_changelog_not_shipped(changelog, old_version, new_version)


def _release_commit_hint(version):
    try:
        return git("rev-parse", "--short", f"refs/tags/v{version}^{{commit}}")
    except ValueError:
        return "<commit>"


def check_recorded_release(row, origin_records, branch_records, tag_records=(), tag_evidence=()):
    ticket = row["id"]
    issue_version = row["version"]
    superseded = {(old, key) for old, key, _ in tag_evidence}
    ledger_matches = []
    for source_zh, source_en, records, tagged in (
        ("origin/main", "origin/main", origin_records, None),
        ("目前分支", "current branch", branch_records, tag_evidence),
    ):
        for record in records:
            if ticket not in record["work_ids"]:
                continue
            if record.get("not_shipped") is True and release_guard._origin_records_supersede(
                records, None, ticket, record["version"], tagged=tagged,
            ):
                superseded.add((record["version"], ticket))
                continue
            ledger_matches.append((record, source_zh, source_en))
    matches = []
    for tag, record in tag_records:
        if ticket in record["work_ids"] and (record["version"], ticket) not in superseded:
            matches.append((len(matches), record, f"本地標籤 {tag}", f"local tag {tag}"))
    for match in ledger_matches:
        matches.append((len(matches), *match))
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
    if issue_version == recorded_version:
        return
    if (
        issue_version != "-"
        and SEMVER.fullmatch(issue_version)
        and (
            not SEMVER.fullmatch(recorded_version)
            or not tickets.older(issue_version, recorded_version)
        )
    ):
        return
    commit_hint = _release_commit_hint(recorded_version)
    command = f"python3 scripts/tickets.py mark-released {ticket} {recorded_version} {commit_hint}"
    if latest.get("not_shipped") is True:
        raise ValueError(
            f"{ticket} 在{source_zh}的 deliveries.md 中已記錄版本 {recorded_version}，"
            f"但無法確認取代該版本的發布紀錄，拒絕再次發布。"
            f"請核對交付紀錄與標籤，若該版本已發布，請執行 {command}"
        )
    raise ValueError(
        f"{ticket} 在 {source_zh} 的交付紀錄已有未標記未上線的版本 {recorded_version}"
        f"（票單目前為 {issue_version}），"
        f"代表該次發布更新票單失敗，拒絕再次發布；請先執行：{command} / "
        f"{ticket} is already named in {source_en} delivery records for version {recorded_version} "
        f"(not marked not_shipped; issue has {issue_version}); "
        f"the issue update of that release failed; run: {command}"
    )


def read_tagged_delivery_work_ids(old_version, superseded_tickets):
    return release_ledger.read_tagged_delivery_work_ids(ROOT, git, old_version, superseded_tickets)


def mark_delivery_not_shipped(
    deliveries, old_version, superseded_tickets, release_tickets=None, tagged_work_ids=None,
):
    return release_ledger.mark_delivery_not_shipped(
        deliveries, old_version, superseded_tickets, release_tickets, tagged_work_ids=tagged_work_ids,
    )


def plan_release(args):
    validate_title(args.title)
    if len(set(args.ticket)) != len(args.ticket):
        raise ValueError("Duplicate ticket ID")
    scope = ", ".join(args.ticket)
    staged = check_version.git_nul(git, "diff", "--cached", "--no-renames", "--name-only", "--", *FILES, "TODOS.md")
    if staged:
        staged_names = ", ".join(staged)
        if release_guard.is_stopped_release_leftover(ROOT, staged, scope, git_fn=git):
            restore_files = " ".join(FILES)
            raise ValueError(
                f"{scope} 發布檔案有尚未提交的暫存變更（{staged_names}），未自動復原；"
                f"若為未完成發布請先復原三個發布檔案：git restore --source=HEAD --staged --worktree -- {restore_files} / "
                f"Release files have staged changes: {staged_names}; "
                f"if from an unfinished release, restore them first: "
                f"git restore --source=HEAD --staged --worktree -- {restore_files}"
            )
        raise ValueError(
            f"{scope} 發布檔案有尚未提交的暫存變更（{staged_names}），未自動復原；"
            f"請先提交或保留這些變更 / "
            f"Release files have staged changes ({staged_names}); not restored automatically; "
            f"commit or keep these changes first"
        )
    require_regular_release_files(args.ticket)
    rows = tickets.read_tickets()
    selected = [tickets.lookup(rows, key) for key in args.ticket]
    tickets.require_complete(rows)
    dirty_release = check_version.git_nul(git, "diff", "--no-renames", "--name-only", "--", *FILES)
    if dirty_release:
        dirty_names = ", ".join(dirty_release)
        if release_guard.is_stopped_release_leftover(ROOT, dirty_release, scope, git_fn=git):
            restore_files = " ".join(FILES)
            raise ValueError(
                f"{scope} 發布檔案有未提交的變更（{dirty_names}），未寫入任何檔案、也未自動復原；"
                f"請先復原三個發布檔案：git restore --source=HEAD --staged --worktree -- {restore_files} / "
                f"Release files have uncommitted changes ({dirty_names}); nothing written and not restored automatically; "
                f"restore the three release files first: git restore --source=HEAD --staged --worktree -- {restore_files}"
            )
        raise ValueError(
            f"{scope} 發布檔案有未提交的變更（{dirty_names}），未寫入任何檔案、也未自動復原；"
            f"請先提交或保留這些變更 / "
            f"Release files have uncommitted changes ({dirty_names}); nothing written and not restored automatically; "
            f"commit or keep these changes first"
        )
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

    require_clean_product_files(args.ticket)
    origin_main = release_guard.resolve_origin_main(ROOT, scope, fetch=True, git_fn=git)
    origin_state = release_guard.read_origin_main_state(ROOT, origin_main, scope)
    _, _, origin_records = origin_state
    tag_records, tag_evidence = release_guard.read_tag_deliveries(
        ROOT, scope, git_fn=git, git_bytes_fn=git_bytes,
    )
    branch_records = [
        record
        for _, record in parse_delivery_blocks(
            old["docs/development/deliveries.md"],
            "docs/development/deliveries.md",
            "docs/development/deliveries.md",
            scope,
        )
    ]
    for row in selected:
        if row["status"] not in tickets.ACTIVE:
            raise ValueError(f"{row['id']} is closed")
        check_recorded_release(row, origin_records, branch_records, tag_records, tag_evidence)
    review = require_branch_reviews(args.ticket)
    bullets = []
    superseded_versions = set()
    superseded_tickets = []
    for row in selected:
        ticket = row["id"]
        if row["version"] != "-" and not tickets.older(row["version"], version):
            raise ValueError(f"{ticket} has version {row['version']}, which is not older than {version}")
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
    release_guard.verify_changelog_version(changelog, version, scope)
    for row in selected:
        release_guard.verify_delivery_record(deliveries, row["id"], version)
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


def _print_recovery(plan, commit, exc, *, restore_files=None):
    ticket_ids = [row["id"] for row in plan.selected]
    print(
        release_guard.format_recovery(
            plan.version, ticket_ids, commit, exc, restore_files=restore_files,
        ),
        file=sys.stderr,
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
        validate_title(args.title)
        plan = plan_release(args)
        release_safety.require_pass(ROOT, git)
        if args.dry_run:
            print(plan.version, plan.section, plan.block, sep="\n\n")
            return 0
        with release_guard.acquire_release_lock(ROOT, args.ticket, git_fn=git):
            second_plan = plan_release_in_lock(args)
            compare_plans(args.ticket, plan, second_plan)
            verify_local_before_write(
                args.ticket,
                second_plan.review,
                plan.old,
                version=second_plan.version,
            )
            release_commit, tag_object, modes, blobs = _build_release_objects(
                args.ticket, second_plan, args.title,
            )
            _publish_release_refs(
                args.ticket, second_plan, args.title, release_commit, tag_object,
            )
            # From here the release commit and its tag exist together.
            # Each failure below gives the recovery commands and exit 3; the release must not run again.
            commit = release_commit[:7] or f"v{second_plan.version}"
            try:
                _sync_release_worktree(args.ticket, plan.old, second_plan.new, modes, blobs)
            except (tickets.TicketsUnreadable, OSError, ValueError) as exc:
                try:
                    commit = git("rev-parse", "--short", release_commit)
                except (tickets.TicketsUnreadable, OSError, ValueError):
                    commit = release_commit[:7]
                _print_recovery(
                    second_plan,
                    commit,
                    exc,
                    restore_files=release_guard.classify_worktree_files(ROOT, plan.old, second_plan.new),
                )
                return 3
            try:
                commit = git("rev-parse", "--short", release_commit)
                for row in second_plan.selected:
                    tickets.released(row, second_plan.version, commit)
                tickets.export()
                if check_version.git_nul(git, "status", "--porcelain", "--no-renames", "--", "TODOS.md"):
                    git("commit", "--only", "-m", f"docs: ticket snapshot after {second_plan.version}", "--", "TODOS.md")
            except (tickets.TicketsUnreadable, OSError, ValueError) as exc:
                _print_recovery(second_plan, commit, exc)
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
