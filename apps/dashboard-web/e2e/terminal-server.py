"""Private API and terminal for terminal-page.spec.ts only."""
import asyncio
import errno
import json
import os
from pathlib import Path
import shlex
import shutil
import socket
import subprocess
import sys
from contextlib import closing

import uvicorn

sys.path.insert(0, str(Path.cwd()))
home = Path.home().resolve()
if home != Path(sys.argv[1]).resolve() or not home.name.startswith("rv-term-"):
    raise RuntimeError("測試必須使用暫存目錄")
tools = home / ".local/bin"
tools.mkdir(parents=True)
tmux = shutil.which("tmux")
if not tmux:
    raise RuntimeError("找不到 tmux")


def install(name, script):
    path = tools / name
    path.write_text("#!/bin/sh\nset -eu\n" + script)
    path.chmod(0o700)


# Driver clears the environment before invoking tmux. Keep the socket private
# even for attach, status, idle cleanup and stop.
install("tmux", f'export TMUX_TMPDIR={shlex.quote(str(home))}\nexec {shlex.quote(tmux)} "$@"\n')
install("claude", r'''
printf 'fixture-ready %s\n' "$$"
while IFS= read -r line; do
    if [ "$line" = finish ]; then exit 0; fi
    printf 'echo-%s\n' "$line"
done
''')
install("gh", """
[ "$*" = "api repos/example/demo/issues/7" ] || exit 1
echo '{"number":7,"state":"open","url":"https://api.github.com/repos/example/demo/issues/7","repository_url":"https://api.github.com/repos/example/demo"}'
""")
os.environ["PATH"] = str(tools) + os.pathsep + os.environ["PATH"]

import auth  # noqa: E402
import server  # noqa: E402
from lib import db  # noqa: E402
from console import drafter, trust  # noqa: E402
from terminal import settings  # noqa: E402
from terminal.app import app  # noqa: E402

# Never fall back to an installed Claude executable.
drafter.BIN_DIRS = (str(tools),)
db.init_db()
with closing(db.get_conn()) as conn, conn:
    conn.execute("INSERT INTO dashboard_users(email,password_hash,role) VALUES(?,?,?)",
                 ("owner@example.test", auth.hash_password(os.environ.pop("TEST_PASSWORD")), "owner"))

folder = home / "demo"
agent = folder / ".claude/agents/drafter.md"
agent.parent.mkdir(parents=True)
agent.write_text("Fixture")
for args in (["init", "-q", "-b", "main"],
             ["remote", "add", "origin", "https://github.com/example/demo"]):
    subprocess.run(["git", *args], cwd=folder, check=True)
registry = home / ".claude/projects.json"
registry.parent.mkdir(exist_ok=True)
registry.write_text(json.dumps({"demo": dict(repo=str(folder), github_repo="example/demo",
                                             default_branch="main")}))
trust.approve("demo", trust.fingerprint(folder), 1)


class TestServer(uvicorn.Server):
    async def startup(self, sockets=None):
        await super().startup(sockets)
        self.ready.set()


async def bind_local(sock, port):
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    loop = asyncio.get_running_loop()
    bound = loop.create_future()
    deadline = loop.time() + 10

    def attempt():
        if bound.done():
            return
        try:
            sock.bind(("127.0.0.1", port))
        except OSError as error:
            remaining = deadline - loop.time()
            if error.errno == errno.EADDRINUSE and remaining > 0:
                loop.call_later(min(0.1, remaining), attempt)
            else:
                bound.set_exception(error)
        else:
            bound.set_result(None)

    attempt()
    await bound


async def serve():
    servers = []
    sockets = []
    for application, port in [(server.app, 0), (app, settings.PORT)]:
        sock = socket.socket()
        await bind_local(sock, port)
        sockets.append(sock)
        config = uvicorn.Config(application, access_log=False, proxy_headers=False,
                                lifespan="on" if port else "off", log_level="error",
                                ws_max_size=65536, ws_max_queue=4, ws_per_message_deflate=False)
        instance = TestServer(config)
        instance.ready = asyncio.Event()
        servers.append(instance)
    tasks = [asyncio.create_task(instance.serve(sockets=[sock]))
             for instance, sock in zip(servers, sockets)]
    try:
        await asyncio.wait_for(asyncio.gather(*(s.ready.wait() for s in servers)), 10)
        print("ready", sockets[0].getsockname()[1], flush=True)
        await asyncio.to_thread(sys.stdin.readline)
    finally:
        for instance in servers:
            instance.should_exit = True
        await asyncio.gather(*tasks)


if __name__ == "__main__":
    try:
        asyncio.run(serve())
    finally:
        subprocess.run([str(tools / "tmux"), "-L", "sk-drafter", "kill-server"],
                       stderr=subprocess.DEVNULL)
