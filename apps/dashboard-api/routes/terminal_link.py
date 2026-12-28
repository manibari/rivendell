import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

import auth
import login_state
from routes.console import _require_owner
from terminal import links, settings

router = APIRouter(dependencies=[Depends(_require_owner)])


@router.post("/api/console/terminal/link")
async def terminal_link(request: Request):
    if request.headers.getlist("origin") != [settings.DASHBOARD]:
        raise HTTPException(403, auth.FORBIDDEN)
    if not settings.json_request(request.headers):
        raise HTTPException(415, "請使用 JSON")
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
    return JSONResponse({"link": value}, headers={"Cache-Control": "no-store"})
