"""Trusted, in-process Activity API. No transport, model or database imports."""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable, Protocol
from weakref import WeakValueDictionary
from .identity import Household

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Observation:
    id: str
    kind: str
    source: str
    scope: str
    observed_at: float
    received_at: float
    expires_at: float
    value: dict
    quality: str = "valid"
    revision: int = 0
    effective_at: float = 0
    link: str = ""
    basis: str = "measured"


@dataclass(frozen=True)
class Turn:
    key: str
    text: str
    source: str = "voice"
    device: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    member: str = ""
    speaker: str = ""
    outputs: tuple[str, ...] = ("text",)
    deadline: float = field(default_factory=lambda: time.monotonic() + 14)


@dataclass(frozen=True)
class InteractionProfile:
    silence_ms: int = 1200
    idle_timeout_s: int = 55
    exit_policy: str = "platform"
    audio_mode: str = "default"
    language: str = "zh"
    rate: int = 0
    voices: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Reply:
    text: str
    active: bool = False
    state: object = None
    card: str = ""
    denied: bool = False
    profile: InteractionProfile = InteractionProfile()
    events: tuple[tuple[str, dict], ...] = ()


@dataclass(frozen=True)
class Manifest:
    id: str
    starts: tuple[str, ...]
    idle: float = 900
    api: int = 1
    requires: tuple[str, ...] = ()
    devices: tuple[str, ...] | None = None
    chats: tuple[str, ...] | None = None
    emits: tuple[str, ...] = ()
    speaker_hint: bool = False


class Activity(Protocol):
    async def handle(self, turn: Turn, state: object) -> Reply: ...
    async def close(self, key: str, reason: str) -> None: ...


@dataclass
class Entry:
    spec: Manifest
    app: Activity | None
    match: Callable[[str], bool] | None
    enabled: bool = False


@dataclass
class Session:
    entry: Entry
    state: object = None
    timer: asyncio.TimerHandle | None = None
    reset: Callable | None = None


def plain(text):
    return (
        re.sub(r"[^a-z0-9一-龥]", "", text.lower())
        .removeprefix("你好小七")
        .removeprefix("小七")
    )


