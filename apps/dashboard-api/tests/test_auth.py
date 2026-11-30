"""Dashboard authentication and authorization contract.

FastAPI TestClient needs the venv-only test dependency httpx2==2.16.2 for Starlette 1.3.1.
"""

import os
import secrets
import stat
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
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
        self.env = patch.dict(os.environ, {"RIVENDELL_JWT_SECRET": "test-only-secret-not-for-production"})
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


if __name__ == "__main__":
    unittest.main()
