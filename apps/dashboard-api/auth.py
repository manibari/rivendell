"""Dashboard password and session helpers."""

from __future__ import annotations

import os
import re
import secrets
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import bcrypt
from fastapi import HTTPException, Request
from jose import jwt

LIB_DIR = Path(os.environ.get(
    "RIVENDELL_LIB_DIR",
    str(Path(__file__).resolve().parent.parent / "dashboard-legacy"),
))
sys.path.insert(0, str(LIB_DIR))

from lib.db import get_conn  # noqa: E402

ALGORITHM = "HS256"
SESSION_DAYS = 30
COOKIE_NAME = "rv_session"
UNAUTHENTICATED = "請先登入"
UNAVAILABLE = "暫時無法確認登入狀態，請稍後再試"
FORBIDDEN = "沒有權限"


def secret_path() -> Path:
    return Path.home() / ".config" / "rivendell" / "dashboard-jwt-secret"


def get_secret() -> str:
    configured = os.environ.get("RIVENDELL_JWT_SECRET")
    if configured:
        return configured
    path = secret_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w") as secret_file:
            secret_file.write(secrets.token_urlsafe(48))
    return path.read_text().strip()


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), password_hash.encode())
    except (ValueError, TypeError):
        return False


def create_token(user: dict, days: int = SESSION_DAYS) -> str:
    expires = datetime.now(timezone.utc) + timedelta(days=days)
    return jwt.encode(
        {"sub": str(user["id"]), "role": user["role"], "exp": expires,
         "login_version": user.get("login_version", 1), "jti": secrets.token_urlsafe(16)},
        get_secret(),
        algorithm=ALGORITHM,
    )


def get_user_by_id(user_id: int) -> dict | None:
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, email, password_hash, role, login_version FROM dashboard_users WHERE id = ?",
            (user_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_user_by_email(email: str) -> dict | None:
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, email, password_hash, role, login_version FROM dashboard_users WHERE email = ?",
            (email,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def origin_allowed(request: Request) -> bool:
    origins = request.headers.getlist("origin")
    forwarded = request.headers.getlist("x-forwarded-host")
    if len(forwarded) > 1 or (forwarded and "," in forwarded[0]):
        return False
    if not origins:
        return True
    if len(origins) != 1:
        return False

    # Only accept a bare host with an optional port, including bracketed IPv6.
    authority = r"(?:[a-zA-Z0-9._-]+|\[[a-fA-F0-9:.]+\])(?::[0-9]+)?"
    origin = origins[0]
    if not re.fullmatch(r"(?i:https?)://" + authority, origin):
        return False
    try:
        source = urlsplit(origin)
        default = 443 if source.scheme == "https" else 80
        port = source.port if source.port is not None else default
        if origin in request.app.state.allowed_origins:
            return True
        hosts = forwarded or request.headers.getlist("host")
        if len(hosts) != 1 or not re.fullmatch(authority, hosts[0]):
            return False
        target = urlsplit("//" + hosts[0])
        target_port = target.port if target.port is not None else default
        return source.hostname == target.hostname and port == target_port
    except ValueError:
        return False


def request_token(request: Request) -> str | None:
    authorization = request.headers.get("authorization", "")
    token = None
    if authorization:
        scheme, _, value = authorization.partition(" ")
        if scheme.lower() == "bearer" and value:
            token = value
    else:
        token = request.cookies.get(COOKIE_NAME)
    return token


def get_current_user(request: Request) -> dict:
    from login_state import check

    state = check(request_token(request))
    if state.unavailable:
        raise HTTPException(503, UNAVAILABLE)
    if state.user is None:
        raise HTTPException(401, UNAUTHENTICATED, headers={"WWW-Authenticate": "Bearer"})
    return state.user
