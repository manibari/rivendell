import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

import auth
import login_state
from routes.console import _require_owner
from terminal import links, settings

from console import drafter, talks
from console.talk_store import database

router = APIRouter(dependencies=[Depends(_require_owner)])


def check_post(request):
    if request.headers.getlist("origin") != [settings.DASHBOARD]:
        return JSONResponse({"detail": auth.FORBIDDEN, "dashboard": settings.DASHBOARD}, 403)
    if not settings.json_request(request.headers):
        raise HTTPException(415, "請使用 JSON")


@router.post("/api/console/terminal/link")
async def terminal_link(request: Request):
    if refusal := check_post(request):
        return refusal
    state = await asyncio.to_thread(login_state.check, auth.request_token(request))
    if not state.user or state.user["role"] != "owner":
        raise HTTPException(403, auth.FORBIDDEN)
    try:
        data = await request.json()
        key, = [data[k] for k in ("issue", "need", "key") if k in data]
        if ("issue" in data and type(key) is not int) or (
                "need" in data and (not isinstance(key, str) or key.isdecimal())):
            raise ValueError
        talk = await asyncio.to_thread(links.resolve, data["project"], key)
        value = await asyncio.to_thread(links.create, state, talk)
    except (ValueError, TypeError, LookupError):
        raise HTTPException(404, "找不到這個對話") from None
    except Exception:
        raise HTTPException(503, auth.UNAVAILABLE) from None
    return JSONResponse({"link": value, "url": settings.ORIGIN}, headers={"Cache-Control": "no-store"})


def need_status(talk):
    try:
        return {"running": "執行中", "stopped": "已經停了"}[drafter.status(talk)]
    except Exception:
        return "不知道"


def ensure_times(db):
    db.execute("CREATE TABLE IF NOT EXISTS need_starts (id TEXT PRIMARY KEY, at TEXT NOT NULL)")


@router.get("/api/console/{project}/needs")
def list_needs(project: str, request: Request):
    if "origin" in request.headers and request.headers.getlist("origin") != [settings.DASHBOARD]:
        raise HTTPException(403, auth.FORBIDDEN)
    try:
        needs = talks.list_needs(project)
        with database() as db:
            ensure_times(db)
            times = dict(db.execute("SELECT id, at FROM need_starts"))
        return JSONResponse([{"id": talk.key, "started_at": times.get(talk.key),
                              "status": need_status(talk)} for talk in reversed(needs)],
                            headers={"Cache-Control": "no-store"})
    except talks.TalkNotFound:
        raise HTTPException(404, "找不到這個專案") from None


async def mutation(request, action, *args):
    if refusal := check_post(request):
        return refusal
    try:
        if await request.json() != {}:
            raise ValueError
    except ValueError:
        raise HTTPException(400, "請傳送空的 JSON 物件") from None
    try:
        return await asyncio.to_thread(action, *args)
    except talks.TalkNotFound:
        raise HTTPException(404, "找不到這個專案或需求") from None
    except Exception:
        raise HTTPException(503, auth.UNAVAILABLE) from None


def create(project):
    # Record the time in the same transaction as the insert, including concurrent requests.
    with database() as db:
        db.execute(talks._SCHEMA)
        ensure_times(db)
        db.execute("""CREATE TRIGGER IF NOT EXISTS record_need_start AFTER INSERT ON needs
                      BEGIN INSERT INTO need_starts VALUES (NEW.id, strftime('%Y-%m-%dT%H:%M:%fZ','now')); END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS forget_need_start AFTER UPDATE OF closed ON needs
                      WHEN NEW.closed IS NOT NULL BEGIN DELETE FROM need_starts WHERE id=NEW.id; END""")
    talk = talks.new_need(project)
    return {"id": talk.key}


def close(project, need):
    if need.isdecimal():
        raise talks.TalkNotFound()
    talk = talks.resolve(project, need)
    talks.close_need(project, need, "owner")
    try:
        stopped = drafter.stop(talk) or drafter.status(talk) == "stopped"
    except (drafter.DrafterError, OSError):
        stopped = False
    return {"stopped": stopped}


@router.post("/api/console/{project}/needs")
async def new_need(project: str, request: Request):
    return await mutation(request, create, project)


@router.post("/api/console/{project}/needs/{need}/close")
async def close_need(project: str, need: str, request: Request):
    return await mutation(request, close, project, need)
