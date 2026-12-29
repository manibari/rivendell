import asyncio
import secrets
import time
from dataclasses import dataclass, field

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

import auth
from . import links, settings
from console import drafter, trust

router = APIRouter()


@dataclass(repr=False)
class Session:
    parent: links.Parent
    expires: float
    grants: dict = field(default_factory=dict)
    ended: asyncio.Event = field(default_factory=asyncio.Event)

    def alive(self):
        return not self.ended.is_set() and self.expires > time.time()

    async def valid(self):
        if self.alive():
            try:
                if await asyncio.wait_for(asyncio.to_thread(self.parent.active), 2):
                    return self.alive()
            except Exception:
                pass
        self.ended.set()
        return False


class Store:
    def __init__(self):
        self.sessions = {}
        self.attempts = {}
        self.viewers = []
        self.dummy = auth.hash_password(secrets.token_urlsafe())

    def find(self, request):
        key = links.digest(request.cookies.get(settings.COOKIE, ""))
        return self.sessions.get(key)

    def remove(self, request):
        key = links.digest(request.cookies.get(settings.COOKIE, ""))
        old = self.sessions.pop(key, None)
        if old:
            old.ended.set()

    def reserve(self):
        now = time.monotonic()
        self.attempts = {k: v for k, v in self.attempts.items() if v > now}
        if len(self.attempts) >= 5:
            raise HTTPException(429, "嘗試次數過多，請稍後再試")
        attempt = object()
        self.attempts[attempt] = now + 300
        return attempt


def verify(data, dummy):
    email, password = data.get("email"), data.get("password")
    user = auth.get_user_by_email(email) if isinstance(email, str) else None
    ok = auth.verify_password(password if isinstance(password, str) else "",
                              user["password_hash"] if user else dummy)
    if user and ok and user["role"] == "owner":
        try:
            return True, links.redeem(data.get("link"), user=user)
        except links.WrongOwner:
            return False, None
    return False, None


async def body(request):
    try:
        data = await request.json()
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    raise HTTPException(400, "資料格式錯誤")


async def current(request):
    session = request.app.state.store.find(request)
    if session and await session.valid():
        return session
    raise HTTPException(401, auth.UNAUTHENTICATED)


@router.post("/login")
async def login(request: Request):
    store = request.app.state.store
    data = await body(request)
    attempt = store.reserve()
    verified, result = await asyncio.to_thread(verify, data, store.dummy)
    if not verified:
        store.attempts[attempt] = time.monotonic() + 300
        raise HTTPException(401, "登入失敗，請確認電子郵件和密碼")
    store.attempts.pop(attempt, None)
    if not result:
        raise HTTPException(409, "密碼正確，但這個連結過期了，請從儀表板重新開啟")
    parent, talk = result
    store.remove(request)
    store.sessions = {k: s for k, s in store.sessions.items() if s.alive()}
    session = Session(parent, min(parent.exp, time.time() + 43200))
    session.grants[talk.session_id] = talk
    value = secrets.token_urlsafe(32)
    store.sessions[links.digest(value)] = session
    response = JSONResponse({"id": talk.session_id})
    response.set_cookie(settings.COOKIE, value, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https", path="/")
    return response


@router.post("/logout")
async def logout(request: Request):
    await body(request)
    request.app.state.store.remove(request)
    response = JSONResponse({})
    response.delete_cookie(settings.COOKIE, path="/", httponly=True, samesite="strict",
                           secure=request.url.scheme == "https")
    return response


@router.post("/talk")
async def grant(request: Request):
    session = await current(request)
    data = await body(request)
    result = await asyncio.to_thread(links.redeem, data.get("link"), parent=session.parent)
    if not result or not session.alive():
        raise HTTPException(401, auth.UNAUTHENTICATED)
    talk = result[1]
    session.grants[talk.session_id] = talk
    return {"id": talk.session_id}


def review(talk, user_id, approve, fingerprint, reconnect):
    project = talk.project
    if links.resolve(project, talk.key) != talk:
        raise links.talks.TalkNotFound()
    if approve:
        try:
            trust.approve(project, fingerprint, user_id)
        except trust.Refused as error:
            reason = str(error)
        else:
            return {"ready": True}
    else:
        ok, reason = trust.may_start(project)
        if ok:
            if reconnect:
                status = drafter.status(talk)
                if status == "unknown":
                    raise HTTPException(503, "無法確認對話狀態")
                return {"ready": True, "running": status == "running"}
            return {"ready": True}
    try:
        details = trust.inspect(trust.start_folder(project))
    except trust.Refused as error:
        return {"reason": str(error)}
    return {"reason": reason, "project": project, "review": details}


@router.post("/review")
@router.post("/approve")
async def inspect_project(request: Request):
    session = await current(request)
    data = await body(request)
    approve = request.url.path == "/approve"
    if approve and (request.headers.getlist("sec-fetch-dest") != ["empty"] or
                    request.headers.getlist("sec-fetch-site") != ["same-origin"]):
        raise HTTPException(403, auth.FORBIDDEN)
    identifier = data.get("id")
    talk = session.grants.get(identifier) if isinstance(identifier, str) else None
    if not talk:
        raise HTTPException(403, auth.FORBIDDEN)
    return await asyncio.to_thread(review, talk, session.parent.user_id,
                                   approve, data.get("fingerprint"),
                                   data.get("reconnect") is True)