class Runtime:
    def __init__(self):
        self.entries: dict[str, Entry] = {}
        self.sessions: dict[str, Session] = {}
        self.locks = WeakValueDictionary()
        self.recent = OrderedDict()
        self.emit = None
        self.household = Household()
        self.query = None

    def wants_speaker(self, key, text):
        if key in self.sessions:
            return False
        try:
            return any(e.spec.speaker_hint and e.app for e in self.candidates(text))
        except Exception:
            return False

    def register(self, spec, factory, *, match=None, enabled=True, grants=()):
        starts = {plain(s) for s in spec.starts}
        if (
            not spec.id
            or spec.id in self.entries
            or "" in starts
            or not starts
            or spec.idle <= 0
        ):
            raise ValueError("invalid or duplicate manifest")
        for other in self.entries.values():
            if starts.intersection(map(plain, other.spec.starts)):
                raise ValueError("ambiguous activity entry")
        entry = self.entries[spec.id] = Entry(spec, None, match)
        if enabled and spec.api == 1 and set(spec.requires).issubset(grants):
            try:
                entry.app = factory()
                entry.enabled = entry.app is not None
            except Exception as exc:
                log.warning("cannot load %s (%s)", spec.id, type(exc).__name__)
        return entry.app

    def candidates(self, text):
        token = plain(text)
        for entry in self.entries.values():
            if token in map(plain, entry.spec.starts) or (
                entry.match and entry.match(text)
            ):
                yield entry

    def _lock(self, key):
        return self.locks.setdefault(key, asyncio.Lock())

    async def _end(self, key, reason):
        session = self.sessions.pop(key, None)
        if not session:
            return
        if session.timer:
            session.timer.cancel()
        try:
            async with asyncio.timeout(1):
                await session.entry.app.close(key, reason)
        except Exception as exc:
            log.warning("activity cleanup failed (%s)", type(exc).__name__)
        if session.reset and reason in ("expired", "disabled"):
            try:
                await session.reset()
            except Exception:
                log.warning("terminal reset failed")

    async def disconnect(self, key):
        async with self._lock(key):
            await self._end(key, "disconnect")
            for token in list(self.recent):
                if token[0] == key:
                    del self.recent[token]

    async def disable(self, name):
        entry = self.entries[name]
        entry.enabled = False
        for key, session in list(self.sessions.items()):
            if session.entry is entry:
                async with self._lock(key):
                    if self.sessions.get(key) is session:
                        await self._end(key, "disabled")
        shutdown = getattr(entry.app, "shutdown", None)
        entry.app = None
        self.recent.clear()
        if shutdown:
            try:
                async with asyncio.timeout(1):
                    await shutdown()
            except Exception as exc:
                log.warning("plugin shutdown failed (%s)", type(exc).__name__)

    async def close(self):
        for key in list(self.sessions):
            await self.disconnect(key)
        for name in self.entries:
            await self.disable(name)

    async def _expire(self, key, session, timer):
        async with self._lock(key):
            if self.sessions.get(key) is session and session.timer is timer:
                await self._end(key, "expired")

    async def dispatch(self, turn: Turn, *, claimed=None, reset=None, expected=False):
        """Only None permits household fallback. Claim before the first plugin await."""
        async with self._lock(turn.key):
            token = (turn.key, turn.id)
            if token in self.recent:
                return self.recent[token]
            reply = await self._route(turn, claimed, reset, expected)
            if reply is not None and turn.source == "qq":
                self.recent[token] = reply
                if len(self.recent) > 512:
                    self.recent.popitem(last=False)
            return reply

    async def _route(self, turn, claimed, reset, expected):
        key = turn.key
        session = self.sessions.get(key)
        if not session:
            try:
                hits = list(self.candidates(turn.text))
            except Exception:
                return Reply("应用入口暂时不可用，请重试。")
            if not hits:
                if expected:
                    return Reply("会话已重置，请重新开始。")
                if re.search(
                    r"假如|假设|比如说|练习说|翻译|[“「\"]", turn.text
                ) and re.search("开|关|播放|执行|回来了|启动|切换|解锁", turn.text):
                    return Reply("这是在举例吗？需要操作时请单独说指令。")
                if self.query:
                    try:
                        async with asyncio.timeout_at(turn.deadline):
                            return await self.query(turn)
                    except Exception as exc:
                        log.warning("query unavailable (%s)", type(exc).__name__)
                        return Reply("查询暂时不可用，请稍后重试。")
                return None
            if len(hits) > 1:
                return Reply("请明确要进入哪个应用。")
            (entry,) = hits
            scope = entry.spec.chats if turn.source == "qq" else entry.spec.devices
            if (
                not entry.enabled
                or not entry.app
                or (scope is not None and turn.device not in scope)
            ):
                return Reply("当前入口未启用这个应用。")
            session = self.sessions[key] = Session(entry, reset=reset)
        if session.timer:
            session.timer.cancel()
        try:
            if not session.entry.enabled:
                return Reply("应用正在关闭。")
            if claimed:
                await claimed()
            if plain(turn.text).startswith(
                ("取消应用", "退出应用", "取消当前应用")
            ) or plain(turn.text) in ("取消", "退出"):
                await self._end(key, "cancel")
                return Reply("已退出。")
            if time.monotonic() >= turn.deadline:
                raise TimeoutError
            async with asyncio.timeout_at(turn.deadline):
                reply = await session.entry.app.handle(turn, session.state)
            if not isinstance(reply, Reply) or not isinstance(reply.text, str):
                raise ValueError("bad reply")
            if asyncio.current_task().cancelling():
                raise asyncio.CancelledError
            if time.monotonic() > turn.deadline:
                raise TimeoutError
            session.state = reply.state
            if not reply.active:
                await self._end(key, "finished")
            for kind, data in reply.events:
                if self.emit and kind in session.entry.spec.emits:
                    try:
                        self.emit(turn.id, kind, data)
                    except Exception as exc:
                        log.warning("event dispatch failed (%s)", type(exc).__name__)
            return reply
        except Exception as exc:
            log.warning(
                "activity %s failed (%s)", session.entry.spec.id, type(exc).__name__
            )
            return Reply("应用暂时不可用，请重试或说退出应用。", True, session.state)
        finally:
            if self.sessions.get(key) is session:
                timer = asyncio.get_running_loop().call_later(
                    session.entry.spec.idle,
                    lambda: asyncio.create_task(self._expire(key, session, timer)),
                )
                session.timer = timer
