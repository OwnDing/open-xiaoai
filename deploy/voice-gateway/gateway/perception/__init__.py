"""Latest observations only. Sources and subscribers are explicitly scoped."""

import asyncio
import logging
import math
import time
from copy import deepcopy
from dataclasses import replace

from ..runtime import Observation, Reply, plain


class Hub:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.cache = {}
        self.sources = {}
        self.subscribers = {}
        self.tasks = set()
        self.gates = {}
        self.retry = {}
        self.questions = {}

    def add(self, source):
        if (
            source.name in self.sources
            or source.name == "runtime"
            or not all(
                isinstance(v, str) and v
                for v in (source.name, source.kind, source.scope)
            )
        ):
            raise ValueError("duplicate source")
        self.sources[source.name] = source
        self.gates[source.name] = asyncio.Lock()

    def subscribe(self, scopes, kinds, *, size=128):
        queue = asyncio.Queue(maxsize=size)
        self.subscribers[queue] = (frozenset(scopes), frozenset(kinds))
        return queue

    def unsubscribe(self, queue):
        self.subscribers.pop(queue, None)

    def publish(self, item: Observation):
        key = (item.source, item.kind, item.scope, item.id)
        old = self.cache.get(key)
        if (
            not all(
                math.isfinite(t)
                for t in (
                    item.observed_at,
                    item.received_at,
                    item.expires_at,
                    item.effective_at,
                )
            )
            or item.observed_at > self.clock()
        ):
            return False
        if old and old.quality == "withdrawn" and item.revision <= old.revision:
            return False
        if old and (item.revision, item.observed_at) < (old.revision, old.observed_at):
            return False
        if old and (item.revision, item.observed_at) == (old.revision, old.observed_at):
            if old.quality == "withdrawn":
                return False
            if old.quality == item.quality:
                return False
        self.cache[key] = deepcopy(item)
        if len(self.cache) > 2048:
            self.cache.pop(next(iter(self.cache)))
        for queue, (scopes, kinds) in self.subscribers.items():
            if item.scope in scopes and item.kind in kinds:
                if queue.full():
                    queue.get_nowait()
                queue.put_nowait(deepcopy(item))
        return True

    def latest(self, kind, scope, source=None):
        now = self.clock()
        return [
            deepcopy(v)
            for v in self.cache.values()
            if v.scope == scope
            and v.kind == kind
            and (source is None or v.source == source)
            and v.quality == "valid"
            and v.effective_at <= now < v.expires_at
            and v.observed_at <= now
        ]

    def offline(self, name, present=()):
        for item in list(self.cache.values()):
            if (
                item.source == name
                and item.quality == "valid"
                and item.id not in present
            ):
                self.publish(replace(item, quality="offline", received_at=self.clock()))

    async def refresh(self, source):
        name = source.name
        async with self.gates[name]:
            deadline, errors = self.retry.get(name, (0, 0))
            if self.clock() < deadline:
                return
            try:
                async with asyncio.timeout(source.timeout):
                    items = list(await source.snapshot())
                for item in items:
                    if (
                        item.scope != source.scope
                        or item.kind != source.kind
                        or name != item.source
                    ):
                        raise ValueError("unbound source")
                # A snapshot is a full replacement, a push is a delta.
                for item in items:
                    self.publish(item)
                self.offline(name, {item.id for item in items})
                self.retry[name] = (self.clock() + source.minimum, 0)
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "source %s unavailable (%s)", name, type(exc).__name__
                )
                self.retry[name] = (
                    self.clock() + max(source.minimum, min(300, 2 ** min(errors, 8))),
                    errors + 1,
                )
                self.offline(name)

    async def snapshot(self, kind, scope, allowed):
        if (kind, scope) not in allowed:
            raise PermissionError
        await asyncio.gather(
            *(
                self.refresh(s)
                for s in self.sources.values()
                if (s.kind, s.scope) == (kind, scope) and hasattr(s, "snapshot")
            )
        )
        return self.latest(kind, scope)

    async def query(self, turn):
        q = self.questions.get(plain(turn.text))
        if not q:
            return None
        scope = q.get("scope", "")
        kind = q.get("kind")
        if turn.source == "voice":
            subject, allowed = turn.device, q.get("devices")
        elif turn.source == "qq":
            subject, allowed = turn.member, q.get("members")
        else:
            return Reply("当前渠道无权查询。")
        if (
            not subject
            or not isinstance(allowed, list)
            or subject not in allowed
            or (
                scope.startswith("member/")
                and (turn.source != "qq" or scope.split("/")[1] != subject)
            )
        ):
            return Reply("当前渠道无权查询。")
        rows = await self.snapshot(kind, scope, {(kind, scope)})
        if not rows:
            return Reply("暂无有效数据。")
        values = [str(row.value.get(q["field"], "未知"))[:240] for row in rows]
        if len(set(values)) > 1:
            return Reply(
                "来源不一致，"
                + "，".join(f"{r.source} 报告 {v}" for r, v in zip(rows, values))
            )
        return Reply(f"{q['label']}，{values[0]}{q.get('unit', '')}。")

    async def _run(self, source):
        if hasattr(source, "subscribe"):
            cursor = None
            while True:
                try:
                    async for item in source.subscribe(cursor):
                        if (item.source, item.scope, item.kind) == (
                            source.name,
                            source.scope,
                            source.kind,
                        ):
                            self.publish(item)
                            cursor = item.id
                except Exception:
                    logging.getLogger(__name__).warning("subscription disconnected")
                self.offline(source.name)
                await asyncio.sleep(max(0.1, source.minimum))
        while True:
            if source.in_window(self.clock()):
                await self.refresh(source)
            await asyncio.sleep(source.interval)

    async def start(self, *_):
        for source in self.sources.values():
            if hasattr(source, "subscribe") or source.interval > 0:
                self.tasks.add(asyncio.create_task(self._run(source)))

    async def close(self, *_):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks.clear()
