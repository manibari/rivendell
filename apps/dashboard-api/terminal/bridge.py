"""One nonblocking pty per tmux client."""

import asyncio
import errno
import json
import os
import signal
import subprocess
import termios
from contextlib import suppress


async def ready(fd, writing=False):
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    add = loop.add_writer if writing else loop.add_reader
    remove = loop.remove_writer if writing else loop.remove_reader

    def wake():
        if not future.done():
            future.set_result(None)

    add(fd, wake)
    try:
        await future
    finally:
        remove(fd)


async def output(ws, fd):
    while True:
        await ready(fd)
        try:
            data = os.read(fd, 16384)
        except BlockingIOError:
            continue
        except OSError as exc:
            if exc.errno != errno.EIO:
                raise
            return 4410
        if not data:
            return 4410
        # Only one chunk in flight. Wait for transport flow control.
        await ws.send_bytes(data)


async def inputs(ws, fd, session, child=None):
    while session.alive():
        message = await ws.receive()
        if message["type"] == "websocket.disconnect":
            return None
        text = message.get("text")
        if not isinstance(text, str) or len(text.encode()) > 65536:
            return 4403
        try:
            frame = json.loads(text)
            kind = frame["t"]
            if not session.alive():
                return 4401
            if kind == "p" and len(frame) == 1:
                continue
            if kind == "s" and len(frame) == 3:
                cols, rows = frame["c"], frame["r"]
                if (type(cols) is int and type(rows) is int and
                        20 <= cols <= 400 and 5 <= rows <= 200):
                    termios.tcsetwinsize(fd, (rows, cols))
                    # The pty was opened before the child started its session.
                    if child is not None and child.poll() is None:
                        with suppress(ProcessLookupError):
                            os.kill(child.pid, signal.SIGWINCH)
                    continue
                return 4403
            if kind != "i" or len(frame) != 2 or not isinstance(frame["d"], str):
                return 4403
            data = memoryview(frame["d"].encode())
        except (ValueError, KeyError, TypeError, RecursionError):
            return 4403
        while data:
            if not session.alive():
                return 4401
            try:
                count = os.write(fd, data)
            except BlockingIOError:
                await ready(fd, True)
            else:
                data = data[count:]
    return 4401


def reap(child):
    try:
        child.wait(timeout=0.25)
    except subprocess.TimeoutExpired:
        try:
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(child.pid, signal.SIGKILL)
        finally:
            child.wait(timeout=2)


async def attach(ws, command, session):
    args, env = command
    master, slave = os.openpty()
    child = None
    tasks = []
    try:
        os.set_blocking(master, False)
        termios.tcsetwinsize(slave, (24, 80))
        child = subprocess.Popen(args, env=env, stdin=slave, stdout=slave, stderr=slave,
                                 start_new_session=True)
        os.close(slave)
        slave = None
        tasks = [asyncio.create_task(fn) for fn in
                 (output(ws, master), inputs(ws, master, session, child))]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        return next(iter(done)).result()
    finally:
        for task in tasks:
            task.cancel()
        try:
            await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            os.close(master)
            if slave is not None:
                os.close(slave)
            if child:
                await asyncio.shield(asyncio.to_thread(reap, child))
