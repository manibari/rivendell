"""Bind drafter sessions to verified GitHub issues or local open needs."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal
import uuid

from .talk_store import Project, database, lookup, registered

_NAMESPACE = uuid.UUID("ad489936-e01e-409e-aad1-8db0aa20731c")
_SCHEMA = """CREATE TABLE IF NOT EXISTS needs (
    id TEXT PRIMARY KEY, project TEXT NOT NULL, repo TEXT NOT NULL,
    closed TEXT CHECK (closed IN ('owner', 'cards_opened')))"""


class TalkNotFound(LookupError):
    def __init__(self):
        super().__init__("找不到這個對話")


@dataclass(frozen=True)
class Talk:
    project: str
    kind: Literal["issue", "need"]
    key: int | str
    session_id: str
    tmux_name: str


def _talk(project: Project, key: int | str) -> Talk:
    kind = "issue" if isinstance(key, int) else "need"
    identity = f"{project.repo}\ndrafter\n{kind}:{key}"
    session = uuid.uuid5(_NAMESPACE, identity)
    return Talk(project.name, kind, key, str(session), f"drafter-{kind}-{session.hex}")


def _project(name, reader):
    try:
        return lookup(name, reader)
    except Exception:
        raise TalkNotFound() from None


def _need_id(key):
    try:
        value = uuid.UUID(key)
        if value.version == 4 and str(value) == key:
            return key
    except (ValueError, AttributeError, TypeError):
        pass
    raise TalkNotFound()


def resolve(project, key, *, read_project=registered, read_issue=None) -> Talk:
    """read_issue(repo, number) returns a card or GitHub REST issue, or None."""
    entry = _project(project, read_project)
    if type(key) in (str, int) and re.fullmatch(r"[1-9][0-9]{0,18}", str(key)):
        number = int(key)
        try:
            issue = read_issue(entry.repo, number)
            urls = {f"https://github.com/{entry.repo}/issues/{number}",
                    f"https://api.github.com/repos/{entry.repo}/issues/{number}"}
            if (type(issue["number"]) is not int or issue["number"] != number
                    or "pull_request" in issue or issue.get("is_pull_request")
                    or issue.get("__typename", "Issue") != "Issue"
                    or issue.get("project", project) != project
                    or issue.get("repo", entry.repo) != entry.repo
                    or issue.get("repository_url", f"https://api.github.com/repos/{entry.repo}")
                    != f"https://api.github.com/repos/{entry.repo}"
                    or any(issue[k] not in urls for k in ("url", "html_url") if k in issue)
                    or issue.get("state", "open").lower() not in ("open", "closed")):
                raise TalkNotFound()
        except Exception:
            raise TalkNotFound() from None
        return _talk(entry, number)

    need = _need_id(key)
    with database() as db:
        db.execute(_SCHEMA)
        if not db.execute("SELECT 1 FROM needs WHERE id=? AND project=? AND repo=? "
                          "AND closed IS NULL", (need, project, entry.repo)).fetchone():
            raise TalkNotFound()
    return _talk(entry, need)


def new_need(project, *, read_project=registered) -> Talk:
    entry = _project(project, read_project)
    with database() as db:
        db.execute(_SCHEMA)
        while True:
            key = str(uuid.uuid4())
            if db.execute("INSERT OR IGNORE INTO needs(id, project, repo) VALUES(?,?,?)",
                          (key, project, entry.repo)).rowcount:
                return _talk(entry, key)


def list_needs(project, *, read_project=registered) -> list[Talk]:
    entry = _project(project, read_project)
    with database() as db:
        db.execute(_SCHEMA)
        return [_talk(entry, key) for key, in db.execute(
            "SELECT id FROM needs WHERE project=? AND repo=? AND closed IS NULL ORDER BY rowid",
            (project, entry.repo))]


def close_need(project, id, reason, *, read_project=registered):
    entry = _project(project, read_project)
    if reason not in ("owner", "cards_opened"):
        raise ValueError("關閉原因必須是擁有者關閉或已開票")
    with database() as db:
        db.execute(_SCHEMA)
        if not db.execute("UPDATE needs SET closed=? WHERE project=? AND repo=? "
                          "AND id=? AND closed IS NULL",
                          (reason, project, entry.repo, _need_id(id))).rowcount:
            raise TalkNotFound()
