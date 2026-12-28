import asyncio
import threading
import time
from unittest.mock import patch

from starlette.testclient import WebSocketDenialResponse
from starlette.websockets import WebSocketDisconnect

import auth
import login_state
from terminal import settings, bridge

if __package__:
    from .terminal_case import TerminalCase, EMAIL, LINK
else:
    from terminal_case import TerminalCase, EMAIL, LINK

from console import drafter, talks


class TerminalSafety(TerminalCase):
    def setUp(self):
        super().setUp()
        self.driver = self.enterContext(patch.object(drafter, "start"))
        self.addCleanup(self.driver.assert_not_called)

    def ws(self, path=None, **headers):
        return self.client.websocket_connect(settings.SOCKET + (path or self.url), headers=headers)

    def refused(self, code, path=None):
        with self.assertRaises(WebSocketDisconnect) as error:
            with self.ws(path, origin=settings.ORIGIN) as ws:
                ws.receive_bytes()
        self.assertEqual(error.exception.code, code)

    def denied(self, status=403, **headers):
        with self.assertRaises(WebSocketDenialResponse) as error:
            with self.ws(**headers):
                self.fail()
        self.assertEqual(error.exception.status_code, status)

    def test_no_cookie(self):
        self.refused(4401)

    def test_dashboard_cookie(self):
        self.client.cookies.set(settings.COOKIE, self.token)
        self.refused(4401)

    def test_wrong_host(self):
        for host in ["localhost:8007", "127.0.0.1:8007", "dash.sk.localhost:3000"]:
            self.denied(421, host=host)
            for path in ("/open", "/static/page.js", "/unknown"):
                self.assertEqual(self.client.get(path, headers={"host": host}).status_code, 421)

    def test_wrong_origin(self):
        self.denied(origin=settings.DASHBOARD)
        self.assertEqual(self.dash.post(LINK, headers={"origin": settings.ORIGIN},
                                        json={}).status_code, 403)

    def test_missing_origin(self):
        self.denied()

    def test_null_origin(self):
        self.denied(origin="null")

    def test_forwarded(self):
        for key in ("forwarded", "x-forwarded-proto", "x-forwarded-for"):
            self.denied(origin=settings.ORIGIN, **{key: "https"})
            self.assertEqual(self.client.get("/open", headers={key: "x"}).status_code, 403)

    def test_form(self):
        for path in ("/login", "/logout", "/talk", "/approve"):
            self.assertEqual(self.client.post(path, data={"a": 1},
                                              headers={"origin": settings.ORIGIN}).status_code, 415)

    def test_link_twice(self):
        value = self.link()
        self.login(value)
        self.assertEqual(self.post("/talk", link=value).status_code, 401)

    def test_old_link(self):
        value = self.link()
        self.sql("UPDATE terminal_links SET expires=0")
        result = self.post("/login", email=EMAIL, password=self.password, link=value)
        self.assertEqual(result.status_code, 409)
        self.assertNotIn("set-cookie", result.headers)

    def test_other_user(self):
        self.assertEqual(self.post("/login", email="second@example.test", password=self.password,
                                   link=self.link()).status_code, 401)

    def test_viewer(self):
        self.dash.headers["authorization"] = "Bearer " + auth.create_token(auth.get_user_by_id(3))
        self.assertEqual(self.dash.post(LINK, json={"project":"app", "need":self.talk.key}).status_code, 403)

    def test_different_parent(self):
        self.login()
        self.dash.headers["authorization"] = "Bearer " + auth.create_token(auth.get_user_by_id(1))
        value = self.link()
        self.assertEqual(self.post("/talk", link=value).status_code, 401)
        self.login(value)

    def test_other_talk(self):
        self.login()
        other = talks.new_need("app")
        self.refused(4403, "/talk/" + other.session_id)
        result = self.post("/talk", link=self.link(need=other.key))
        self.assertEqual(result.json()["id"], other.session_id)

    def test_project_issue_mismatch(self):
        path = "/talk/" + self.login(self.link(issue=1))
        self.issue.return_value = {"number":1, "repo":"other/app"}
        self.refused(4404, path)

    def test_no_approval(self):
        self.login()
        self.refused(4409)

    def test_changed_file(self):
        talk_id = self.login()
        review = self.post("/review", id=talk_id).json()["review"]
        self.assertTrue(self.post("/approve", id=talk_id, fingerprint=review["fingerprint"]).json()["ready"])
        self.agent.write_text("Changed")
        result = self.post("/approve", id=talk_id, fingerprint=review["fingerprint"]).json()
        self.assertNotEqual(result["review"]["fingerprint"], review["fingerprint"])
        self.refused(4409)

    def test_rate_limit(self):
        for i in range(6):
            response = self.post("/login", email=EMAIL if i % 2 else "missing@example.test",
                                 password="wrong")
            self.assertEqual(response.status_code, 401 if i < 5 else 429)

    def test_viewer_limits(self):
        talk_id = self.login()
        self.app.state.store.viewers[:] = [talk_id] * 4
        self.refused(4429)
        self.app.state.store.viewers[:] = ["another"] * 8
        self.refused(4429)

    def test_bad_origin_on_post(self):
        for origin in ("null", settings.DASHBOARD, settings.ORIGIN + "/", None):
            headers = {"origin": origin} if origin else {}
            for path in ("/login", "/logout", "/talk", "/approve"):
                self.assertEqual(self.client.post(path, json={}, headers=headers).status_code, 403)

    def test_unresolved(self):
        talk_id = self.login()
        (self.folder / ".mcp.json").write_text("{")
        result = self.post("/review", id=talk_id).json()["review"]
        self.assertTrue(result["unresolved"])
        answer = self.post("/approve", id=talk_id, fingerprint=result["fingerprint"])
        self.assertTrue(answer.json()["review"]["unresolved"])
        self.refused(4409)

    def test_cookie_flags_and_digest(self):
        value = self.link()
        rows = self.sql("SELECT length(digest) FROM terminal_links")
        self.assertEqual(rows[0][0], 32)
        response = self.post("/login", email=EMAIL, password=self.password, link=value)
        flags = response.headers["set-cookie"].partition(";")[2].lower()
        for flag in ("httponly", "samesite=strict", "path=/"):
            self.assertIn(flag, flags)
        self.assertNotIn("domain", flags)
        self.assertFalse(self.sql("SELECT 1 FROM terminal_links"))
        self.assertEqual([len(k) for k in self.app.state.store.sessions], [32])

    def test_headers(self):
        for path in ("/open", "/static/page.js", "/docs", "/openapi.json"):
            result = self.client.get(path)
            self.assertEqual(result.status_code, 404 if path in ("/docs", "/openapi.json") else 200)
            self.assertIn("frame-ancestors " + settings.DASHBOARD,
                          result.headers["content-security-policy"])
            self.assertEqual(result.headers["cache-control"], "no-store")
            self.assertNotIn("access-control-allow-origin", result.headers)


