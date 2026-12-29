"""Create a ticket-linked release commit and annotated tag."""

import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import subprocess
import sys

if __package__:
    from . import release_safety, tickets
else:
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
    bullets = []
    for row in selected:
        ticket = row["id"]
        if row["status"] not in tickets.ACTIVE:
            raise ValueError(f"{ticket} is closed")
        if not tickets.releasable(row):
            raise ValueError(f"{ticket} already has version {row['version']}")
        if row["version"] != "-" and not tickets.older(row["version"], version):
            raise ValueError(f"{ticket} has version {row['version']}, which is not older than {version}")
        short_hash = ticket_hash(row["note"], ticket)
        bullets.append("- " + tickets.heading(row) + (f" ({short_hash})" if short_hash else ""))

    changelog = old["CHANGELOG.md"]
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

    delivery = {
        "id": f"{args.ticket[0].lower()}-{today[5:7]}{today[8:10]}",
        "title": args.title, "version": version, "delivered_on": today,
        "verified_on": None, "work_ids": args.ticket, "sources": [row["url"] for row in selected],
        "deployments": ([{"environment": "local-development", "deployed_on": today,
                         "evidence": args.deployed}] if args.deployed else []),
        "release": {"previous_version": previous,
                    "kind": "minor" if args.kind == "feature" else "patch",
                    "requirement_source": selected[0]["url"]},
    }
    block = "```json\n" + json.dumps(delivery, ensure_ascii=False, indent=2) + "\n```"
    deliveries = old["docs/development/deliveries.md"].rstrip() + "\n\n" + block + "\n"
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
        print(f"無法讀取票 / Tickets not readable: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"拒絕發布：{exc} / Release refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
