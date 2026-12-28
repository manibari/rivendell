"""FastAPI backend — thin wrapper around existing dashboard/lib/ modules."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

# Add dashboard lib to path
LIB_DIR = Path(os.environ.get(
    "RIVENDELL_LIB_DIR",
    str(Path(__file__).resolve().parent.parent.parent / "apps" / "dashboard-legacy"),
))
sys.path.insert(0, str(LIB_DIR))

from auth import FORBIDDEN, get_current_user  # noqa: E402
from lib.db import init_db  # noqa: E402
from lib.tokens_accounts import start_observer as start_account_observer  # noqa: E402
from lib.tokens_quota import start_refresher as start_quota_refresher  # noqa: E402

app = FastAPI(
    title="rivendell API",
    openapi_tags=[
        {"name": "Overview", "description": "Dashboard overview metrics"},
        {"name": "Agents", "description": "Agent lifecycle & scheduling"},
        {"name": "Projects", "description": "Project CRUD & detail"},
        {"name": "Tokens", "description": "Token usage & cost analytics"},
        {"name": "Skills", "description": "Skills catalog"},
        {"name": "Collaboration", "description": "Learnings & error tracking"},
    ],
)

app.state.allowed_origins = ["http://localhost:3000", "http://127.0.0.1:3000"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=app.state.allowed_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def guard_api(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") and path not in ("/api/auth/login", "/api/auth/logout", "/api/ping"):
        try:
            user = await asyncio.to_thread(get_current_user, request)
        except HTTPException as exc:
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code,
                                headers=exc.headers)
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and not path.startswith("/api/auth/"):
            if user["role"] != "owner":
                return JSONResponse({"detail": FORBIDDEN}, status_code=403)
    return await call_next(request)


@app.get("/api/ping")
def ping() -> dict:
    return {"ok": True}


@app.on_event("startup")
def startup() -> None:
    init_db()
    start_account_observer()
    start_quota_refresher()
    from monitoring.usage.usage_ingest import start_ingest_loop
    start_ingest_loop()


from routes.deployment import (  # noqa: E402, F401
    router as deployment_router,
    api_ports,
    _parse_compose_host_port,
    _listening_tcp_ports,
)
from routes.auth import router as auth_router  # noqa: E402
app.include_router(auth_router)
app.include_router(deployment_router)


from routes.workflows import router as workflow_router  # noqa: E402
from routes.skills import router as skills_router  # noqa: E402
from routes.projects import router as projects_router  # noqa: E402
from routes.agents.api import router as agents_router  # noqa: E402
from routes.overview import router as overview_router  # noqa: E402
from routes.collaboration import router as collaboration_router  # noqa: E402
from routes.harvest import router as harvest_router  # noqa: E402
from routes.monitoring.issues import router as issues_router  # noqa: E402
from routes.console_usage import router as console_usage_router  # noqa: E402
from routes.console_health import router as console_health_router  # noqa: E402
from routes.console import router as console_router  # noqa: E402
app.include_router(workflow_router)
app.include_router(skills_router)
app.include_router(projects_router)
app.include_router(agents_router)
app.include_router(overview_router)
app.include_router(collaboration_router)
app.include_router(harvest_router)
app.include_router(console_usage_router)
app.include_router(console_health_router)
app.include_router(console_router)
from routes.terminal_link import router as terminal_link_router  # noqa: E402
app.include_router(terminal_link_router)


from routes.monitoring.overview import router as health_router  # noqa: E402
from routes.monitoring.usage import router as usage_router  # noqa: E402
from routes.monitoring.usage_timeline import router as usage_timeline_router  # noqa: E402
from routes.monitoring.usage_quota import router as usage_quota_router  # noqa: E402
from routes.monitoring.token_watch import router as token_watch_router  # noqa: E402
from routes.monitoring.disk import router as disk_router  # noqa: E402
from routes.monitoring.errors import router as errors_router  # noqa: E402
from routes.monitoring.git import router as git_router  # noqa: E402
from routes.monitoring.sensors import router as sensors_router  # noqa: E402
from routes.monitoring.live import router as live_router  # noqa: E402

for monitoring_router in (health_router, disk_router, errors_router, git_router, usage_router,
                          usage_timeline_router, usage_quota_router, token_watch_router, issues_router,
                          sensors_router, live_router):
    app.include_router(monitoring_router)
