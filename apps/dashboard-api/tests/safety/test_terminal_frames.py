import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, Mock, patch

from terminal import bridge


class Frames(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_frames(self):
        for frame in (None, "{", "null", "[]", '{"t":"bad"}', '{"t":"i","d":false}',
                      '{"t":"s","c":20,"r":201}', '{"t":"s","c":401,"r":20}',
                      '{"t":"s","c":19,"r":5}', '{"t":"s","c":20,"r":4}',
                      json.dumps({"t":"i", "d":"a"*65536})):
            ws = AsyncMock()
            ws.receive.return_value = {"type":"websocket.receive", "text":frame}
            self.assertEqual(await bridge.inputs(ws, -1, Mock()), 4403)

    async def test_backpressure(self):
        read, write = os.pipe()
        self.addCleanup(os.close, read)
        self.addCleanup(os.close, write)
        os.write(write, b"x")
        blocked = asyncio.Event()
        sent = asyncio.Event()

        async def send(payload):
            sent.set()
            await blocked.wait()

        ws = Mock(send_bytes=send)
        task = asyncio.create_task(bridge.output(ws, read))
        try:
            await asyncio.wait_for(sent.wait(), 1)
            os.write(write, b"y")
            await asyncio.sleep(0)
            os.set_blocking(read, False)
            self.assertEqual(os.read(read, 1), b"y")
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_partial_write_and_logout(self):
        ws = AsyncMock()
        ws.receive.return_value = {"type":"websocket.receive", "text":'{"t":"i","d":"中文"}'}
        session = Mock()
        session.alive.side_effect = [True, True, True, True, True, False]
        with patch.object(bridge, "ready", AsyncMock()), patch.object(
                bridge.os, "write", side_effect=[2, BlockingIOError(), 1]) as write:
            self.assertEqual(await bridge.inputs(ws, -1, session), 4401)
        self.assertEqual([bytes(c.args[1]) for c in write.call_args_list],
                         ["中文".encode(), "中文".encode()[2:], "中文".encode()[2:]])

    async def test_resize_signals_only_live_child(self):
        ws = AsyncMock()
        ws.receive.side_effect = [
            {"type": "websocket.receive", "text": json.dumps({"t": "s", "c": c, "r": 24})}
            for c in (80, 90, 100)
        ] + [{"type": "websocket.disconnect"}]
        child = Mock(pid=123)
        child.poll.side_effect = [None, None, 0]
        with patch.object(bridge.termios, "tcsetwinsize") as resize, patch.object(
                bridge.os, "kill", side_effect=[None, ProcessLookupError()]) as notify:
            self.assertIsNone(await bridge.inputs(ws, -1, Mock(), child))
        self.assertEqual([c.args for c in resize.call_args_list],
                         [(-1, (24, width)) for width in (80, 90, 100)])
        self.assertEqual([c.args for c in notify.call_args_list],
                         [(child.pid, bridge.signal.SIGWINCH)] * 2)
