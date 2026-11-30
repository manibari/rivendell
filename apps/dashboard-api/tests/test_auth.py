"""Dashboard authentication and authorization contract.

FastAPI TestClient needs the venv-only test dependency httpx2==2.16.2 for Starlette 1.3.1.
"""

import os
import secrets
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from jose import jwt

import auth
import auth_cli
import server
from lib import db


class AuthTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_path = db.DB_PATH
        db.DB_PATH = Path(self.temp.name) / "dashboard.db"
        db.init_db()
        self.env = patch.dict(os.environ, {"RIVENDELL_JWT_SECRET": "test-only-secret-not-for-production", "HOME": self.temp.name})
        self.env.start()
        self.client = TestClient(server.app)
        self.password = secrets.token_urlsafe(16)
        self.users = {}
        for role in ("owner", "viewer"):
            conn = db.get_conn()
            cursor = conn.execute(
                "INSERT INTO dashboard_users (email, password_hash, role) VALUES (?, ?, ?)",
                (f"{role}@example.test", auth.hash_password(self.password), role),
            )
            conn.commit()
            self.users[role] = {"id": cursor.lastrowid, "role": role}
            conn.close()

    def tearDown(self):
        self.client.close()
        self.env.stop()
        db.DB_PATH = self.old_path
        self.temp.cleanup()

    def headers(self, role):
        return {"Authorization": f"Bearer {auth.create_token(self.users[role])}"}

    def test_public_and_unauthenticated_routes(self):
        response = self.client.get("/api/agents")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"detail": "請先登入"})
        self.assertEqual(self.client.get("/api/ping").json(), {"ok": True})
        response = self.client.post("/api/auth/login", json={"email": "owner@example.test", "password": secrets.token_urlsafe(16)})
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("rv_session", response.cookies)

    def test_login_cookie_and_logout(self):
        response = self.client.post("/api/auth/login", json={"email": "owner@example.test", "password": self.password})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"email": "owner@example.test", "role": "owner"})
        self.assertIn("httponly", response.headers["set-cookie"].lower())
        self.assertEqual(self.client.get("/api/auth/me").status_code, 200)
        self.assertEqual(self.client.post("/api/auth/logout").status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

    def test_roles_and_invalid_tokens(self):
        self.assertEqual(self.client.get("/api/agents", headers=self.headers("owner")).status_code, 200)
        self.assertEqual(self.client.get("/api/agents", headers=self.headers("viewer")).status_code, 200)
        self.assertNotEqual(self.client.post("/api/projects", headers=self.headers("owner"), json={}).status_code, 403)
        response = self.client.post("/api/projects", headers=self.headers("viewer"), json={})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"detail": "沒有權限"})
        claims = {"sub": str(self.users["owner"]["id"]), "role": "owner",
                  "exp": datetime.now(timezone.utc) - timedelta(minutes=1)}
        expired = jwt.encode(claims, auth.get_secret(), algorithm="HS256")
        claims["exp"] = datetime.now(timezone.utc) + timedelta(minutes=1)
        for token in (expired, jwt.encode(claims, secrets.token_urlsafe(32), algorithm="HS256")):
            self.assertEqual(self.client.get("/api/agents", headers={"Authorization": f"Bearer {token}"}).status_code, 401)

    def test_secret_file_permissions(self):
        path = Path(self.temp.name) / "config" / "dashboard-jwt-secret"
        with patch.dict(os.environ, {"RIVENDELL_JWT_SECRET": ""}), patch.object(auth, "secret_path", return_value=path):
            self.assertTrue(auth.get_secret())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)

    def test_cli_rejects_short_or_mismatched_password(self):
        short = secrets.token_urlsafe(4)
        long = secrets.token_urlsafe(16)
        for first, second in ((short, short), (long, secrets.token_urlsafe(16))):
            with patch("auth_cli.getpass.getpass", side_effect=(first, second)):
                self.assertEqual(auth_cli.main(["add", "new@example.test"]), 1)
        conn = db.get_conn()
        try:
            self.assertEqual(conn.execute("SELECT count(*) FROM dashboard_users WHERE email = ?", ("new@example.test",)).fetchone()[0], 0)
        finally:
            conn.close()

    def run_script_token(self, *arguments):
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = auth_cli.main(["script-token", *arguments])
        return result, stdout.getvalue(), stderr.getvalue()

    def read_script_header(self):
        path = auth_cli.script_header_path()
        line = path.read_text().strip()
        self.assertTrue(line.startswith("Authorization: Bearer "))
        return path, line.removeprefix("Authorization: Bearer ")

    def test_script_token_creates_viewer_and_read_only_header(self):
        conn = db.get_conn()
        try:
            conn.execute("DELETE FROM dashboard_users")
            conn.commit()
        finally:
            conn.close()
        result, stdout, stderr = self.run_script_token()
        self.assertEqual(result, 0)
        path, token = self.read_script_header()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        self.assertIn(str(path), stdout)
        self.assertNotIn(token, stdout + stderr)
        user = auth.get_user_by_email(auth_cli.SCRIPT_EMAIL)
        self.assertEqual(user["role"], "viewer")
        claims = jwt.decode(token, auth.get_secret(), algorithms=[auth.ALGORITHM])
        self.assertEqual(claims["sub"], str(user["id"]))
        self.assertEqual(claims["role"], "viewer")
        self.assertGreater(claims["exp"], (datetime.now(timezone.utc) + timedelta(days=364)).timestamp())
        headers = {"Authorization": f"Bearer {token}"}
        self.assertEqual(self.client.get("/api/agents", headers=headers).status_code, 200)
        self.assertEqual(self.client.post("/api/projects", headers=headers, json={}).status_code, 403)
        for password in (self.password, secrets.token_urlsafe(32), ""):
            response = self.client.post("/api/auth/login", json={"email": auth_cli.SCRIPT_EMAIL, "password": password})
            self.assertEqual(response.status_code, 401)

    def test_script_token_reuses_and_forces_rotation(self):
        self.assertEqual(self.run_script_token()[0], 0)
        path, first = self.read_script_header()
        original = path.read_bytes()
        result, stdout, stderr = self.run_script_token()
        self.assertEqual(result, 0)
        self.assertIn("未變更", stdout)
        self.assertEqual(path.read_bytes(), original)
        self.assertNotIn(first, stdout + stderr)
        result, stdout, stderr = self.run_script_token("--force")
        self.assertEqual(result, 0)
        _, second = self.read_script_header()
        self.assertNotEqual(second, first)
        self.assertNotIn(second, stdout + stderr)
        with patch.object(Path, "read_text", side_effect=PermissionError):
            result, stdout, stderr = self.run_script_token()
        self.assertEqual(result, 0)
        _, third = self.read_script_header()
        self.assertNotEqual(third, second)
        self.assertNotIn(third, stdout + stderr)

    def test_script_token_replaces_wrong_secret_and_near_expiry(self):
        self.assertEqual(self.run_script_token()[0], 0)
        path, original = self.read_script_header()
        user = auth.get_user_by_email(auth_cli.SCRIPT_EMAIL)
        claims = {"sub": str(user["id"]), "role": "viewer",
                  "exp": datetime.now(timezone.utc) + timedelta(days=365)}
        for secret, subject, expiry in (
            ("another-test-secret", claims["sub"], claims["exp"]),
            (auth.get_secret(), claims["sub"], datetime.now(timezone.utc) + timedelta(days=10)),
            (auth.get_secret(), str(self.users["viewer"]["id"]), claims["exp"]),
        ):
            stale = jwt.encode({**claims, "sub": subject, "exp": expiry}, secret, algorithm=auth.ALGORITHM)
            path.write_text(f"Authorization: Bearer {stale}\n")
            result, stdout, stderr = self.run_script_token()
            self.assertEqual(result, 0)
            _, replacement = self.read_script_header()
            self.assertNotEqual(replacement, stale)
            self.assertNotIn(replacement, stdout + stderr)
            self.assertEqual(self.client.get("/api/agents", headers={"Authorization": f"Bearer {replacement}"}).status_code, 200)
        self.assertNotEqual(original, replacement)


if __name__ == "__main__":
    unittest.main()
