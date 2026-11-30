"""Manage dashboard users and local script authentication."""

from __future__ import annotations

import argparse
import getpass
import os
import secrets
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jose import JWTError, jwt

from auth import ALGORITHM, create_token, get_secret, hash_password
from lib.db import get_conn, init_db

SCRIPT_EMAIL = "scripts@rivendell.local"
SCRIPT_TOKEN_DAYS = 365


def script_header_path() -> Path:
    return Path.home() / ".config" / "rivendell" / "dashboard-api-header"


def script_token_valid(path: Path, user_id: int) -> bool:
    try:
        line = path.read_text().strip()
        prefix = "Authorization: Bearer "
        if not line.startswith(prefix):
            return False
        payload = jwt.decode(line[len(prefix):], get_secret(), algorithms=[ALGORITHM])
        return (payload.get("sub") == str(user_id)
                and payload.get("role") == "viewer"
                and datetime.fromtimestamp(payload["exp"], timezone.utc)
                >= datetime.now(timezone.utc) + timedelta(days=30))
    except (OSError, UnicodeError, JWTError, ValueError, KeyError, TypeError, OverflowError):
        return False


def write_script_header(path: Path, token: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd, temporary = tempfile.mkstemp(prefix=".dashboard-api-header-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as header:
            header.write(f"Authorization: Bearer {token}\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def script_token(conn: sqlite3.Connection, force: bool) -> int:
    row = conn.execute(
        "SELECT id, role FROM dashboard_users WHERE email = ?", (SCRIPT_EMAIL,)
    ).fetchone()
    if row is None:
        password_hash = hash_password(secrets.token_urlsafe(32))
        cursor = conn.execute(
            "INSERT INTO dashboard_users (email, password_hash, role) VALUES (?, ?, ?)",
            (SCRIPT_EMAIL, password_hash, "viewer"),
        )
        conn.commit()
        user_id = cursor.lastrowid
    else:
        user_id = row["id"]
        if row["role"] != "viewer":
            print("腳本帳號權限不正確")
            return 1
    path = script_header_path()
    if not force and script_token_valid(path, user_id):
        print(f"未變更 {path}")
        return 0
    token = create_token({"id": user_id, "role": "viewer"}, days=SCRIPT_TOKEN_DAYS)
    write_script_header(path, token)
    expiry = datetime.fromtimestamp(
        jwt.decode(token, get_secret(), algorithms=[ALGORITHM])["exp"], timezone.utc
    ).date()
    print(f"{path} {expiry:%Y-%m-%d}")
    return 0


def read_password() -> str:
    first = getpass.getpass("新密碼：")
    second = getpass.getpass("再次輸入密碼：")
    if first != second:
        raise ValueError("兩次密碼不一致")
    if len(first) < 10:
        raise ValueError("密碼至少需要 10 個字元")
    return first


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="管理 rivendell 登入帳號")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="新增帳號")
    add.add_argument("email")
    add.add_argument("--role", choices=("owner", "viewer"), default="owner")
    passwd = commands.add_parser("passwd", help="變更密碼")
    passwd.add_argument("email")
    script = commands.add_parser("script-token", help="建立本機腳本用的唯讀憑證")
    script.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)

    init_db()
    conn = get_conn()
    try:
        if args.command == "script-token":
            return script_token(conn, args.force)
        if args.command == "passwd":
            if conn.execute("SELECT 1 FROM dashboard_users WHERE email = ?", (args.email,)).fetchone() is None:
                print("找不到帳號")
                return 1
        elif conn.execute("SELECT 1 FROM dashboard_users WHERE email = ?", (args.email,)).fetchone():
            print("帳號已存在")
            return 1
        try:
            password_hash = hash_password(read_password())
        except ValueError as exc:
            print(exc)
            return 1
        if args.command == "add":
            conn.execute(
                "INSERT INTO dashboard_users (email, password_hash, role) VALUES (?, ?, ?)",
                (args.email, password_hash, args.role),
            )
        else:
            conn.execute("UPDATE dashboard_users SET password_hash = ? WHERE email = ?",
                         (password_hash, args.email))
        conn.commit()
        print("帳號已更新")
        return 0
    except sqlite3.IntegrityError:
        print("無法更新帳號")
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
