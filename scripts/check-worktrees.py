#!/usr/bin/env python3
"""List stale linked git worktrees without changing them.

Usage: check-worktrees.py [--repo PATH] [--days N] [--json] [--now EPOCH]
Exit:  0 no stale worktrees; 1 any stale worktree; 2 git error.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class GitError(Exception):
    pass


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        # --no-optional-locks: `git status` must not rewrite another session's index.
        ["git", "--no-optional-locks", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise GitError(result.stderr.strip() or result.stdout.strip())
    return result.stdout


def worktree_entries(output: str) -> list[dict[str, str | bool]]:
    entries: list[dict[str, str | bool]] = []
    for block in output.strip().split("\n\n"):
        if not block:
            continue
        entry: dict[str, str | bool] = {}
        for line in block.splitlines():
            key, _, value = line.partition(" ")
            entry[key] = value if value else True
        entries.append(entry)
    return entries


def status_path(line: str) -> str:
    path = line[3:]
    if " -> " in path:
        path = path.rsplit(" -> ", 1)[1]
    if path.startswith('"') and path.endswith('"'):
        path = ast.literal_eval(path)
    return path


def display_name(path: Path, repo: Path) -> str:
    try:
        return str(path.relative_to(repo.resolve()))
    except ValueError:
        return str(path)


KEEP_FILE = ".worktree-keep"
LINK_SCAN_DEPTH = 3
SKIP_DIRS = {".git", "node_modules", ".venv", ".worktrees", "worktrees", "__pycache__"}


def link_targets(root: Path) -> set[Path]:
    """Return the resolved targets of the symlinks in the top levels of root."""
    targets: set[Path] = set()
    stack = [(root, 0)]
    while stack:
        folder, depth = stack.pop()
        try:
            children = list(os.scandir(folder))
        except OSError:
            continue
        for child in children:
            if child.is_symlink():
                targets.add(Path(os.path.realpath(child.path)))
            elif (depth + 1 < LINK_SCAN_DEPTH and child.name not in SKIP_DIRS
                  and child.is_dir(follow_symlinks=False)):
                stack.append((Path(child.path), depth + 1))
    return targets


def shared_worktrees(paths: list[Path]) -> set[Path]:
    """Return the worktrees that a symlink in a different worktree points into.

    A lane can link its .venv or node_modules to one shared worktree. Those
    folders are ignored by git, so the shared worktree has no changed file and
    looks idle (2026-12-23: ChimesERP claude-merge-1031 was removed that way).
    """
    real = {path: Path(os.path.realpath(path)) for path in paths}
    shared: set[Path] = set()
    for source in paths:
        if not source.exists():
            continue
        for target in link_targets(source):
            for path, resolved in real.items():
                if path != source and (target == resolved or resolved in target.parents):
                    shared.add(path)
    return shared


def inspect(repo: Path, days: float, now: float) -> list[dict[str, object]]:
    entries = worktree_entries(git(repo, "worktree", "list", "--porcelain"))
    if not entries:
        return []
    main_ref = entries[0].get("branch")
    if not isinstance(main_ref, str):
        raise GitError("main worktree has no branch")
    main_branch = main_ref.removeprefix("refs/heads/")
    results: list[dict[str, object]] = []
    all_paths = [Path(str(entry["worktree"])) for entry in entries if "bare" not in entry]
    shared = shared_worktrees(all_paths)
    for entry in entries[1:]:
        if "bare" in entry:
            continue
        path = Path(str(entry["worktree"]))
        head = str(entry["HEAD"])
        missing = not path.exists()
        # The directory is there but its .git link is gone: git cannot read it.
        # Files may still sit in it (.env, work), so it is never safe to remove.
        broken = not missing and not (path / ".git").exists()
        branch_ref = entry.get("branch")
        branch = branch_ref.removeprefix("refs/heads/") if isinstance(branch_ref, str) else None
        detached_repo = missing or broken
        commit_time = int(git(repo if detached_repo else path, "log", "-1", "--format=%ct",
                              head if detached_repo else "HEAD").strip())
        if broken:
            ahead = None
            dirty = None
            last_active = max(commit_time, path.lstat().st_mtime)
        elif missing:
            ahead = None
            dirty = None
            last_active = commit_time
        else:
            ahead = int(git(path, "rev-list", "--count", f"{main_branch}..HEAD").strip())
            changes = git(path, "status", "--porcelain").splitlines()
            dirty = len(changes)
            last_active = commit_time
            for change in changes:
                changed_path = path / status_path(change)
                try:
                    last_active = max(last_active, changed_path.lstat().st_mtime)
                except FileNotFoundError:
                    pass
        idle_days = round((now - last_active) / 86400, 1)
        # In use by a different worktree, or marked by its owner: never removable.
        keep = path in shared or (path / KEEP_FILE).exists()
        stale = missing or broken or idle_days >= days
        results.append({
            "path": str(path),
            "branch": branch,
            "head": head[:7],
            "ahead": ahead,
            "dirty": dirty,
            "last_active": last_active,
            "idle_days": idle_days,
            "stale": stale,
            "missing": missing,
            "broken": broken,
            "keep": keep,
            "safe_to_remove": bool(missing or (stale and ahead == 0 and dirty == 0 and not keep)),
            # The worktree folder can go and no commit is lost: no changed file,
            # and a branch holds its commits (owner 2026-12-23: 「繼續清啊」).
            "removable_keep_branch": bool(
                not missing and not broken and not keep and stale and dirty == 0
                and (branch is not None or ahead == 0)),
        })
    return sorted(results, key=lambda item: float(item["idle_days"]), reverse=True)


def print_text(worktrees: list[dict[str, object]], repo: Path) -> None:
    for item in worktrees:
        name = display_name(Path(str(item["path"])), repo)
        mark = "STALE " if item["stale"] else "ok    "
        suffix = ""
        if item["safe_to_remove"]:
            suffix = "  safe to remove"
        elif item["broken"]:
            suffix = "  keep: no .git link, check the files by hand"
        elif item["stale"]:
            reasons = []
            if item["keep"]:
                reasons.append("a different worktree links into it, or it has .worktree-keep")
            if item["ahead"]:
                reasons.append(f"{item['ahead']} commits not in main")
            if item["dirty"]:
                reasons.append(f"{item['dirty']} changed files")
            suffix = "  keep: " + ", ".join(reasons)
        print(
            f"  {mark}  {name}  {item['branch'] or '(detached)'}"
            f"  idle {item['idle_days']:.1f}d  ahead {item['ahead']}"
            f"  dirty {item['dirty']}{suffix}"
        )
    for item in worktrees:
        if not item["safe_to_remove"]:
            continue
        if item["missing"]:
            print("  remove: git worktree prune")
        else:
            command = f"git worktree remove {shlex.quote(str(item['path']))}"
            if item["branch"]:
                command += f" && git branch -D {shlex.quote(str(item['branch']))}"
            print(f"  remove: {command}")
    count = len(worktrees)
    if not count:
        print("0 worktrees")
    else:
        stale = sum(bool(item["stale"]) for item in worktrees)
        safe = sum(bool(item["safe_to_remove"]) for item in worktrees)
        print(f"{count} worktrees, {stale} stale ({safe} safe to remove)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=ROOT)
    parser.add_argument("--days", type=float, default=3)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--now", type=float, default=None)
    args = parser.parse_args()
    try:
        worktrees = inspect(args.repo, args.days, time.time() if args.now is None else args.now)
    except GitError as error:
        print(error, file=sys.stderr)
        return 2
    stale = sum(bool(item["stale"]) for item in worktrees)
    safe = sum(bool(item["safe_to_remove"]) for item in worktrees)
    if args.json:
        print(json.dumps({"worktrees": worktrees, "stale": stale, "safe": safe}))
    else:
        print_text(worktrees, args.repo)
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
