"""Name usage projects after the owner said 「這分法不對吧」 on 2026-12-17."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path


_WORKTREE_MARKERS = ("/.worktrees/", "/.claude/worktrees/")
_TEMP_SESSION = re.compile(r"^/(?:private/)?tmp/claude-\d+/([^/]+)(?:/|$)")


def _encoded(name: str) -> str:
    return name.replace("/", "-").replace("_", "-").replace(".", "-")


@lru_cache(maxsize=16384)
def _repo_at(folder: Path) -> Path | None:
    """Read one folder's git marker once. Return the main checkout."""
    marker = folder / ".git"
    if marker.is_dir():
        return folder
    if marker.is_file():
        try:
            line = marker.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        if not line.startswith("gitdir: "):
            return None
        gitdir = Path(line[8:])
        if not gitdir.is_absolute():
            gitdir = folder / gitdir
        # A linked checkout points into the main checkout's .git/worktrees.
        parts = gitdir.resolve().parts
        for index in range(len(parts) - 2):
            if parts[index:index + 2] == (".git", "worktrees"):
                return Path(*parts[:index])
    return None


@lru_cache(maxsize=16384)
def _nearest_repo(path: Path, home: Path) -> Path | None:
    for folder in (path, *path.parents):
        if folder == home:  # The home folder is never a project.
            return None
        repo = _repo_at(folder)
        if repo:
            return repo
    return None


def _repo_label(repo: Path, home: Path) -> str:
    """Name a repo by its path below ~/Code/<group>: ChimesERP, NPI-DFM-Agent/platform."""
    try:
        parts = repo.relative_to(home).parts
    except ValueError:
        return repo.name
    if len(parts) >= 3 and parts[0].lower() == "code":
        return "/".join(parts[2:])
    return repo.name


def _home_label(path: Path, home: Path) -> str:
    try:
        parts = path.relative_to(home).parts
    except ValueError:
        return path.name or str(path)
    if not parts:
        return home.name
    if len(parts) >= 3 and parts[:2] == (".local", "state"):
        return "/".join(parts[1:3])
    return "/".join(parts[:2])


def _path_name(path: Path, home: Path) -> str:
    raw = str(path)
    for marker in _WORKTREE_MARKERS:
        if marker in raw:
            path = Path(raw.split(marker, 1)[0])
            break
    repo = _nearest_repo(path, home)
    return _repo_label(repo, home) if repo else _home_label(path, home)


@lru_cache(maxsize=8192)
def _matching_child(folder: Path, remainder: str) -> tuple[Path, str] | None:
    try:
        children = folder.iterdir()
        matches = [(child, token) for child in children if child.is_dir()
                   for token in (_encoded(child.name),)
                   if remainder == token or remainder.startswith(token + "-")]
    except OSError:
        return None
    if not matches:
        return None
    return max(matches, key=lambda pair: len(pair[1]))


def project_dir_name(project_dir: str, *, home: Path | None = None) -> str:
    """Decode a Claude project path by matching real folders under home."""
    if not project_dir:
        return ""
    home = Path.home() if home is None else Path(home)
    prefix = _encoded(str(home))
    if project_dir == prefix:
        return home.name
    if not project_dir.startswith(prefix + "-"):
        return project_dir
    remainder = project_dir[len(prefix) + 1:]
    folder = home
    while remainder:
        match = _matching_child(folder, remainder)
        if match is None:
            break
        folder, token = match
        remainder = remainder[len(token):].lstrip("-")
    return _path_name(folder, home)


def cwd_name(cwd: str, project_dir: str = "", source: str = "",
             *, home: Path | None = None) -> str:
    """Name a location, using the Claude project when a short temp path hides it."""
    if not cwd:
        return ""
    home = Path.home() if home is None else Path(home)
    match = _TEMP_SESSION.match(cwd)
    if match:
        encoded_dir = match.group(1)
        if encoded_dir == "s":
            if source == "claude" and project_dir:
                return project_dir_name(project_dir, home=home)
            return "暫存資料夾"
        if encoded_dir.startswith("-"):
            return project_dir_name(encoded_dir, home=home)
    return _path_name(Path(cwd).expanduser(), home)
