import asyncio
import time
import unittest
from contextlib import closing
from dataclasses import replace
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse

if __package__:
    from .terminal_case import EMAIL, TerminalCase
else:
    from terminal_case import EMAIL, TerminalCase

from console import drafter, talks
from lib import db
from terminal import links, sessions, settings, viewer


class BoundaryTests(TerminalCase):
    def setUp(self):
        super().setUp()
        start = self.enterContext(patch.object(drafter, "start"))
        self.addCleanup(start.assert_not_called)

    def check_denied(self, address):
        async def app(scope, receive, send):
            if address is None:
                scope.pop("client", None)
            await self.app(scope, receive, send)

        client = TestClient(app, base_url="http://" + settings.HOST,
                            client=(address or "127.0.0.1", 1))
        self.addCleanup(client.close)
        client.cookies.update(self.client.cookies)
        headers = {"origin": settings.ORIGIN}
        with self.subTest(route="/open"):
            self.assertEqual(client.get("/open").status_code, 403)
        with self.subTest(route="/login"):
            result = client.post("/login", headers=headers, json={
                "email": EMAIL, "password": self.password, "link": self.value})
            self.assertEqual(result.status_code, 403)
        with self.subTest(route="websocket"):
            with self.assertRaises(WebSocketDenialResponse) as error:
                with client.websocket_connect("ws://" + settings.HOST + self.url, headers=headers):
                    self.fail()
            self.assertEqual(error.exception.status_code, 403)

    def test_client(self):
        self.approve()
        self.login()
        self.value = self.link()
        for address in ("192.168.1.2", "::1", None):
            with self.subTest(address=address):
                self.check_denied(address)

    def test_scheme(self):
        self.approve()
        self.value = self.link()
        with patch.multiple(settings, SCHEME="http", ORIGIN="http://" + settings.HOST,
                            SOCKET="ws://" + settings.HOST):
            self.assertEqual(self.client.get(settings.ORIGIN + "/open").status_code, 200)
            self.login(self.value)
        self.value = self.link()
        with patch.multiple(settings, SCHEME="https", ORIGIN="https://" + settings.HOST,
                            SOCKET="wss://" + settings.HOST):
            self.check_denied("127.0.0.1")
            self.assertEqual(self.client.get(settings.ORIGIN + "/open").status_code, 200)

    def test_secure_cookie(self):
        value = self.link()
        with patch.multiple(settings, SCHEME="https", ORIGIN="https://" + settings.HOST,
                            SOCKET="wss://" + settings.HOST):
            headers = {"origin": settings.ORIGIN}
            login = self.client.post(settings.ORIGIN + "/login", headers=headers, json={
                "email": EMAIL, "password": self.password, "link": value})
            logout = self.client.post(settings.ORIGIN + "/logout", headers=headers, json={})
            for response in (login, logout):
                self.assertEqual(response.status_code, 200)
                self.assertIn("secure", response.headers["set-cookie"].partition(";")[2].lower())

    def test_methods(self):
        # Compare on the same connection to detect commits by the app.
        with closing(db.get_conn()) as conn:
            before = conn.execute("PRAGMA data_version").fetchone()[0]
            response = self.client.head("/open")
            self.assertNotEqual(response.status_code, 403)
            self.assertEqual(response.content, b"")
            self.assertEqual(conn.execute("PRAGMA data_version").fetchone()[0], before)

        for method in ("POST", "PUT", "PATCH", "DELETE"):
            with self.subTest(method=method):
                response = self.client.request(method, "/login", json={})
                self.assertEqual(response.status_code, 403)


class SettingsTests(unittest.TestCase):
    def test_origin(self):
        remote = "terminal.example.test:8007"
        with self.assertRaises(ValueError):
            settings.terminal_origin("http", remote)
        with self.assertRaises(ValueError):
            settings.terminal_origin("ftp", settings.HOST)
        self.assertEqual(settings.terminal_origin("https", remote), "https://" + remote)
        self.assertEqual(settings.terminal_origin("http", settings.HOST), "http://" + settings.HOST)


