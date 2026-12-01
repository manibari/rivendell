"""Regression tests for the shared agents response cache."""

import os
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

import auth
import server
from lib import db
from routes.agents import api


class AgentsCacheTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_path = db.DB_PATH
        db.DB_PATH = Path(self.temp.name) / "dashboard.db"
        db.init_db()
        self.env = patch.dict(os.environ, {
            "RIVENDELL_JWT_SECRET": "test-only-secret-not-for-production",
            "HOME": self.temp.name,
        })
        self.env.start()
        self.client = TestClient(server.app)
        conn = db.get_conn()
        try:
            cursor = conn.execute(
                "INSERT INTO dashboard_users (email, password_hash, role) VALUES (?, ?, ?)",
                ("owner@example.test", "unused", "owner"),
            )
            conn.commit()
            self.headers = {
                "Authorization": f"Bearer {auth.create_token({'id': cursor.lastrowid, 'role': 'owner'})}"
            }
        finally:
            conn.close()
        api._clear_agents_cache()

    def tearDown(self):
        api._clear_agents_cache()
        self.client.close()
        self.env.stop()
        db.DB_PATH = self.old_path
        self.temp.cleanup()

    def get_agents(self):
        response = self.client.get("/api/agents", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_reuses_result_within_five_seconds(self):
        with patch.object(api, "list_agents", return_value=[]) as listing, \
             patch.object(api, "get_last_success_time", return_value=None), \
             patch.object(api, "get_today_agent_cost", return_value=0):
            first = self.get_agents()
            self.assertEqual(self.get_agents(), first)
        self.assertEqual(listing.call_count, 1)
        self.assertEqual(first, {
            "metrics": {"total": 0, "running": 0, "last_success": None, "today_cost": 0},
            "agents": [],
            "by_project": {},
        })

    def test_concurrent_calls_share_one_build(self):
        building = threading.Event()
        release = threading.Event()
        second_started = threading.Event()

        def list_once():
            building.set()
            self.assertTrue(release.wait(5))
            return []

        def second_get():
            second_started.set()
            return self.get_agents()

        with patch.object(api, "list_agents", side_effect=list_once) as listing, \
             patch.object(api, "get_last_success_time", return_value=None), \
             patch.object(api, "get_today_agent_cost", return_value=0):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(self.get_agents)
                self.assertTrue(building.wait(5))
                second = pool.submit(second_get)
                self.assertTrue(second_started.wait(5))
                time.sleep(0.05)
                release.set()
                self.assertEqual(first.result(timeout=5), second.result(timeout=5))
        self.assertEqual(listing.call_count, 1)

    def test_rebuilds_after_ttl(self):
        clock = SimpleNamespace(monotonic=lambda: 100.0)
        with patch.object(api, "time", clock), \
             patch.object(api, "list_agents", return_value=[]) as listing, \
             patch.object(api, "get_last_success_time", return_value=None), \
             patch.object(api, "get_today_agent_cost", return_value=0):
            self.get_agents()
            clock.monotonic = lambda: 104.9
            self.get_agents()
            clock.monotonic = lambda: 105.0
            self.get_agents()
        self.assertEqual(listing.call_count, 2)

    def test_successful_action_invalidates_cache(self):
        with patch.object(api, "list_agents", return_value=[]) as listing, \
             patch.object(api, "get_last_success_time", return_value=None), \
             patch.object(api, "get_today_agent_cost", return_value=0), \
             patch.object(api, "load_agent", return_value=True):
            self.get_agents()
            response = self.client.post(
                "/api/agents/load", headers=self.headers, json={"label": "test-agent"}
            )
            self.assertEqual(response.status_code, 200)
            self.get_agents()
        self.assertEqual(listing.call_count, 2)


if __name__ == "__main__":
    unittest.main()
