"""Create a ticket-linked release commit and annotated tag."""

import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import subprocess
import sys

if __package__:
    from . import check_version, release_safety, tickets
else:
    import check_version
    import release_safety
    import tickets


ROOT = Path(__file__).resolve().parents[1]
FILES = ("VERSION", "CHANGELOG.md", "docs/development/deliveries.md")
SEMVER = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
TICKET = re.compile(r"RIV-\d{3,}")


def git(*args):
    result = subprocess.run(["git", *args], cwd=ROOT, text=True, capture_output=True)
    if result.returncode:
        raise ValueError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout.strip()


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
        raise ValueError(f"{scope} 分支 {branch} 沒有開啟中的 PR / No open pull request for branch {branch}")
    if len(prs) > 1:
        raise ValueError(f"{scope} 分支 {branch} 有多筆開啟中的 PR / Multiple open pull requests for branch {branch}")
    entry = prs[0]
    if not isinstance(entry, dict) or not isinstance(entry.get("number"), int) or isinstance(entry.get("number"), bool):
        raise tickets.TicketsUnreadable("PR 編號資料格式錯誤 / Invalid PR number response")
    return entry["number"]


def require_clean_product_files(ticket_ids):
    dirty = set()
    for extra in ((), ("--cached",)):
        output = git("diff", *extra, "--no-renames", "--name-only", "-z")
        for path in output.split("\0"):
            if path and check_version.is_product_file(path):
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
    pr_number = find_open_pr(ticket_ids)
    pr_head = pr_flow_branch.require_reviews(pr_flow, pr_number, ticket_ids, git_dir=ROOT)
    local_head = git("rev-parse", "HEAD")
    if local_head != pr_head:
        scope = ", ".join(ticket_ids)
        raise ValueError(
            f"{scope} 本機分支 HEAD ({local_head[:7]}) 與 PR #{pr_number} 最新提交 ({pr_head[:7]}) 不同，"
            f"請先推送或更新分支 / Local HEAD ({local_head[:7]}) does not match PR #{pr_number} head "
            f"({pr_head[:7]}); push or update the branch first"
        )


