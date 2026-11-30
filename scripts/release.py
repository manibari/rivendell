"""Create a ticket-linked release commit and annotated tag."""

import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
FILES = ("VERSION", "CHANGELOG.md", "TODOS.md", "docs/development/deliveries.md")
SEMVER = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
TICKET = re.compile(r"RIV-\d{3}")


def git(*args):
    result = subprocess.run(["git", *args], cwd=ROOT, text=True, capture_output=True)
    if result.returncode:
        raise ValueError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout.strip()


def ticket_line(text, ticket):
    matches = [line for line in text.splitlines() if re.match(
        rf"^- \[[ x~r-]\] \*\*{re.escape(ticket)} .+?\*\*", line
    )]
    if len(matches) != 1:
        raise ValueError(f"{ticket} must appear on exactly one TODOS.md ticket line")
    line = matches[0]
    title = re.search(rf"\*\*{re.escape(ticket)} (.+?)\*\*", line).group(1)
    version = re.search(r"; version: ([^;\n]+)", line)
    if version is None:
        raise ValueError(f"{ticket} has no version field")
    if version.group(1) != "-":
        raise ValueError(f"{ticket} already has version {version.group(1)}")
    return line, title


def ticket_hash(line, ticket):
    # The TODOS.md note "commit <hash>" names the ticket's commit. Without it, use
    # the newest commit whose subject has the ID. A body can mention any ticket.
    note = re.search(r"; commit ([0-9a-f]{7,40})\b", line)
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
    staged = git("diff", "--cached", "--name-only", "--", *FILES)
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

    todos = old["TODOS.md"]
    bullets = []
    for ticket in args.ticket:
        line, title = ticket_line(todos, ticket)
        replacement = line.replace("; version: -;", f"; version: {version};", 1)
        if replacement == line:
            raise ValueError(f"Version replacement did not match {ticket}")
        todos = todos.replace(line, replacement, 1)
        short_hash = ticket_hash(line, ticket)
        bullets.append(f"- {ticket} {title}" + (f" ({short_hash})" if short_hash else ""))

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
        "verified_on": None, "work_ids": args.ticket, "sources": ["TODOS.md"],
        "deployments": ([{"environment": "local-development", "deployed_on": today,
                         "evidence": args.deployed}] if args.deployed else []),
        "release": {"previous_version": previous,
                    "kind": "minor" if args.kind == "feature" else "patch",
                    "requirement_source": f"TODOS.md#{args.ticket[0]}"},
    }
    block = "```json\n" + json.dumps(delivery, ensure_ascii=False, indent=2) + "\n```"
    deliveries = old["docs/development/deliveries.md"].rstrip() + "\n\n" + block + "\n"
    new = {"VERSION": version + "\n", "CHANGELOG.md": changelog,
           "TODOS.md": todos, "docs/development/deliveries.md": deliveries}
    if any(new[name] == old[name] for name in FILES):
        raise ValueError("A release file did not change")
    return version, section, block, old, new


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ticket", action="append", required=True, type=lambda value: value if TICKET.fullmatch(value) else parser.error("ticket must be RIV-NNN"))
    parser.add_argument("--kind", choices=("feature", "fix"), required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--deployed")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        version, section, block, old, new = prepare(args)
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
        print(f"已建立版本 {version} / Created release {version}")
        return 0
    except (OSError, ValueError) as exc:
        print(f"拒絕發布：{exc} / Release refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
