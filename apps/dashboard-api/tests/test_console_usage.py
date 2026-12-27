import json
import os
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import server
import auth
from lib import db, tokens
from monitoring.usage import usage_store
from routes import console_usage

URL = "/api/console/usage"


class UsageApiTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.enterContext(patch.dict(os.environ, {
            "SK_CONSOLE_HOME": temp.name, "RIVENDELL_JWT_SECRET": secrets.token_hex(32),
            "RIVENDELL_USAGE_DB_PATH": str(self.home / "usage.db"),
        }))
        self.enterContext(patch.object(db, "DB_PATH", self.home / "test.db"))
        db.init_db()
        self.client = TestClient(server.app)
        self.addCleanup(self.client.close)

    def headers(self, role):
        conn = db.get_conn()
        try:
            cur = conn.execute("INSERT INTO dashboard_users (email,password_hash,role) VALUES (?,?,?)",
                               (role + "@example.test", auth.hash_password(secrets.token_hex()), role))
            conn.commit()
            token = auth.create_token(dict(id=cur.lastrowid, role=role))
            return {"Authorization": "Bearer " + token}
        finally:
            conn.close()

    def test_permissions(self):
        self.assertEqual(self.client.get(URL).status_code, 401)
        self.assertEqual(self.client.get(URL, headers=self.headers("viewer")).status_code, 403)

    def test_private_fields_and_cache(self):
        email, identity = "hidden@example.test", "fake-private-identity"
        quota = dict(accounts=[
            dict(source="codex", account_id=identity, label=email,
                 quota={"10080": dict(remaining_percent=17)}, advice=dict(rank=1)),
            dict(source="claude", account_id="fake-failure", error=email, quota={})])
        project = self.home / "Code/Personal/demo"
        (project / ".sk").mkdir(parents=True)
        (project / ".sk/court.json").write_text('{"repo":"example/demo"}')
        folder = self.home / ".local/state/sk/code-runs/write"
        folder.mkdir(parents=True)
        (folder / "summary.json").write_text(json.dumps(dict(
            repo="example/demo", ticket="ABC-3", used_tokens=10, usage=dict(input_tokens=8, output_tokens=2))))
        card = dict(id="ABC-3", number=42, gate=10, title=email + " " + identity)
        cached = dict(dir=str(project.resolve()), value=dict(repo="example/demo", cards=[card]))
        with patch.dict(console_usage.console._cache, {"demo": cached}), \
             patch.object(console_usage, "get_quota", return_value=quota), \
             patch.object(console_usage, "get_project_source_usage", return_value=({email: {"codex": 9}}, 0)):
            response = self.client.get(URL, headers=self.headers("owner"))
        self.assertEqual(response.status_code, 200)
        for value in (identity, email, "fake-failure", "account_id"):
            self.assertNotIn(value, response.text)
        data = response.json()
        self.assertEqual(data["accounts"][0]["name"], "Codex 帳號 A")
        self.assertEqual(data["accounts"][0]["left"], 17)
        self.assertIsNone(data["accounts"][1]["left"])
        self.assertEqual(data["tickets"]["rows"][0]["href"], "/dev/console/demo/card/42")

    def test_failure_is_local(self):
        with patch.object(console_usage, "get_quota", side_effect=ValueError("private")), \
             patch.object(console_usage, "get_project_source_usage", return_value=({}, 0)):
            response = self.client.get(URL, headers=self.headers("owner"))
        self.assertNotIn("private", response.text)
        data = response.json()
        self.assertIsNone(data["accounts"])
        self.assertFalse(data["sources"]["accounts"]["ok"])
        self.assertEqual(data["projects"]["rows"], [])
        self.assertEqual(data["tickets"]["rows"], [])

    def test_stored_day_edges_by_source(self):
        from datetime import datetime
        start = datetime.fromisoformat("2026-12-21T00:00:00+08:00")
        end = datetime.fromisoformat("2026-12-22T12:00:00+08:00")
        stamps = ("2026-12-20T18:00:00Z", "2026-12-21T01:00:00Z",
                  "2026-12-22T23:59:59Z", "2026-12-23T00:00:00Z")
        conn = usage_store.connect()
        self.addCleanup(conn.close)
        for source in ("claude", "codex", "gateway"):
            for i, stamp in enumerate(stamps):
                conn.execute("INSERT INTO usage_rows VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (source, source + stamp, "", stamp, stamp[:10], source,
                              "", f"project{i}", source, 2 ** i, 1, 0, 0, 0, 1))
        conn.commit()
        expected = tokens.get_filtered_usage("2026-12-21", "2026-12-22")
        rows, _ = tokens.get_project_source_usage(start, end)
        for source in ("claude", "codex", "gemini"):
            total = sum(row.get(source, 0) for row in rows.values())
            self.assertEqual(total, expected.sources[source]["tokens"])
            self.assertEqual(total, 8)

    def test_same_totals_as_filtered(self):
        from datetime import datetime
        start = datetime.fromisoformat("2026-12-21T00:00:00+08:00")
        end = datetime.fromisoformat("2026-12-22T00:00:00+08:00")
        conn = usage_store.connect()
        try:
            for source in ("claude", "codex", "gateway", "qwen"):
                model = "gemini-4-neon" if source == "gateway" else source
                conn.execute("INSERT INTO usage_rows VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (source, source, "", start.isoformat(), "2026-12-21", source,
                              "", "demo", model, 5, 7, 2, 0, 0, 1))
            conn.commit()
            expected = tokens.get_filtered_usage("2026-12-21", "2026-12-21")
            rows, price = tokens.get_project_source_usage(start, end)
            self.assertEqual(sum(sum(v.values()) for v in rows.values()), expected.total_tokens)
            self.assertEqual(rows["demo"], dict(claude=12, codex=12, gemini=12, qwen=12))
            self.assertEqual(price, expected.sources["gemini"]["cost_usd"])
            conn.execute("UPDATE usage_rows SET ts='2026-12-20T15:59:59Z' WHERE source='qwen'")
            conn.commit()
            self.assertEqual(tokens.get_project_source_usage(start, end)[0]["demo"]["qwen"], 12)
        finally:
            conn.close()
