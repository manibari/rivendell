"""Manage dashboard users from an interactive terminal."""

from __future__ import annotations

import argparse
import getpass
import sqlite3

from auth import hash_password
from lib.db import get_conn, init_db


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
    args = parser.parse_args(argv)

    init_db()
    conn = get_conn()
    try:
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
