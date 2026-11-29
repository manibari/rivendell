#!/usr/bin/env python3
"""sk worktree rm - remove git worktrees after a merge, without a confirmation.

Owner 2026-11-29 「改成不跳確認」: a session that cleans its own worktrees does
not stop for the destructive-command check. The hook (worktree_cleanup.py) can
only read paths that the command spells out. A loop that reads its paths from a
log (wt=$(grep ...)) uses this command instead, which checks each real path:

  - The path is a linked worktree at <repo>/.worktrees/<name> or
    <repo>/.claude/worktrees/<name>, never the main checkout.
  - No other process has its working folder in it.
  - It has no uncommitted change to a tracked file, unless --discard.
Then it removes the .venv and node_modules links that block `git worktree
remove`, and removes the worktree (untracked build output goes with it). With
--branch it also deletes the worktree's branch when HEAD or origin/main of the
repo holds the branch; otherwise it keeps the branch and says so.

Usage: sk worktree rm [--branch] [--discard] <path>...
Exit 0 when each path is removed or already gone; 1 when one is kept.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from worktree_cleanup import busy_folders, in_use, worktree_root  # noqa: E402

LINKS = (".venv", "node_modules")


def git(*args: str, cwd: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, env=env, timeout=120)


def main_checkout(path: str) -> str | None:
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=path).stdout.strip()
    return str(Path(common).parent) if common.endswith("/.git") else None


def remove_links(path: str) -> None:
    for root, dirs, _files in os.walk(path):
        depth = Path(root).relative_to(path).parts
        if ".git" in depth or len(depth) > 2:
            dirs[:] = []
            continue
        for name in list(dirs):
            full = os.path.join(root, name)
            if name in LINKS and os.path.islink(full):
                os.unlink(full)
                dirs.remove(name)
            elif name in (".git", "node_modules", ".venv"):
                dirs.remove(name)
        for name in _files:
            full = os.path.join(root, name)
            if name in LINKS and os.path.islink(full):
                os.unlink(full)


def branch_held(repo: str, branch: str) -> bool:
    for ref in ("HEAD", "origin/main", "origin/master"):
        if git("merge-base", "--is-ancestor", branch, ref, cwd=repo).returncode == 0:
            return True
    return False


def remove(arg: str, with_branch: bool, discard: bool, busy: list[str]) -> tuple[bool, str]:
    path = os.path.realpath(os.path.expanduser(arg))
    if worktree_root(path) != path:
        return False, f"kept {arg}: not a folder <repo>/.worktrees/<name> or <repo>/.claude/worktrees/<name>"
    if not os.path.isdir(path):
        return True, f"gone {arg}"
    repo = main_checkout(path)
    top = git("rev-parse", "--show-toplevel", cwd=path).stdout.strip()
    if not repo or os.path.realpath(top) != path or os.path.realpath(repo) == path:
        return False, f"kept {arg}: not a linked git worktree"
    if in_use([path], busy):
        return False, f"kept {arg}: another process works in it"
    changes = git("status", "--porcelain", "--untracked-files=no", cwd=path).stdout.strip()
    if changes and not discard:
        return False, f"kept {arg}: uncommitted changes to tracked files (--discard removes them)"
    branch = git("branch", "--show-current", cwd=path).stdout.strip()
    remove_links(path)
    res = git("worktree", "remove", "--force", path, cwd=repo)
    if res.returncode != 0:
        return False, f"kept {arg}: git worktree remove failed: {res.stderr.strip()[:200]}"
    msg = f"removed {arg}"
    if with_branch and branch:
        if branch_held(repo, branch):
            git("branch", "-D", branch, cwd=repo)
            msg += f", branch {branch} deleted"
        else:
            msg += f", branch {branch} kept (HEAD and origin/main do not hold it)"
    return True, msg


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    flags = {a for a in argv if a.startswith("--")}
    unknown = flags - {"--branch", "--discard", "--help"}
    if "--help" in flags or not args or unknown:
        print("Usage: sk worktree rm [--branch] [--discard] <path>...")
        return 0 if "--help" in flags else 2
    busy = busy_folders()
    ok = True
    for a in args:
        done, msg = remove(a, "--branch" in flags, "--discard" in flags, busy)
        ok = ok and done
        print(msg)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
