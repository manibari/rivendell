"""Dashboard password and session helpers."""

from __future__ import annotations

import os
import secrets
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import bcrypt
from fastapi import HTTPException, Request
from jose import JWTError, jwt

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
         "jti": secrets.token_urlsafe(16)},
        get_secret(),
        algorithm=ALGORITHM,
    )


def get_user_by_id(user_id: int) -> dict | None:
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, email, password_hash, role FROM dashboard_users WHERE id = ?",
            (user_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_user_by_email(email: str) -> dict | None:
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, email, password_hash, role FROM dashboard_users WHERE email = ?",
            (email,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_current_user(request: Request) -> dict:
    authorization = request.headers.get("authorization", "")
    token = None
    if authorization:
        scheme, _, value = authorization.partition(" ")
        if scheme.lower() == "bearer" and value:
            token = value
    else:
        token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise HTTPException(401, UNAUTHENTICATED, headers={"WWW-Authenticate": "Bearer"})
    try:
        payload = jwt.decode(token, get_secret(), algorithms=[ALGORITHM])
        user_id = int(payload["sub"])
        user = get_user_by_id(user_id)
        if user is None or user["role"] != payload.get("role"):
            raise ValueError("unknown user or changed role")
        return user
    except (JWTError, ValueError, KeyError, TypeError):
        raise HTTPException(401, UNAUTHENTICATED, headers={"WWW-Authenticate": "Bearer"}) from None