def verify_supersede(ticket, old_version, fetched):
    if not fetched:
        try:
            git("fetch", "origin", "main")
        except ValueError as exc:
            raise ValueError(f"{ticket} 無法同步 origin/main，不能重標版本：{exc} / Failed to fetch origin/main: {exc}") from None
    old_tag = f"v{old_version}"
    try:
        old_commit = git("rev-parse", "--verify", f"{old_tag}^{{commit}}")
    except ValueError:
        raise ValueError(f"{ticket} 找不到舊版本標籤 {old_tag} / Tag {old_tag} not found") from None
    in_branch = subprocess.run(
        ["git", "merge-base", "--is-ancestor", old_commit, "HEAD"],
        cwd=ROOT, text=True, capture_output=True,
    )
    if in_branch.returncode != 0:
        raise ValueError(f"{ticket} 舊版本 {old_tag} 不在目前分支上 / Tag {old_tag} is not on the current branch")
    try:
        origin_main = git("rev-parse", "--verify", "origin/main^{commit}")
    except ValueError:
        raise ValueError(f"{ticket} 找不到 origin/main，不能確認舊版本是否已合併 / Missing origin/main") from None
    in_main = subprocess.run(
        ["git", "merge-base", "--is-ancestor", old_commit, origin_main],
        cwd=ROOT, text=True, capture_output=True,
    )
    if in_main.returncode == 0:
        raise ValueError(
            f"{ticket} 已有版本 {old_version} 且已合併至 main / "
            f"{ticket} already has version {old_version} in origin/main"
        )
    if in_main.returncode != 1:
        raise ValueError(f"{ticket} 無法檢查 {old_tag} 是否已合併至 origin/main / Failed to check origin/main")
    changed = git("diff", "--name-only", f"{old_commit}..HEAD").splitlines()
    if not check_version.has_product_changes(changed):
        raise ValueError(
            f"{ticket} 在舊版本 {old_tag} 之後沒有產品程式碼變更 / "
            f"No product file changed after {old_tag}"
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


def mark_delivery_not_shipped(deliveries, old_version):
    found = False

    def mark(match):
        nonlocal found
        try:
            record = json.loads(match[1])
        except json.JSONDecodeError:
            return match[0]
        if not isinstance(record, dict) or record.get("version") != old_version:
            return match[0]
        found = True
        record["not_shipped"] = True
        return "```json\n" + json.dumps(record, ensure_ascii=False, indent=2) + "\n```"

    updated = tickets.BLOCK.sub(mark, deliveries)
    if not found:
        raise ValueError(f"交付紀錄找不到舊版本 {old_version} / deliveries.md missing old version {old_version}")
    return updated


def prepare(args):
    if len(set(args.ticket)) != len(args.ticket):
        raise ValueError("Duplicate ticket ID")
    staged = git("diff", "--cached", "--name-only", "--", *FILES, "TODOS.md")
    if staged:
        raise ValueError(f"Release files have staged changes: {staged.replace(chr(10), ', ')}")
    old = {name: (ROOT / name).read_text(encoding="utf-8") for name in FILES}
    previous = old["VERSION"].strip()
    if not SEMVER.fullmatch(previous):
        raise ValueError("VERSION must use MAJOR.MINOR.PATCH")
    major, minor, patch = map(int, previous.split("."))
    version = f"{major}.{minor + 1}.0" if args.kind == "feature" else f"{major}.{minor}.{patch + 1}"
    if subprocess.run(["git", "show-ref", "--verify", "--quiet", f"refs/tags/v{version}"],
                      cwd=ROOT).returncode == 0:
        raise ValueError(f"Tag v{version} already exists")

    rows = tickets.read_tickets()
    selected = [tickets.lookup(rows, key) for key in args.ticket]
    tickets.require_complete(rows)
    require_clean_product_files(args.ticket)
    require_branch_reviews(args.ticket)
    bullets = []
    fetched = False
    superseded_versions = set()
    for row in selected:
        ticket = row["id"]
        if row["status"] not in tickets.ACTIVE:
            raise ValueError(f"{ticket} is closed")
        if row["version"] != "-" and not tickets.older(row["version"], version):
            raise ValueError(f"{ticket} has version {row['version']}, which is not older than {version}")
        if not tickets.releasable(row):
            verify_supersede(ticket, row["version"], fetched)
            fetched = True
            superseded_versions.add(row["version"])
        short_hash = ticket_hash(row["note"], ticket)
        bullets.append("- " + tickets.heading(row) + (f" ({short_hash})" if short_hash else ""))
    if len(superseded_versions) > 1:
        names = ", ".join(sorted(superseded_versions))
        raise ValueError(
            f"不能在同一次發布同時取代多個未上線版本：{names} / "
            f"Cannot supersede multiple unshipped versions: {names}"
        )
    superseded_version = next(iter(superseded_versions), None)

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
        deliveries_base = mark_delivery_not_shipped(deliveries_base, superseded_version)
    deliveries = deliveries_base.rstrip() + "\n\n" + block + "\n"
    new = {"VERSION": version + "\n", "CHANGELOG.md": changelog,
           "docs/development/deliveries.md": deliveries}
    if any(new[name] == old[name] for name in FILES):
        raise ValueError("A release file did not change")
    return version, section, block, old, new, selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ticket", action="append", required=True, type=lambda value: value if TICKET.fullmatch(value) else parser.error("ticket must be RIV-NNN"))
    parser.add_argument("--kind", choices=("feature", "fix"), required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--deployed")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        version, section, block, old, new, selected = prepare(args)
        release_safety.require_pass(ROOT, git)
        if args.dry_run:
            print(version, section, block, sep="\n\n")
            return 0
        try:
            for name in FILES:
                (ROOT / name).write_text(new[name], encoding="utf-8")
                if (ROOT / name).read_text(encoding="utf-8") != new[name]:
                    raise ValueError(f"Write verification failed: {name}")
        except (OSError, ValueError):
            for name in FILES:
                (ROOT / name).write_text(old[name], encoding="utf-8")
            raise
        git("commit", "--only", "-m", f"release: {version} — {args.title}", "--", *FILES)
        git("tag", "-a", f"v{version}", "-m", f"{version} — {args.title}")
        # From here the release commit and the tag exist. Each failure below gives
        # the recovery commands and exit 3; the release must not run again.
        commit = f"v{version}"  # the tag names the commit if the lookup below fails
        try:
            commit = git("rev-parse", "--short", "HEAD")
            for row in selected:
                tickets.released(row, version, commit)
            tickets.export()
            if git("status", "--porcelain", "--", "TODOS.md"):
                git("commit", "--only", "-m", f"docs: ticket snapshot after {version}", "--", "TODOS.md")
        except (tickets.TicketsUnreadable, OSError, ValueError) as exc:
            ids = " ".join(row["id"] for row in selected)
            print(f"版本 {version} 已建立，但後續步驟失敗：{exc} / "
                  f"Release {version} exists, but a later step failed: {exc}\n"
                  f"每張票執行（可重複執行）/ Run for each ticket, safe to repeat ({ids}): "
                  f"python3 scripts/tickets.py mark-released RIV-NNN {version} {commit}\n"
                  f"然後 / Then: git commit --only -m 'docs: ticket snapshot after {version}' -- TODOS.md",
                  file=sys.stderr)
            return 3
        print(f"已建立版本 {version} / Created release {version}")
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
