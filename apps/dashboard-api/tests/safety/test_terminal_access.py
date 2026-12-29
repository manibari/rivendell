import signal
import subprocess
from unittest.mock import Mock, patch

from starlette.websockets import WebSocketDisconnect

if __package__:
    from .terminal_case import EMAIL, TerminalCase
else:
    from terminal_case import EMAIL, TerminalCase

from console import drafter, talks
from terminal import bridge, settings


class TerminalAccess(TerminalCase):
    def test_frame_retry_and_reload(self):
        identifier = self.login()
        path = "/open?talk=" + identifier
        page = self.client.get(path)
        self.assertIn('target="_blank" rel="noopener"', page.text)
        self.assertIn("在新視窗查看並同意", page.text)
        self.assertIn('id="approve" hidden', page.text)
        review = self.post("/review", id=identifier).json()["review"]
        data = dict(id=identifier, fingerprint=review["fingerprint"])
        for dest, site in [(None, None), ("iframe", "same-origin"), ("empty", "same-site"),
                           ("empty", None), (None, "same-origin")]:
            headers = {"origin": settings.ORIGIN}
            if dest:
                headers["Sec-Fetch-Dest"] = dest
            if site:
                headers["Sec-Fetch-Site"] = site
            result = self.client.post("/approve", headers=headers, json=data)
            self.assertEqual(result.status_code, 403)
        self.assertIn("review", self.post("/review", id=identifier).json())
        self.assertTrue(self.post("/approve", **data).json()["ready"])
        self.assertTrue(self.post("/review", id=identifier).json()["ready"])
        self.assertEqual(self.client.get(path).status_code, 200)
        self.assertTrue(self.post("/review", id=identifier).json()["ready"])
        other = talks.new_need("app").session_id
        self.client.get("/open?talk=" + other)
        for endpoint in ("/review", "/approve"):
            self.assertEqual(self.post(endpoint, id=other).status_code, 403)
        self.post("/logout")
        self.assertEqual(self.post("/review", id=identifier).status_code, 401)

    def test_expired_and_used_link(self):
        used = self.link()
        self.login(used)
        expired = self.link()
        self.sql("UPDATE terminal_links SET expires=0")
        for value in (expired, used):
            result = self.post("/login", email=EMAIL, password=self.password, link=value)
            self.assertEqual(result.status_code, 409)
            self.assertNotIn("set-cookie", result.headers)
            self.assertEqual(result.json()["detail"], "密碼正確，但這個連結過期了，請從儀表板重新開啟")
            self.assertFalse(self.app.state.store.attempts)
        result = self.post("/login", email=EMAIL, password="wrong", link=expired)
        self.assertEqual(result.status_code, 401)
        self.assertNotIn("set-cookie", result.headers)
        self.assertNotIn("連結", result.text)
        self.assertEqual(len(self.app.state.store.attempts), 1)

    def test_reap_waits_after_group_error(self):
        child = Mock(pid=123)
        child.wait.side_effect = [subprocess.TimeoutExpired("tmux", 0.25), 0]
        with patch.object(bridge.os, "killpg", side_effect=PermissionError) as kill:
            bridge.reap(child)
        kill.assert_called_once_with(child.pid, signal.SIGKILL)
        self.assertEqual(child.wait.call_count, 2)

    def test_cleanup_errors_release_viewers(self):
        self.enterContext(self.client)
        self.approve()
        self.login()
        store = self.app.state.store
        reap = bridge.reap

        def failed_cleanup(child):
            reap(child)
            self.assertIsNotNone(child.returncode)
            raise PermissionError()

        def connection(code):
            with self.client.websocket_connect(settings.SOCKET + self.url,
                                               headers={"origin": settings.ORIGIN}) as ws:
                ws.send_text('{"t":"p"}')
                ws.send_text('{"t":"invalid"}')
                with self.assertRaises(WebSocketDisconnect) as closed:
                    ws.receive_bytes()
                self.assertEqual(closed.exception.code, code)
            self.assertEqual(len(store.viewers), 0)

        with patch.object(drafter, "start", return_value=(["/bin/cat", "-u"], {})):
            with patch.object(bridge, "reap", side_effect=failed_cleanup) as cleanup:
                for _ in range(20):
                    connection(4500)
                self.assertEqual(cleanup.call_count, 20)
            connection(4403)
