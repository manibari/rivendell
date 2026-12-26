"""Read local Git data. Do not update remote refs or the index."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import os
import re
import stat
import subprocess

from .records import row
from .sources import OK, make_err, mask, optional_stat

MAIN_REF = "origin/main"
TICKET = re.compile(r"\b[A-Z][A-Z0-9]*-\d+\b", re.I)
WORK = re.compile(r"^(?!Merge\b|chore\(release\)|release\b)", re.I)
VERSION = re.compile(r"^(?:chore\(release\)|release):?.*?(v?\d+\.\d+\.\d+)")


def git(path, *args):
    return subprocess.run(["git", "--no-optional-locks", *args], cwd=path, timeout=6,
                          env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
                          capture_output=True, check=True, text=True, errors="replace").stdout


def read_main_version(path, sources):
    try:
        if git(path, "ls-tree", "--name-only", MAIN_REF, "--", "VERSION").strip():
            version = git(path, "show", MAIN_REF + ":VERSION").strip()
            if version:
                return mask(version)
        tags = git(path, "tag", "--merged", MAIN_REF, "--sort=-creatordate")
        for tag in tags.splitlines():
            if re.fullmatch(r"v?\d+\.\d+\.\d+(?:[-+][\w.+-]+)?", tag):
                return mask(tag)
    except (OSError, subprocess.SubprocessError):
        sources["git"] = make_err("無法讀取本機的主分支版本")
    return None


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def history(log, work_shas=None):
    commits = {}
    titles = {}
    # A commit message cannot hold a NUL. A log with no NUL has subjects only.
    for entry in (log.split("\0")[1:] if "\0" in log else log.splitlines()):
        header, _, body = entry.partition("\n")
        sha, parents, ts, subject = header.split("\x1f", 3)
        commits[sha] = (parents.split(), int(ts), subject)
        if subject.startswith("Merge pull request #"):
            # The first body line of a merge commit is the title of its pull request.
            titles[sha] = body.strip().partition("\n")[0]
    head = next(iter(commits))
    main = []
    while head in commits:
        main.append(head)
        parents = commits[head][0]
        head = parents[0] if parents else None
    seen = set(main)
    rows = defaultdict(list)
    merged = {}
    latest_work = {}
    unreleased = set()
    for sha in reversed(main):
        parents, stamp, subject = commits[sha]
        pending = list(parents[1:])
        group = [sha]
        while pending:
            key = pending.pop()
            if key in seen or key not in commits:
                continue
            seen.add(key)
            group.append(key)
            pending.extend(commits[key][0])
        tickets = set()
        version = None
        for key in group:
            links, at, title = commits[key]
            if match := VERSION.match(title):
                version = max(version or (0, ""), (at, match[1]))
                continue
            if len(links) > 1 or not WORK.match(title):
                continue
            if work_shas is not None and key not in work_shas:
                continue
            # A commit that names no ticket belongs to the tickets of its pull request.
            for ticket in set(TICKET.findall(title.upper()) or TICKET.findall(titles.get(sha, "").upper())):
                tickets.add(ticket)
                latest_work[ticket] = max(latest_work.get(ticket, 0), at)
        if release := VERSION.match(subject):
            for ticket in unreleased:
                rows[ticket].append(row(iso(stamp), 15, "出版本", "", "pass", release[1]))
            unreleased.clear()
        for ticket in tickets:
            merged[ticket] = stamp
            merge = row(iso(stamp), 13, "合併", "", "pass", "已合併至主分支")
            if match := re.search(r"Merge pull request #(\d+)|\(#(\d+)\)$", subject):
                merge["pr"] = int(match[1] or match[2])
            rows[ticket].append(merge)
            if version:
                rows[ticket].append(row(iso(max(stamp, version[0])), 15, "出版本", "", "pass", version[1]))
                unreleased.discard(ticket)
            else:
                unreleased.add(ticket)
    for ticket, at in latest_work.items():
        rows[ticket].append(row(iso(at), 7, "開發", "", "pass", "已提交程式"))
    return rows, merged, commits[main[0]][1]


def tree_change(path):
    changed = int(git(path, "log", "-1", "--format=%ct"))
    files = iter(git(path, "status", "--porcelain", "-z").split("\0"))
    for entry in files:
        if not entry:
            continue
        if "R" in entry[:2] or "C" in entry[:2]:
            next(files, None)
        file = Path(path, entry[3:])
        try:
            changed = max(changed, file.lstat().st_mtime)
        except FileNotFoundError:
            if parent := optional_stat(file.parent):
                changed = max(changed, parent.st_mtime)
    return changed


def writers(path, now, names=None):
    trees = {}
    for line in git(path, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            tree = line[9:]
        if line.startswith("branch refs/heads/") and (ids := TICKET.findall(line.upper())):
            if len(set(ids)) == 1 and (entry := optional_stat(Path(tree))) and stat.S_ISDIR(entry.st_mode):
                trees[tree] = ids[0]
                if names is not None:
                    names[ids[0]] = line[len("branch refs/heads/"):] if ids[0] not in names else None
    active = {}
    with ThreadPoolExecutor(8) as pool:
        for tree, ts in zip(trees, pool.map(tree_change, trees)):
            if 0 <= now - ts < 1200:
                ticket = trees[tree]
                active[ticket] = max(active.get(ticket, 0), ts)
    return active


def work_paths(title, paths):
    files = [p for p in paths if p]
    if title.startswith("docs(qa)") and all(
        p.startswith("docs/") or p.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif"))
        for p in files
    ):
        return False
    return any(p != "TODOS.md" and not p.startswith("docs/development/") for p in files)


FILE_LOG = ("--no-merges", "--no-renames", "--name-only", "--format=%x00%H%x1f%ct%x1f%s")


def file_history(log, ignored):
    latest = {}
    for block in log.split("\0")[1:]:
        header, *paths = block.split("\n")
        sha, stamp, title = header.split("\x1f", 2)
        if not work_paths(title, paths):
            ignored.add(sha)
            continue
        if WORK.match(title):
            for ticket in TICKET.findall(title.upper()):
                latest[ticket] = max(latest.get(ticket, 0), int(stamp))
    return latest


def read_git(path, now):
    errors = (OSError, subprocess.SubprocessError, ValueError, OverflowError, StopIteration)
    status = {}
    ignored = set()
    try:
        log = git(path, "log", MAIN_REF, "--format=%x00%H%x1f%P%x1f%ct%x1f%s%n%b")
        work = git(path, "log", MAIN_REF, "--full-history", "--no-merges", "--format=%H",
                   "--", ".", ":(exclude)TODOS.md", ":(exclude)docs/development")
        if "\x1fdocs(qa)" in log:
            qa = git(path, "log", MAIN_REF, "--grep=^docs(qa)", *FILE_LOG)
            file_history(qa, ignored)
        rows, merged, main = history(log, set(work.splitlines()) - ignored)
        status["git"] = dict(OK)
    except errors:
        rows, merged, main = defaultdict(list), {}, 0
        status["git"] = make_err("無法讀取本機的主分支紀錄")
    latest = {}
    try:
        branches = git(path, "log", "--branches", "--remotes", "--not", MAIN_REF,
                       *FILE_LOG)
        latest = file_history(branches, ignored)
    except errors:
        status["git"] = make_err("無法完整讀取本機的分支紀錄")
    try:
        names = {}
        changes = writers(path, now, names)
        status["worktrees"] = dict(OK)
    except errors:
        changes = names = {}
        status["worktrees"] = make_err("無法讀取工作目錄的變更")
    return (rows, merged, main, changes, ignored, latest, names), status
