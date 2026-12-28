import hashlib
import json
import secrets
import subprocess
import sys
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

import login_state

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "platform"))
from console import talks

_cache = {}
_lock = Lock()


def issue(repo, number):
    key = repo, number
    with _lock:
        until, result = _cache.get(key, (0, None))
        if time.monotonic() < until:
            return result
    raw = subprocess.run(["gh", "api", f"repos/{repo}/issues/{number}"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, timeout=8, check=True)
    item = json.loads(raw.stdout)
    result = {k: item[k] for k in ("number", "url", "repository_url", "state")}
    if "pull_request" in item:
        return None
    with _lock:
        if len(_cache) >= 512:
            _cache.pop(next(iter(_cache)))
        _cache[key] = time.monotonic() + 60, result
    return result


def resolve(project, key):
    return talks.resolve(project, key, read_issue=issue)


def digest(value):
    return hashlib.sha256(value.encode()).digest()


@dataclass(frozen=True, repr=False)
class Parent:
    jti: str
    user_id: int
    version: int
    exp: int

    def active(self):
        return login_state.check_parent(self.jti, self.user_id, self.version,
                                        "owner", self.exp).user is not None


def create(state, talk):
    value = secrets.token_urlsafe(32)
    with closing(login_state._connect("rw")) as db, db:
        db.execute("DELETE FROM terminal_links WHERE expires<=?", (time.time(),))
        db.execute("INSERT INTO terminal_links VALUES (?,?,?,?,?,?,?,?,?)",
                   (digest(value), state.jti, state.user["id"], state.version, state.exp,
                    talk.project, str(talk.key), talk.session_id, time.time() + 120))
    return value


class WrongOwner(Exception):
    pass


def redeem(value, *, parent=None, user=None):
    if not isinstance(value, str) or len(value) != 43:
        return None
    with closing(login_state._connect("rw")) as db, db:
        row = db.execute("SELECT jti,user_id,version,parent_exp,project,talk_key,talk_id "
                         "FROM terminal_links WHERE digest=? AND expires>?",
                         (digest(value), time.time())).fetchone()
    if not row:
        return None
    owner = Parent(*row[:4])
    if parent is not None:
        if owner != parent:
            return None
    elif not user or owner.user_id != user["id"]:
        raise WrongOwner()
    elif owner.version != user["login_version"]:
        return None
    if not owner.active():
        return None
    talk = resolve(*row[4:6])
    if talk.session_id != row[6]:
        return None
    with closing(login_state._connect("rw")) as db, db:
        if db.execute("DELETE FROM terminal_links WHERE digest=? AND expires>?",
                      (digest(value), time.time())).rowcount == 1:
            return owner, talk
