"""Shared project identity and private local database."""
from __future__ import annotations

from contextlib import contextmanager, closing
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sqlite3
import stat


@dataclass(frozen=True)
class Project:
    name: str
    repo: str
    path: Path
    default_branch: str = ""


def registered(name: str) -> Project:
    """Only explicit registry entries qualify. Never discover by directory name."""
    entries = json.loads((Path.home() / ".claude/projects.json").read_text("utf-8"))
    entry = entries[name]
    path = Path(entry["repo"]).expanduser().resolve(strict=True)
    repo = entry.get("github_repo")
    if repo is None:
        repo = json.loads((path / ".sk/court.json").read_text("utf-8"))["repo"]
    return Project(name, repo, path, entry.get("default_branch", ""))


def lookup(name, reader) -> Project:
    project = reader(name)
    if (not isinstance(project, Project) or project.name != name
            or not isinstance(name, str) or not name.strip() or name in (".", "..")
            or re.search(r"[/\\\x00]", name)
            or not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", project.repo)):
        raise ValueError("找不到登記的專案")
    return project


def database_path() -> Path:
    return Path.home() / ".local/state/sk/console/talks.db"


@contextmanager
def database():
    path = database_path()
    folder = path.parent
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink():
        raise ValueError("資料目錄不可使用連結")
    folder.chmod(0o700)
    # Closing a separate descriptor can release SQLite locks in other threads.
    try:
        info = path.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("資料庫檔案無效")
    with closing(sqlite3.connect(path, timeout=15)) as db, db:
        path.chmod(0o600)
        db.execute("BEGIN IMMEDIATE")
        yield db
