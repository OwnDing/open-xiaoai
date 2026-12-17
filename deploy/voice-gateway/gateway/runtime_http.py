"""Authenticated QQ adapter. Only an explicit unclaimed response permits fallback."""

import hmac
import os
import uuid

from aiohttp import web
from .runtime import Turn


def routes(app, runtime, token, chats, *, operators=()):
    if not token:
        return

    async def qq(request):
        if not hmac.compare_digest(
            request.headers.get("Authorization", "").encode(),
            ("Bearer " + token).encode(),
        ):
            raise web.HTTPUnauthorized()
        data = await request.json()
        chat = str(data.get("chat", ""))
        text = str(data.get("text", "")).strip()
        if not chat or chat not in chats or not text or len(text) > 4096:
            raise web.HTTPForbidden()
        if text.startswith(("申请操作 ", "确认操作 ")) and chat not in operators:
            raise web.HTTPForbidden()
        turn = Turn(
            "qq:" + chat,
            text,
            "qq",
            chat,
            str(data.get("id") or uuid.uuid4().hex),
            member=runtime.household.by_chat.get(chat, ""),
        )
        result = await runtime.dispatch(turn, expected=bool(data.get("active")))
        if result is None:
            return web.json_response(
                {"status": "unclaimed", "reply": None, "active": False}
            )
        if result.denied:
            raise web.HTTPForbidden()
        return web.json_response(
            {"status": "claimed", "reply": result.text, "active": result.active}
        )

    app.router.add_post("/runtime/qq", qq)
    app.router.add_post("/study/qq", qq)


def configure(app, runtime, service):
    chats = set(os.getenv("XIAOQI_QQ_CHATS", "").split(","))
    operators = chats.copy() if os.getenv("XIAOQI_TOKEN") else set()
    if service:
        chats.update(
            chat
            for person in service.profiles.values()
            for chat in person.get("qq", [])
        )
    routes(
        app,
        runtime,
        os.getenv("XIAOQI_TOKEN") or (service.token if service else ""),
        chats,
        operators=operators,
    )
