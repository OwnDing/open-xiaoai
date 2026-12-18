"""Bindings come from deployment config, never from an LLM or a chat message."""

import asyncio
import hmac
import json
import logging
import os
import time
from pathlib import Path

import httpx
from aiohttp import web

from .engine import allow_report, END, TTL, Engine, Turn, intent, plain


class Service:
    def __init__(self, path, profiles, token="", board_token=""):
        if not isinstance(profiles, dict):
            raise ValueError("invalid profiles")
        for profile in profiles.values():
            for field in ("devices", "qq"):
                values = profile.get(field, [])
                if not isinstance(values, list) or not all(
                    isinstance(v, str) and v for v in values
                ):
                    raise ValueError("invalid profile binding")
        self.household = None
        self.engine = Engine(path)
        self.profiles = profiles
        self.token = token
        self.board_token = board_token
        self.bindings = {}
        self.cards = {}
        self.pending = {}
        self.report_token = os.getenv("STUDY_REPORT_TOKEN", "")
        self.tasks = set()

    async def close(self):
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)
        self.engine.close()

    async def notify(self, message, secret):
        from ..actions import actions

        if (
            actions.gate.decision(
                actions.now_context("notify"),
                actions.Action("notify", "study.home", {}),
            )
            != "allowed"
        ):
            return
        try:
            async with httpx.AsyncClient(timeout=4) as client:
                response = await client.post(
                    "http://hermes:8644/webhooks/ha-alert",
                    headers={"X-Gitlab-Token": secret},
                    json={"message": message},
                )
                response.raise_for_status()
        except httpx.HTTPError:
            logging.getLogger(__name__).warning("Study summary delivery failed")

    def send_summary(self, person):
        # Only the existing Home Channel can receive automatic reports.
        secret = os.getenv("STUDY_WEBHOOK_SECRET")
        if not secret or self.profiles[person].get("notify_home") is not True:
            return
        message = f"{person}的英语学习小结\n" + self.engine.store.report(person)
        task = asyncio.create_task(self.notify(message, secret))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    @classmethod
    def configured(cls):
        path = os.getenv("STUDY_DB")
        if not path:
            return None
        return cls(
            path,
            json.loads(os.getenv("STUDY_PROFILES") or "{}"),
            os.getenv("STUDY_TOKEN", ""),
            os.getenv("STUDY_BOARD_TOKEN", ""),
        )

    def forget(self, key):
        self.engine.forget(key)
        self.bindings.pop(key, None)
        self.cards.pop(key, None)
        self.pending.pop(key, None)

    def route(self, key, text):
        return key in self.bindings or intent(text)

    async def voice(self, key, device, text, speaker=None):
        allowed = [
            name
            for name, p in self.profiles.items()
            if device and device.lower() in [d.lower() for d in p.get("devices", [])]
        ]
        if not allowed:
            return Turn("这台设备还没有绑定学习档案。", False)
        cmd = plain(text)
        previous = self.bindings.get(key)
        person = previous or (
            speaker if speaker in allowed else allowed[0] if len(allowed) == 1 else None
        )
        for name in allowed:
            if cmd in (
                name,
                "我是" + name,
                "换成" + name,
                "换" + name + "来学习",
            ) or cmd.startswith("我是" + name + "开始"):
                person = name
                text = self.pending.pop(key, "开始英语学习")
                break
        if not person:
            self.pending.setdefault(key, text)
            self.bindings[key] = ""
            if cmd in END:
                self.forget(key)
                return Turn("已退出学习。", False)
            return Turn("今天谁来学习？请说我是，加上名字。")
        if previous != person:
            text = self.pending.pop(key, text)
            self.forget(key)
        self.bindings[key] = person
        ongoing = key in self.engine.sessions
        token = allow_report.set(
            self.household is None or self.profiles[person].get("share_home") is True
        )
        try:
            result = await self.engine.handle(
                key,
                text,
                person,
                self.profiles[person].get("child", False),
                spoken=True,
            )
        finally:
            allow_report.reset(token)
        if result.active:
            self.cards.pop(key, None)
            if result.card:
                self.cards[key] = (time.monotonic(), device, result.card)
        else:
            self.forget(key)
            if ongoing and (cmd in END or result.completed):
                self.send_summary(person)
        return result

    def routes(self, app, runtime=None):
        if runtime is None:
            from ..apps.catalog import build
            from ..runtime_http import configure

            runtime = build(self)
            configure(app, runtime, self)

            async def cleanup(_):
                await runtime.close()

            app.on_cleanup.append(cleanup)

        def enabled(handler):
            async def checked(request):
                if not runtime.entries["english"].enabled:
                    raise web.HTTPNotFound()
                return await handler(request)

            return checked

        if self.report_token:
            app.router.add_get("/study/report", enabled(self.report))
        if self.board_token:
            app.router.add_get("/study/board", enabled(self.board))
            app.router.add_get("/study/card", enabled(self.card))

    @staticmethod
    def authorized(request, token):
        return bool(token) and hmac.compare_digest(
            request.headers.get("Authorization", "").encode(),
            ("Bearer " + token).encode(),
        )

    async def report(self, request):
        if not self.authorized(request, self.report_token):
            raise web.HTTPUnauthorized()
        person = request.query.get("person", "")
        if self.profiles.get(person, {}).get("share_home") is not True:
            raise web.HTTPForbidden()
        days = 7 if request.query.get("period") == "week" else 1
        return web.json_response({"summary": self.engine.store.report(person, days)})

    async def qq_turn(self, key, chat, text):
        people = [
            n for n, p in self.profiles.items() if chat and chat in p.get("qq", [])
        ]
        if self.household:
            viewer = self.household.by_chat.get(chat)
            people = [
                name
                for name in people
                if any(
                    p.get("study") == name and self.household.can_report(viewer, mid)
                    for mid, p in self.household.members.items()
                )
            ]
        if not people:
            raise PermissionError
        person = people[0]
        if text.startswith(("导入词表 ", "查看学习报告 ")):
            person = text.splitlines()[0].split(" ", 1)[1].strip()
            if person not in people:
                raise PermissionError
            reply = (
                self.engine.store.import_words(person, text.splitlines()[1:])
                if text.startswith("导入词表 ")
                else self.engine.store.report(person, 7)
            )
            return Turn(reply, key in self.engine.sessions)
        self.bindings[key] = person
        return await self.engine.handle(
            key, text, person, self.profiles[person].get("child", False), True
        )

    async def board(self, request):
        return web.Response(
            text=Path(__file__).with_name("board.html").read_text(),
            content_type="text/html",
            headers={"Referrer-Policy": "no-referrer"},
        )

    async def card(self, request):
        if not self.authorized(request, self.board_token):
            raise web.HTTPUnauthorized()
        device = request.query.get("device", "")
        card = next(
            (
                c
                for t, d, c in sorted(self.cards.values(), reverse=True)
                if d == device and time.monotonic() - t < min(TTL, 120)
            ),
            "",
        )
        return web.json_response({"card": card}, headers={"Cache-Control": "no-store"})
