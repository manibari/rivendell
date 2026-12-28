"""Real HTTP and WebSocket transport, with isolated tmux and a fake program."""

import json
import os
import shutil
import socket
from http.client import HTTPConnection
from http.cookies import SimpleCookie
import sys
import threading
import time
from unittest.mock import patch

import uvicorn
from websockets.sync.client import connect

from safety.terminal_case import TerminalCase, EMAIL
from terminal import settings, bridge
from console import drafter

HOST = "term.sk.localhost:8008"
ORIGIN = "http://" + HOST
FAKE = r"""
import os, signal, tty
tty.setraw(0)
def size(*args):
    cols, rows = os.get_terminal_size()
    print(f"SIZE{cols}x{rows}", flush=True)
signal.signal(signal.SIGWINCH, size)
print("READY", flush=True)
while True:
    line = sys.stdin.buffer.readline()
    if not line:
        break
    if line == b"flood\n":
        for _ in range(1024):
            os.write(1, b"z" * 4096)
        print("DONE", flush=True)
    elif len(line) > 1024:
        print("PASTE", len(line), line.count(b"a"), flush=True)
    else:
        print("ECHO", line.decode().strip(), flush=True)
"""


class Live(TerminalCase):
    def setUp(self):
        super().setUp()
        self.approve()
        binary = self.home / "bin"
        binary.mkdir()
        fake = binary / "claude"
        fake.write_text(f"#!{sys.executable}\nimport sys\n" + FAKE)
        fake.chmod(0o700)
        tmux = shutil.which("tmux")
        self.assertIsNotNone(tmux, "找不到 tmux")
        self.command = [tmux, "-S", str(self.home / "private.sock"),
                        "-f", str(drafter.HERE / "tmux.conf")]
        self.enterContext(patch.object(drafter, "tmux", lambda *args: self.command + list(args)))
        self.enterContext(patch.object(drafter, "BIN_DIRS", (str(binary),)))
        self.assertEqual(drafter.executable("claude"), str(fake))
        self.addCleanup(drafter._driver.run, "kill-server")
        self.enterContext(patch.multiple(settings, HOST=HOST, ORIGIN=ORIGIN,
                                         SOCKET="ws://" + HOST, PORT=8008))
        self.children = []
        self.reaped = threading.Event()
        reap = bridge.reap

        def record(child):
            reap(child)
            self.children.append(child)
            self.reaped.set()

        self.enterContext(patch.object(bridge, "reap", record))
        listener = self.enterContext(socket.socket())
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 8008))
        ready = threading.Event()

        class Server(uvicorn.Server):
            async def startup(inner, sockets=None):
                await super().startup(sockets)
                ready.set()

        self.server = Server(uvicorn.Config(self.app, host="127.0.0.1", port=8008,
                                            access_log=False, proxy_headers=False,
                                            log_config=None, ws_max_size=65536))
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets":[listener]},
                                       daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        self.assertTrue(ready.wait(5))
        conn = HTTPConnection("127.0.0.1", 8008, timeout=5)
        try:
            payload = dict(email=EMAIL, password=self.password, link=self.link())
            conn.request("POST", "/login", json.dumps(payload), headers={
                "Host": HOST, "Origin": ORIGIN, "Content-Type": "application/json"})
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            cookies = SimpleCookie(response.getheader("Set-Cookie"))
            self.cookie = settings.COOKIE + "=" + cookies[settings.COOKIE].value
        finally:
            conn.close()

    def stop(self):
        self.server.should_exit = True
        self.thread.join(8)
        self.assertFalse(self.thread.is_alive())

    def viewer(self):
        sock = socket.create_connection(("127.0.0.1", 8008))
        return connect("ws://" + HOST + self.url, sock=sock, origin=ORIGIN, proxy=None,
                       additional_headers={"Cookie": self.cookie}, max_queue=1, close_timeout=1)

    def expect(self, ws, needle):
        data = b""
        end = time.monotonic() + 12
        while needle.encode() not in data:
            payload = ws.recv(timeout=max(0, end - time.monotonic()))
            self.assertIsInstance(payload, bytes)
            data = data[-256:] + payload

    def send(self, ws, text):
        for index in range(0, len(text), 16000):
            ws.send(json.dumps(dict(t="i", d=text[index:index+16000])))

    def test_pty(self):
        with self.viewer() as first:
            self.expect(first, "READY")
            first.send(json.dumps(dict(t="s", c=93, r=29)))
            self.expect(first, "SIZE93x29")
            self.send(first, "中文\n")
            self.expect(first, "ECHO 中文")
            self.send(first, "a" * 204800 + "\n")
            self.expect(first, "PASTE 204801 204800")
            with self.viewer() as second:
                self.expect(second, "PASTE")
                self.send(second, "shared\n")
                self.expect(first, "ECHO shared")
                self.send(first, "flood\n")
                self.expect(first, "DONE")
                self.send(first, "alive\n")
                self.expect(first, "ECHO alive")
            self.assertEqual(drafter.status(self.talk), "running")
            self.stop()
        self.assertEqual(drafter.status(self.talk), "running")
        self.assertEqual(len(self.children), 2)

    def test_disconnects(self):
        with self.viewer() as ws:
            self.expect(ws, "READY")
        self.assertTrue(self.reaped.wait(3))
        original = len(os.listdir("/dev/fd"))
        for index in range(20):
            self.reaped.clear()
            with self.viewer() as ws:
                self.expect(ws, "READY")
                if index % 2:
                    ws.socket.shutdown(socket.SHUT_RDWR)
            self.assertTrue(self.reaped.wait(3))
        self.assertLessEqual(len(os.listdir("/dev/fd")), original)
        self.stop()
        self.assertEqual(len(self.children), 21)
        for child in self.children:
            self.assertIsNotNone(child.returncode)
            with self.assertRaises(ChildProcessError):
                os.waitpid(child.pid, os.WNOHANG)
        self.assertLessEqual(len(os.listdir("/dev/fd")), original)
        self.assertEqual(drafter.status(self.talk), "running")
