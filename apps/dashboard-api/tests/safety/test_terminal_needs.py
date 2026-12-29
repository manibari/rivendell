import json
import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient

if __package__:
    from .terminal_case import TerminalCase, LINK
else:
    from terminal_case import TerminalCase, LINK

import auth
import server
from console import drafter, talks
from terminal import settings

BASE = "/api/console/app/needs"


class NeedsTest(TerminalCase):
    def setUp(self):
        super().setUp()
        self.close_url = f"{BASE}/{self.talk.key}/close"
        self.start = self.enterContext(patch.object(drafter.Driver, "launch"))
        self.stop = self.enterContext(patch.object(drafter, "stop", return_value=True))
        self.status = self.enterContext(patch.object(drafter, "status", return_value="running"))

    def tearDown(self):
        self.start.assert_not_called()
        super().tearDown()

    def test_refusals(self):
        viewer = auth.create_token(auth.get_user_by_id(3))
        guest = TestClient(server.app, headers={"origin": settings.DASHBOARD})
        self.addCleanup(guest.close)
        for method, path in (("GET", BASE), ("POST", BASE), ("POST", self.close_url)):
            def call(client, url=path, **headers):
                return client.request(method, url, headers=headers,
                                      json={} if method == "POST" else None).status_code

            self.assertEqual(call(guest), 401)
            self.assertEqual(call(guest, authorization="Bearer " + viewer), 403)
            self.assertEqual(call(self.dash, origin=settings.ORIGIN), 403)
            self.assertEqual(call(self.dash, path.replace("/app/", "/missing/")), 404)
            if method == "POST":
                self.assertEqual(self.dash.post(path, content="{}").status_code, 415)
                self.assertEqual(self.dash.post(path, json=[]).status_code, 400)
        self.stop.assert_not_called()
        self.status.assert_not_called()
        self.assertEqual(talks.list_needs("app"), [self.talk])

    def test_wrong_need(self):
        registry = self.home / ".claude/projects.json"
        entries = json.loads(registry.read_text())
        entries["other"] = entries["app"]
        registry.write_text(json.dumps(entries))
        for key in (str(uuid.uuid4()), talks.new_need("other").key, "1"):
            self.assertEqual(self.dash.post(f"{BASE}/{key}/close", json={}).status_code, 404)
            self.assertEqual(self.dash.post(LINK, json={"project": "app", "need": key}).status_code, 404)
        self.stop.assert_not_called()
        self.assertEqual([row["id"] for row in self.dash.get(BASE).json()], [self.talk.key])

    def test_lifecycle(self):
        first, second = [self.dash.post(BASE, json={}).json()["id"] for _ in range(2)]
        self.status.assert_not_called()
        self.status.side_effect = ["stopped", drafter.DrafterError(), "running"]
        rows = self.dash.get(BASE).json()
        self.assertEqual([row["id"] for row in rows], [second, first, self.talk.key])
        self.assertEqual([row["status"] for row in rows], ["已經停了", "不知道", "執行中"])
        self.assertTrue(rows[0]["started_at"])
        self.assertEqual(self.dash.post(self.close_url, json={}).json(), {"stopped": True})
        self.stop.assert_called_once_with(self.talk)
        self.assertEqual(self.dash.post(self.close_url, json={}).status_code, 404)

    def test_origins(self):
        self.assertEqual(self.dash.post(LINK, json={"project": "app", "need": self.talk.key})
                         .json()["url"], settings.ORIGIN)
        for path in (BASE, self.close_url, LINK):
            response = self.dash.post(path, json={}, headers={"origin": "http://localhost"})
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json()["dashboard"], settings.DASHBOARD)