class LoginTests(TerminalCase):
    def test_owner(self):
        result = self.post("/login", email="viewer@example.test", password=self.password)
        self.assertEqual(result.status_code, 401)
        self.assertFalse(self.app.state.store.sessions)

    def test_credentials(self):
        for data in (dict(email=[], password=self.password), dict(email=EMAIL, password=[])):
            with self.subTest(field=next(k for k, v in data.items() if isinstance(v, list))):
                self.assertEqual(self.post("/login", **data).status_code, 401)
        dummy = sessions.auth.hash_password(self.password)
        self.assertEqual(sessions.verify(dict(password=self.password), dummy), (False, None))

    def test_payload(self):
        response = self.client.post("/login", json=[], headers={"origin": settings.ORIGIN})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(self.app.state.store.attempts)

    def test_retry(self):
        store = self.app.state.store
        store.attempts = {object(): time.monotonic() - 1 for _ in range(5)}
        self.login()
        self.assertFalse(store.attempts)

    def test_rotation(self):
        store = self.app.state.store
        self.login()
        old = next(iter(store.sessions.values()))
        stale = sessions.Session(old.parent, 0)
        store.sessions["expired"] = stale
        self.login()
        self.assertTrue(old.ended.is_set())
        self.assertEqual(len(store.sessions), 1)

    def test_invalid_session(self):
        self.login()
        session = next(iter(self.app.state.store.sessions.values()))
        session.expires = 0
        self.assertEqual(self.post("/review", id=self.talk.session_id).status_code, 401)

    def test_end_during_grant(self):
        self.login()
        session = next(iter(self.app.state.store.sessions.values()))
        other = talks.new_need("app")
        value = self.link(need=other.key)
        redeem = links.redeem

        def finish(*args, **kwargs):
            result = redeem(*args, **kwargs)
            session.ended.set()
            return result

        with patch.object(links, "redeem", finish):
            self.assertEqual(self.post("/talk", link=value).status_code, 401)
        self.assertNotIn(other.session_id, session.grants)

    def test_review(self):
        identifier = self.login()
        self.assertEqual(self.post("/review", id=[]).status_code, 403)
        session = next(iter(self.app.state.store.sessions.values()))
        session.grants[identifier] = replace(self.talk, session_id="changed")
        self.assertEqual(self.post("/review", id=identifier).status_code, 404)
        session.grants[identifier] = self.talk
        self.approve()
        with patch.object(drafter, "status", return_value="unknown") as status:
            self.assertEqual(self.post("/review", id=identifier).json(), {"ready": True})
            status.assert_not_called()
            self.assertEqual(self.post("/review", id=identifier, reconnect=True).status_code, 503)
            for state in ("running", "stopped"):
                status.return_value = state
                response = self.post("/review", id=identifier, reconnect=True)
                self.assertEqual(response.json()["running"], state == "running")


class SessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.parent = Mock()
        self.session = sessions.Session(self.parent, time.time() + 60)
        self.talk = talks.Talk("app", "issue", 1, "one", "terminal")
        self.session.grants["one"] = self.talk

    async def test_alive(self):
        self.session.ended.set()
        self.assertFalse(await self.session.valid())
        self.parent.active.assert_not_called()
        self.session.ended.clear()
        self.session.expires = 0
        self.assertFalse(await self.session.valid())
        self.parent.active.assert_not_called()

    async def test_expiry_during_check(self):
        def expire():
            self.session.expires = 0
            return True

        self.parent.active.side_effect = expire
        self.assertFalse(await self.session.valid())

    async def test_watch_expired(self):
        self.session.expires = 0
        with patch.object(self.session.ended, "wait", new_callable=AsyncMock) as wait:
            self.assertEqual(await viewer.watch(self.session), 4401)
            wait.assert_not_called()

    async def test_watch_revoked(self):
        self.parent.active.return_value = False
        with patch.object(self.session.ended, "wait", side_effect=[TimeoutError, True]), \
                patch.object(self.session, "alive", wraps=self.session.alive) as alive:
            self.assertEqual(await asyncio.wait_for(viewer.watch(self.session), 1), 4401)
            self.assertEqual(alive.call_count, 2)
        self.assertTrue(self.session.ended.is_set())

    async def test_close(self):
        ws = Mock(cookies={}, close=AsyncMock())
        ws.app.state.store = sessions.Store()
        await viewer.connect(ws, "one")
        ws.close.assert_awaited_once_with(4401, viewer.REASONS[4401])

    async def test_serve(self):
        store = Mock(viewers=[])
        store.find.return_value = self.session
        ws = AsyncMock()
        with patch.object(links, "resolve", return_value=self.talk) as resolve:
            self.parent.active.return_value = False
            self.assertEqual(await viewer.serve(ws, "one", store), 4401)
            resolve.assert_not_called()
            self.session.ended.clear()
            self.parent.active.side_effect = [True, False]
            self.assertEqual(await viewer.serve(ws, "one", store), 4401)
            ws.accept.assert_not_called()
            self.session.ended.clear()
            self.parent.active.side_effect = [True, False]
            resolve.return_value = replace(self.talk, session_id="changed")
            self.assertEqual(await viewer.serve(ws, "one", store), 4404)

    async def test_start(self):
        with patch.object(viewer.trust, "may_start", return_value=(True, "")), \
                patch.object(drafter, "start") as start, \
                patch.object(viewer.bridge, "attach") as attach:
            self.parent.active.return_value = False
            self.assertEqual(await viewer.run(None, self.session, self.talk), 4401)
            start.assert_not_called()
            self.session.ended.clear()
            self.parent.active.side_effect = [True, False]
            self.assertEqual(await viewer.run(None, self.session, self.talk), 4401)
            start.assert_called_once_with(self.talk)
            attach.assert_not_called()
