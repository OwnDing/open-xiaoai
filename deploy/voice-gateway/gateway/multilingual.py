"""Ordered, bounded lookahead for replies with language-specific voices."""

import asyncio
from collections import deque
from contextlib import aclosing
import re

from .text import speech_text, spoken_len

AUDIO_WAIT = 2.8


def segments(text):
    # Expand labels before splitting so the number stays with the English voice.
    text = speech_text(text)
    for part in re.findall(r"[a-zA-Z][a-zA-Z0-9 .,!?，’'\-]*|[^a-zA-Z]+", text):
        if spoken_len(part):
            yield part.strip()


async def stream_parts(text, select, abort):
    """Keep two segments in flight. Only one writer per Edge websocket."""
    pending = deque()
    locks = {}

    async def synthesize(seg, queue):
        try:
            pipe = await select(seg)
            async with locks.setdefault(id(pipe), asyncio.Lock()):
                received = False
                async with aclosing(pipe.stream_pcm(seg, abort)) as source:
                    async for pcm in source:
                        if abort.is_set():
                            break
                        if pcm:
                            received = True
                            await queue.put(pcm)
                if not received and not abort.is_set():
                    raise RuntimeError("empty speech stream")
        except Exception as exc:
            await queue.put(exc)
        else:
            await queue.put(None)

    parts = iter(segments(text))
    try:
        while not abort.is_set():
            while len(pending) < 2:
                seg = next(parts, None)
                if seg is None:
                    break
                queue = asyncio.Queue(maxsize=16)
                pending.append(
                    (seg, queue, asyncio.create_task(synthesize(seg, queue)))
                )
            if not pending:
                return
            seg, queue, task = pending[0]
            while not abort.is_set():
                async with asyncio.timeout(AUDIO_WAIT):
                    item = await queue.get()
                if item is None:
                    break
                if isinstance(item, Exception):
                    raise item
                if abort.is_set():
                    return
                yield seg, item
                seg = None
            if abort.is_set():
                return
            await task
            pending.popleft()
    finally:
        tasks = [task for _, _, task in pending]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def playback_clock():
    """Use elapsed hardware time for sample delivery, immune to guest clock slewing."""
    import time

    try:
        raw = time.CLOCK_MONOTONIC_RAW
        time.clock_gettime(raw)
    except (AttributeError, OSError, ValueError):
        return time.monotonic
    return lambda: time.clock_gettime(raw)


class PlaybackPacer:
    """Prime a small audio buffer, then deliver frames on absolute deadlines."""

    def __init__(self, interval, prebuffer, clock, sleep=asyncio.sleep):
        self.clock = clock
        self.sleep = sleep
        self.interval = interval
        self.lead = (prebuffer - 1) * interval
        self.spacing = min(0.008, interval / prebuffer)
        self.next_due = None
        self.last = None
        self.max_gap = 0.0
        self.rebuffers = 0

    async def wait(self):
        now = self.clock()
        if self.last is not None:
            # Don't send an unbounded burst after a synthesis stall. Restore
            # just the normal startup reserve and keep packet order.
            if now > self.next_due + self.lead:
                self.rebuffers += 1
                self.next_due = now - self.lead
            due = max(self.last + self.spacing, self.next_due)
            if due > now:
                await self.sleep(due - now)
            now = self.clock()
            self.max_gap = max(self.max_gap, now - self.last)
        else:
            self.next_due = now - self.lead
        self.last = now
        self.next_due += self.interval
