import json
import os
import secrets
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import auth
import server
from lib import db
from terminal import links, settings
from terminal.app import create_app
from console import talks, trust

EMAIL = "owner@example.test"
LINK = "/api/console/terminal/link"


class TerminalCase(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path = self.home / "db"
        self.enterContext(patch.dict(os.environ, HOME=str(self.home),
                                     RIVENDELL_JWT_SECRET=secrets.token_hex(32),
                                     RIVENDELL_LEGACY_DB_PATH=str(self.path)))
        self.enterContext(patch.object(db, "DB_PATH", self.path))
        db.init_db()
        self.password = secrets.token_urlsafe()
        digest = auth.hash_password(self.password)
        for user, role in [(EMAIL, "owner"), ("second@example.test", "owner"),
                           ("viewer@example.test", "viewer")]:
            self.sql("INSERT INTO dashboard_users(email,password_hash,role) VALUES(?,?,?)",
                     (user, digest, role))
        self.token = auth.create_token(auth.get_user_by_id(1))
        self.dash = TestClient(server.app, headers={"origin": settings.DASHBOARD,
                                                    "authorization": "Bearer " + self.token})
        self.addCleanup(self.dash.close)
        self.folder = self.home / "app"
        self.agent = self.folder / ".claude/agents/drafter.md"
        self.agent.parent.mkdir(parents=True)
        self.agent.write_text("Test")
        for args in (["init", "-q", "-b", "main"],
                     ["remote", "add", "origin", "https://github.com/test/app"]):
            subprocess.run(["git", *args], cwd=self.folder, check=True)
        registry = self.home / ".claude/projects.json"
        registry.parent.mkdir()
        registry.write_text(json.dumps({"app": dict(repo=str(self.folder),
                                                     github_repo="test/app", default_branch="main")}))
        self.talk = talks.new_need("app")
        self.url = "/talk/" + self.talk.session_id
        self.issue = self.enterContext(patch.object(links, "issue", return_value={"number": 1}))
        self.app = create_app()
        self.client = TestClient(self.app, base_url=settings.ORIGIN, client=("127.0.0.1", 1))
        self.addCleanup(self.client.close)

    def sql(self, query, args=()):
        with closing(db.get_conn()) as conn, conn:
            return conn.execute(query, args).fetchall()

    def link(self, **params):
        response = self.dash.post(LINK, json={"project": "app", **(params or {"need": self.talk.key})})
        self.assertEqual(response.status_code, 200)
        return response.json()["link"]

    def post(self, path, **data):
        headers = {"origin": settings.ORIGIN}
        if path == "/approve":
            headers.update({"Sec-Fetch-Dest": "empty", "Sec-Fetch-Site": "same-origin"})
        return self.client.post(path, json=data, headers=headers)

    def login(self, value=None):
        value = value or self.link()
        response = self.post("/login", email=EMAIL, password=self.password, link=value)
        self.assertEqual(response.status_code, 200)
        return response.json()["id"]

    def approve(self):
        trust.approve("app", trust.fingerprint(self.folder), 1)
