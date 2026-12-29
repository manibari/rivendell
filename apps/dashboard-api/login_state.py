"""Login checks shared by the dashboard and long-lived connections."""

import asyncio
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field

from jose import JWTError, jwt

import auth
from lib import db


@dataclass(frozen=True)
class LoginState:
    user: dict | None = None
    jti: str | None = field(default=None, repr=False)
    exp: int | None = None
    reason: str | None = None
    version: int | None = None

    @property
    def unavailable(self):
        return self.reason == "unavailable"


def _connect(mode):
    uri = db.DB_PATH.absolute().as_uri() + "?mode=" + mode
    return sqlite3.connect(uri, uri=True, timeout=0.5)


def check(token: str | None, *, clock=time.time) -> LoginState:
    if not token:
        return LoginState(reason="missing")
    try:
        # Check expiry below with the same clock as watch.
        payload = jwt.decode(token, auth.get_secret(), algorithms=[auth.ALGORITHM],
                             options={"verify_exp": False})
        user_id = int(payload["sub"])
        jti, exp = payload["jti"], payload["exp"]
        version = payload.get("login_version", 1)
        return check_parent(jti, user_id, version, payload.get("role"), exp, clock=clock)
    except (JWTError, ValueError, KeyError, TypeError, OverflowError):
        return LoginState(reason="invalid")
    except (sqlite3.Error, OSError):
        return LoginState(reason="unavailable")


def check_parent(jti, user_id, version, role, exp, *, clock=time.time) -> LoginState:
    try:
        expected_role = role
        if not isinstance(jti, str) or not jti or type(exp) is not int or type(version) is not int:
            return LoginState(reason="invalid")
        if exp <= clock():
            return LoginState(reason="expired")
        with closing(_connect("ro")) as conn:
            row = conn.execute("""
                SELECT email, role, login_version,
                       EXISTS(SELECT 1 FROM dashboard_ended_logins WHERE jti = ?)
                FROM dashboard_users WHERE id = ?
            """, (jti, user_id)).fetchone()
    except (JWTError, ValueError, KeyError, TypeError, OverflowError):
        return LoginState(reason="invalid")
    except (sqlite3.Error, OSError):
        return LoginState(reason="unavailable")
    if row is None:
        return LoginState(reason="unknown")
    email, role, current, ended = row
    if role != expected_role or current != version:
        return LoginState(reason="changed")
    if ended:
        return LoginState(reason="ended")
    if exp <= clock():
        return LoginState(reason="expired")
    return LoginState({"id": user_id, "email": email, "role": role}, jti, exp, version=version)


def end_login(payload: LoginState | dict) -> None:
    """Accept a checked state or verified claims."""
    if isinstance(payload, LoginState):
        user_id, jti, exp = payload.user["id"], payload.jti, payload.exp
    else:
        user_id, jti, exp = int(payload["sub"]), payload["jti"], payload["exp"]
    with closing(_connect("rw")) as conn, conn:
        conn.execute("DELETE FROM dashboard_ended_logins WHERE expires_at <= ?", (int(time.time()),))
        conn.execute("""
            INSERT INTO dashboard_ended_logins (jti, user_id, expires_at, ended_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP) ON CONFLICT(jti) DO NOTHING
        """, (jti, user_id, exp))


def end_all_logins(user_id: int, *, conn: sqlite3.Connection | None = None) -> None:
    if conn is None:
        with closing(_connect("rw")) as owned, owned:
            end_all_logins(user_id, conn=owned)
        return
    conn.execute("UPDATE dashboard_users SET login_version = login_version + 1 WHERE id = ?", (user_id,))


async def watch(token: str, *, interval=2.0, clock=time.time) -> None:
    while True:
        state = await asyncio.to_thread(check, token, clock=clock)
        if state.user is None:
            return
        remaining = state.exp - clock()
        if remaining <= 0:
            return
        await asyncio.sleep(min(interval, remaining))
        if clock() >= state.exp:
            return