class Revocation(TerminalCase):
    def setUp(self):
        super().setUp()
        self.approve()
        self.login()
        self.driver = self.enterContext(patch.object(drafter, "start"))
        self.started = threading.Event()

        async def fake(ws, command, session):
            self.started.set()
            return await bridge.inputs(ws, -1, session)

        self.enterContext(patch.object(bridge, "attach", fake))
        self.session = next(iter(self.app.state.store.sessions.values()))

    def revoked(self, action):
        url = settings.SOCKET + self.url
        headers = {"origin": settings.ORIGIN}
        with self.client.websocket_connect(url, headers=headers) as ws:
            self.assertTrue(self.started.wait(3))
            start = time.monotonic()
            action()
            with self.assertRaises(WebSocketDisconnect) as exc:
                ws.receive_bytes()
            self.assertEqual(exc.exception.code, 4401)
            self.assertLess(time.monotonic() - start, 5)
        self.driver.reset_mock()
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect(url, headers=headers):
                self.fail()
        self.driver.assert_not_called()
        with patch.object(bridge.os, "write") as write:
            asyncio.run(bridge.inputs(None, -1, self.session))
            write.assert_not_called()

    def test_logout(self):
        self.revoked(lambda: login_state.end_login(login_state.check(self.token)))

    def test_terminal_logout(self):
        self.revoked(lambda: self.post("/logout"))

    def test_expiry(self):
        self.revoked(lambda: setattr(self.session, "expires", time.time()))

    def test_new_password(self):
        self.revoked(lambda: self.sql("UPDATE dashboard_users SET password_hash=?, "
                                     "login_version=login_version+1 WHERE id=1",
                                     (auth.hash_password("changed-password"),)))

    def test_other_role(self):
        self.revoked(lambda: self.sql("UPDATE dashboard_users SET role='viewer' WHERE id=1"))

    def test_database_unreachable(self):
        self.revoked(lambda: self.path.rename(self.home / "offline"))

    def test_database_timeout(self):
        release = threading.Event()
        try:
            def stall():
                self.enterContext(patch.object(login_state, "check_parent",
                                               side_effect=lambda *args: release.wait(8)))

            self.revoked(stall)
        finally:
            release.set()
