"""Authenticated QQ adapter. Only an explicit unclaimed response permits fallback."""

import hmac
import os
import uuid

from aiohttp import web
from .runtime import Turn


def routes(app, runtime, token, chats, *, operators=(), study_token="", study_chats=()):
    if not token and not study_token:
        return

    async def qq(request):
        auth = request.headers.get("Authorization", "").encode()

        def accepts(secret):
            return secret and hmac.compare_digest(auth, ("Bearer " + secret).encode())

        # During migration the legacy token is scoped to its original application.
        modern = (
            request.path == "/runtime/qq" and token != study_token and accepts(token)
        )
        legacy = accepts(study_token)
        if not modern and not legacy:
            raise web.HTTPUnauthorized()
        data = await request.json()
        if not isinstance(data, dict) or not isinstance(data.get("text"), str):
            raise web.HTTPBadRequest()
        chat = str(data.get("chat", ""))
        text = data["text"].strip()
        if not chat or not text or len(text) > 4096:
            raise web.HTTPForbidden()
        modern = modern and chat in chats
        if not modern and not (legacy and chat in study_chats):
            raise web.HTTPForbidden()
        mid = data.get("id")
        if text.startswith(("申请操作 ", "确认操作 ")) and (
            not modern or chat not in operators or not mid
        ):
            raise web.HTTPForbidden()
        turn = Turn(
            "qq:" + chat,
            text,
            "qq",
            chat,
            str(mid if mid is not None else uuid.uuid4().hex),
            member=runtime.household.by_chat.get(chat, "") if modern else "",
        )
        result = await runtime.dispatch(
            turn, expected=bool(data.get("active")), only=None if modern else "english"
        )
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
    chats = {
        v.strip() for v in os.getenv("XIAOQI_QQ_CHATS", "").split(",") if v.strip()
    }
    study_chats = {
        chat
        for person in (service.profiles.values() if service else ())
        for chat in person.get("qq", [])
    }
    routes(
        app,
        runtime,
        os.getenv("XIAOQI_TOKEN", ""),
        chats,
        operators=chats,
        study_token=service.token if service else "",
        study_chats=study_chats,
    )
