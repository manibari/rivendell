import asyncio
import time
from contextlib import suppress

from fastapi import APIRouter, WebSocket

from . import bridge, links
from console import drafter, talks, trust

router = APIRouter()
REASONS = {4401: "登入已結束", 4403: "沒有權限", 4404: "找不到這個對話",
           4409: "需要核准", 4410: "Claude Code 已經停了",
           4429: "連線數已達上限", 4500: "啟動失敗"}


async def watch(session):
    deadline = time.monotonic()
    while session.alive():
        deadline += 2
        delay = min(deadline - time.monotonic(), session.expires - time.time())
        try:
            await asyncio.wait_for(session.ended.wait(), delay)
            break
        except TimeoutError:
            if not await session.valid():
                break
    return 4401


async def run(ws, session, talk):
    approved, _ = await asyncio.to_thread(trust.may_start, talk.project)
    if not approved:
        return 4409
    if not await session.valid():
        return 4401
    try:
        command = await asyncio.to_thread(drafter.start, talk)
    except trust.Refused:
        return 4409
    if not await session.valid():
        return 4401
    return await bridge.attach(ws, command, session)


async def serve(ws, talk_id, store):
    session = store.find(ws)
    if not session or not await session.valid():
        return 4401
    talk = session.grants.get(talk_id)
    if not talk:
        return 4403
    if await asyncio.to_thread(links.resolve, talk.project, talk.key) != talk:
        return 4404
    if not await session.valid():
        return 4401
    if len(store.viewers) >= 8 or store.viewers.count(talk_id) >= 4:
        return 4429
    store.viewers.append(talk_id)
    tasks = []
    try:
        await ws.accept()
        tasks = [asyncio.create_task(job) for job in (watch(session), run(ws, session, talk))]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        return next(task for task in tasks if task in done).result()
    finally:
        for task in tasks:
            task.cancel()
        try:
            await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            store.viewers.remove(talk_id)


@router.websocket("/talk/{talk_id}")
async def connect(ws: WebSocket, talk_id: str):
    try:
        code = await serve(ws, talk_id, ws.app.state.store)
    except talks.TalkNotFound:
        code = 4404
    except Exception:
        code = 4500
    if code:
        with suppress(Exception):
            await ws.close(code, REASONS[code])
