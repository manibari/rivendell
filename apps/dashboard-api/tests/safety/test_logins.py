"""Server-side login and cross-process revocation contracts."""

import asyncio
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from jose import jwt

import auth
import auth_cli
import login_state
import server
from lib import db


EMAIL = "user@example.test"
API = Path(__file__).resolve().parents[2]
LOGOUT = "/api/auth/logout"


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


class Safety(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = home / "test.sqlite"
        self.enterContext(patch.dict(os.environ, HOME=str(home),
                                     RIVENDELL_JWT_SECRET=secrets.token_hex(32),
                                     RIVENDELL_LEGACY_DB_PATH=str(self.path)))
        self.enterContext(patch.object(db, "DB_PATH", self.path))
        self.password = secrets.token_urlsafe(16)
        self.digest = auth.hash_password(self.password)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("""CREATE TABLE dashboard_users (
                id INTEGER PRIMARY KEY, email TEXT UNIQUE, role TEXT, password_hash TEXT)""")
            conn.execute("INSERT INTO dashboard_users VALUES (1, ?, 'viewer', ?)", (EMAIL, self.digest))
        self.enterContext(redirect_stdout(StringIO()))
        self.client = TestClient(server.app)
        self.addCleanup(self.client.close)
        self.claims = dict(sub="1", role="viewer", jti=secrets.token_hex(16), exp=int(time.time()) + 90)
        self.old = jwt.encode(self.claims, auth.get_secret())

    def sql(self, query):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            return conn.execute(query).fetchall()

    def login(self):
        response = self.client.post("/api/auth/login", json=dict(email=EMAIL, password=self.password))
        self.assertEqual(response.status_code, 200)
        self.assertIn("samesite=lax", response.headers["set-cookie"].lower())
        return response.cookies[auth.COOKIE_NAME]

    def me(self, token):
        return self.client.get("/api/auth/me", headers=bearer(token))

    def test_migration(self):
        for _ in range(2):
            db.init_db()
            self.assertEqual(self.me(self.old).status_code, 200)
            self.assertTrue(auth.get_user_by_email(EMAIL)["password_hash"] == self.digest)
            self.assertEqual(self.sql("SELECT login_version FROM dashboard_users"), [(1,)])
            self.assertEqual(self.sql("SELECT * FROM dashboard_ended_logins"), [])

    def test_concurrent_migration(self):
        code = """
import auth, sys
from lib import db
print('ready', flush=True)
sys.stdin.readline()
db.init_db()
"""
        children = [self.enterContext(subprocess.Popen(
            [sys.executable, "-c", code], cwd=API, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, text=True)) for _ in range(2)]
        for child in children:
            self.addCleanup(child.kill)
            self.assertEqual(child.stdout.readline().strip(), "ready")
        for child in children:
            child.stdin.write("\n")
            child.stdin.flush()
        for child in children:
            self.assertEqual(child.wait(timeout=10), 0)
        self.assertEqual(self.me(self.old).status_code, 200)

    def test_logout_same_origin(self):
        db.init_db()
        lan = "192.168.1.20:3000"
        for origin, header, host in (
            ("http://" + lan, "X-Forwarded-Host", lan),
            ("http://" + lan, "Host", lan),
            ("https://Dashboard.local", "Host", "dashboard.LOCAL:443"),
            ("http://dashboard.local:80", "X-Forwarded-Host", "dashboard.local"),
        ):
            with self.subTest(origin=origin, header=header):
                token = self.login()
                response = self.client.post(LOGOUT, headers={"Origin": origin, header: host})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.me(token).status_code, 401)

    def test_logout_refuses_invalid_origins(self):
        db.init_db()
        token = self.login()
        host = "192.168.1.20:3000"
        origin = ("Origin", "http://" + host)
        forwarded = ("X-Forwarded-Host", host)
        for headers in (
            [origin, ("Host", host), ("X-Forwarded-Host", "192.168.1.20:3001")],
            [("Origin", "http://192.168.1.20.example.org:3000"), forwarded],
            [("Origin", "null"), forwarded],
            [("Origin", "http://user@" + host), forwarded],
            [("Origin", "http://" + host + "/"), forwarded],
            [origin, origin, forwarded],
            [("Origin", f"http://{host}, http://{host}"), forwarded],
            [origin, forwarded, forwarded],
            [origin, ("X-Forwarded-Host", f"{host}, {host}")],
        ):
            with self.subTest(headers=headers):
                response = self.client.post(LOGOUT, headers=headers)
                self.assertEqual(response.status_code, 403)
                self.assertNotIn("set-cookie", response.headers)
                self.assertEqual(self.me(token).status_code, 200)

    def test_logout_and_origin(self):
        db.init_db()
        other = self.login()
        token = self.login()
        for origin in ("null", "https://other.invalid"):
            response = self.client.post(LOGOUT, headers={"Origin": origin})
            self.assertEqual(response.status_code, 403)
            self.assertNotIn("set-cookie", response.headers)
            self.assertEqual(self.me(token).status_code, 200)
        response = self.client.post(LOGOUT, headers={"Origin": "http://localhost:3000"})
        self.assertEqual(response.json(), {"ok": True})
        self.assertNotIn(auth.COOKIE_NAME, self.client.cookies)
        self.assertEqual(self.me(token).status_code, 401)
        self.assertEqual(self.me(other).status_code, 200)
        for headers in ({}, bearer("bad"), bearer(token), bearer(other)):
            self.assertEqual(self.client.post(LOGOUT, headers=headers).json(), {"ok": True})
        self.assertEqual(self.me(other).status_code, 401)
        rows = self.sql("SELECT jti, user_id, expires_at, ended_at FROM dashboard_ended_logins")
        self.assertEqual(len(rows), 2)
        for copied in (token, other):
            claims = jwt.get_unverified_claims(copied)
            self.assertTrue(any(row[:3] == (claims["jti"], 1, claims["exp"]) and row[3] for row in rows))
            self.assertFalse(copied in str(rows))

    def test_account_changes(self):
        db.init_db()
        for command in (["passwd", EMAIL], ["role", EMAIL, "owner"],
                        ["logout-all", EMAIL]):
            tokens = [self.login(), self.login(), self.old]
            if command[0] == "passwd":
                self.password = secrets.token_urlsafe(16)
            with patch("getpass.getpass", return_value=self.password):
                self.assertEqual(auth_cli.main(command), 0)
            for token in tokens:
                self.assertEqual(self.me(token).status_code, 401)
            self.assertEqual(self.me(self.login()).status_code, 200)
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(auth_cli.main(["role", EMAIL, "viewer"]), 1)
        self.assertIn("最後一位", output.getvalue())
        self.assertEqual(self.sql("SELECT role, login_version FROM dashboard_users"), [("owner", 4)])

    def test_role_round_trip(self):
        db.init_db()
        self.sql("INSERT INTO dashboard_users VALUES (2, 'second@example.test', 'owner', '', 1)")
        for role in ("owner", "viewer"):
            self.assertEqual(auth_cli.main(["role", EMAIL, role]), 0)
        self.assertEqual(self.me(self.old).status_code, 401)

    def test_atomic_changes(self):
        db.init_db()
        self.sql("""CREATE TRIGGER fail_version BEFORE UPDATE OF login_version ON dashboard_users
                    BEGIN SELECT RAISE(ABORT, 'blocked'); END""")
        for command in (["passwd", EMAIL], ["role", EMAIL, "owner"], ["logout-all", EMAIL]):
            with patch("getpass.getpass", return_value=secrets.token_urlsafe(16)):
                self.assertEqual(auth_cli.main(command), 1)
            self.assertTrue(self.sql("SELECT role, password_hash FROM dashboard_users") == [("viewer", self.digest)])
            self.assertEqual(self.me(self.old).status_code, 200)

    def test_script_renewal(self):
        db.init_db()

        def issue():
            self.assertEqual(auth_cli.main(["script-token"]), 0)
            token = auth_cli.script_header_path().read_text().strip().split()[-1]
            self.assertEqual(self.me(token).status_code, 200)
            return token

        first = issue()
        self.client.post(LOGOUT, headers=bearer(first))
        self.assertEqual(self.me(first).status_code, 401)
        second = issue()
        self.assertEqual(auth_cli.main(["logout-all", auth_cli.SCRIPT_EMAIL]), 0)
        self.assertEqual(self.me(second).status_code, 401)
        self.assertEqual(jwt.get_unverified_claims(issue())["login_version"], 2)

    def test_invalid_claims(self):
        db.init_db()
        body = self.old.split(".")[1]
        tokens = [jwt.encode(self.claims, secrets.token_hex(32)), f"eyJhbGciOiJub25lIn0.{body}."]
        for change in ({"sub": "999"}, {"role": "owner"}, {"login_version": 2},
                       {"exp": int(time.time())}, {"jti": ""}):
            tokens.append(jwt.encode(self.claims | change, auth.get_secret()))
        for key in ("jti", "exp"):
            tokens.append(jwt.encode({k: v for k, v in self.claims.items() if k != key}, auth.get_secret()))
        for token in tokens:
            self.assertEqual(self.me(token).status_code, 401)

    def test_no_disclosure(self):
        db.init_db()
        with (self.assertLogs(level="INFO") as logs, redirect_stdout(StringIO()) as out,
              redirect_stderr(StringIO()) as err):
            responses = [self.me(self.old), self.client.post(LOGOUT, headers=bearer(self.old)), self.me(self.old)]
        text = out.getvalue() + err.getvalue() + str(logs.output)
        for response in responses:
            text += response.text + str(dict(response.headers))
        for value in (self.old, self.claims["jti"], self.digest):
            self.assertFalse(value in text)

    def unavailable(self):
        response = self.client.get("/api/agents", headers=bearer(self.old))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "暫時無法確認登入狀態，請稍後再試"})

    def test_missing_table(self):
        db.init_db()
        self.sql("DROP TABLE dashboard_ended_logins")
        self.unavailable()

    def test_lock(self):
        db.init_db()
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("BEGIN EXCLUSIVE")
            self.unavailable()

    def test_unreadable(self):
        db.init_db()
        self.path.chmod(0)
        try:
            self.unavailable()
        finally:
            self.path.chmod(0o600)

    def test_failed_logout(self):
        db.init_db()
        token = self.login()
        self.sql("""CREATE TRIGGER fail_logout BEFORE INSERT ON dashboard_ended_logins
                    BEGIN SELECT RAISE(ABORT, 'blocked'); END""")
        response = self.client.post(LOGOUT)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("set-cookie", response.headers)
        self.assertEqual(self.me(token).status_code, 200)

    def test_watch_interval(self):
        db.init_db()

        async def observe():
            reads = []
            start = time.monotonic()

            def record(mode):
                reads.append(time.monotonic() - start)
                return connect(mode)

            connect = login_state._connect
            with patch.object(login_state, "_connect", side_effect=record):
                task = asyncio.create_task(login_state.watch(self.old))
                await asyncio.wait([task], timeout=2.4)
                self.assertFalse(task.done())
                self.assertEqual(len(reads), 2)
                self.assertGreaterEqual(reads[1] - reads[0], 1.99)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        asyncio.run(observe())

    def test_watch_process(self):
        db.init_db()
        code = """
import sys, auth_cli, login_state, getpass, secrets
action, email = sys.argv[1:]
if action == 'logout':
    login_state.end_login(login_state.check(sys.stdin.read()))
else:
    password = secrets.token_urlsafe(16)
    getpass.getpass = lambda prompt: password
    raise SystemExit(auth_cli.main([action, email] + (['owner'] if action == 'role' else [])))
"""

        async def observe(action):
            token = auth.create_token(auth.get_user_by_email(EMAIL))
            task = asyncio.create_task(login_state.watch(token))
            await asyncio.wait([task], timeout=0.15)
            self.assertFalse(task.done())
            child = await asyncio.create_subprocess_exec(
                sys.executable, "-c", code, action, EMAIL, cwd=API, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            await child.communicate(token.encode())
            self.assertEqual(child.returncode, 0)
            await asyncio.wait_for(task, 5)
            self.assertEqual(self.me(token).status_code, 401)

        for action in ("logout", "passwd", "role"):
            with self.subTest(action=action):
                asyncio.run(observe(action))

    def test_watch_expiry_and_failure(self):
        db.init_db()

        async def observe():
            start = time.monotonic()
            threads = set()

            def clock():
                threads.add(threading.get_ident())
                return self.claims["exp"] - 0.25 + time.monotonic() - start

            await asyncio.wait_for(login_state.watch(self.old, clock=clock), 1)
            self.assertGreaterEqual(time.monotonic() - start, 0.24)
            self.assertGreater(len(threads), 1)
            task = asyncio.create_task(login_state.watch(self.old, interval=0.05))
            await asyncio.wait([task], timeout=0.2)
            self.assertFalse(task.done())
            self.sql("DROP TABLE dashboard_users")
            await asyncio.wait_for(task, 1)
            await asyncio.wait_for(login_state.watch("bad"), 1)

        asyncio.run(observe())
