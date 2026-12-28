import asyncio
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.datastructures import Headers, MutableHeaders
from starlette.staticfiles import StaticFiles

from . import sessions, settings, viewer
from console import drafter, talks

STATIC = Path(__file__).parent / "static"


async def cleanup():
    while True:
        await asyncio.sleep(60)
        with suppress(Exception):
            await asyncio.to_thread(drafter.end_idle, time.time())


@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(cleanup())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def headers():
    # xterm sets cell sizes and colors at runtime.
    policy = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
              f"connect-src {settings.ORIGIN} {settings.SOCKET}; "
              f"frame-ancestors {settings.DASHBOARD}; form-action 'self'; base-uri 'none'")
    return {"Content-Security-Policy": policy, "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store",
            "Cross-Origin-Resource-Policy": "same-origin"}


def reject(scope):
    incoming = Headers(scope=scope)
    if incoming.getlist("host") != [settings.HOST]:
        return 421
    if (not scope.get("client") or scope["client"][0] != "127.0.0.1"
            or any(k == "forwarded" or k.startswith("x-forwarded-") for k in incoming)
            or scope["scheme"].replace("ws", "http", 1) != settings.SCHEME):
        return 403
    if scope["type"] == "websocket" or scope["method"] not in ("GET", "HEAD"):
        if incoming.getlist("origin") != [settings.ORIGIN]:
            return 403
        if scope["type"] == "http" and not settings.json_request(incoming):
            return 415


class Boundary:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        started = False

        async def secure(message):
            nonlocal started
            if message["type"].endswith("response.start"):
                MutableHeaders(scope=message).update(headers())
                started = True
            await send(message)

        status = reject(scope)
        if scope["type"] == "websocket":
            if status:
                await receive()
                await send({"type": "websocket.http.response.start", "status": status,
                            "headers": MutableHeaders(headers=headers()).raw})
                return await send({"type": "websocket.http.response.body", "body": b""})
            return await self.app(scope, receive, secure)
        if status:
            return await Response(status_code=status)(scope, receive, secure)
        try:
            await self.app(scope, receive, secure)
        except Exception:
            if not started:
                await Response(status_code=503)(scope, receive, secure)


def create_app():
    api = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
                  redirect_slashes=False)
    api.state.store = sessions.Store()
    api.add_middleware(Boundary)
    api.include_router(sessions.router)
    api.include_router(viewer.router)

    @api.exception_handler(talks.TalkNotFound)
    async def missing(request: Request, error):
        return JSONResponse({"detail": "找不到這個對話"}, 404)

    @api.exception_handler(405)
    async def unsupported(request: Request, error):
        return Response(status_code=405)

    @api.exception_handler(404)
    async def unknown(request: Request, error):
        return Response(status_code=404)

    @api.get("/open")
    def page():
        return FileResponse(STATIC / "index.html")

    @api.get("/settings")
    def config():
        return {"dashboard": settings.DASHBOARD}

    api.mount("/static", StaticFiles(directory=STATIC))
    return api


app = create_app()
