"""Best-effort local rules. Only the bounded simulation inbox is available in v2."""

import asyncio
import logging
import math
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from .actions import actions
from .runtime import Observation


@dataclass(frozen=True)
class Notice:
    key: str
    recipient: str
    target: str
    text: str
    due: float
    expiry: float


def in_quiet_hours(now, quiet):
    if not quiet:
        return False
    start, end = quiet
    hm = now.strftime("%H:%M")
    return start <= hm < end if start <= end else hm >= start or hm < end


class Proactive:
    def __init__(
        self, hub, runtime, config, busy=lambda target: False, gate=actions.gate
    ):
        self.hub, self.runtime, self.config, self.busy, self.gate = (
            hub,
            runtime,
            config,
            busy,
            gate,
        )
        self.inbox = deque(maxlen=256)
        self.pending = {}
        self.sent = {}
        self.rising = {}
        self.latched = set()
        self.task = None
        self.queue = None
        self.handlers = {
            "commute": self.commute,
            "sensor": self.sensor,
            "lesson": self.lesson,
        }
        self.rules = {}
        seen = set()
        for r in config.get("subscriptions", []):
            if not isinstance(r, dict) or r.get("enabled") is not True:
                continue
            if not all(
                isinstance(r.get(k, ""), str)
                for k in (
                    "scope",
                    "area",
                    "student",
                    "kind",
                    "id",
                    "type",
                    "target",
                    "member",
                )
            ):
                continue
            key = r.get("id")
            if not key or r.get("type") not in self.handlers:
                continue
            if key in seen:
                self.rules.pop(key, None)
                continue
            seen.add(key)
            self.rules[key] = r

    def emit(self, event_id, kind, data):
        person = next(
            (
                mid
                for mid, p in self.runtime.household.members.items()
                if p.get("study") and p["study"] == data.get("profile")
            ),
            None,
        )
        if not person:
            return
        now = self.hub.clock()
        self.hub.publish(
            Observation(
                event_id,
                kind,
                "runtime",
                "member/" + person,
                now,
                now,
                now + 600,
                {},
                basis="event",
            )
        )

    def one(self, kind, scope, source):
        rows = self.hub.latest(kind, scope, source)
        if len(rows) == 1:
            return rows[0]

    def commute(self, r, now):
        if not r["scope"].startswith("member/" + r["member"] + "/"):
            return
        traffic = self.one("traffic.time", r["scope"], r["source"])
        if not traffic:
            return
        minutes = int(traffic.value["minutes"])
        if not 1 <= minutes <= 360:
            return
        hour, minute = map(int, r["arrival"].split(":"))
        arrival = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        leave = arrival - timedelta(minutes=minutes + r["buffer"])
        normal = arrival - timedelta(minutes=r["normal"] + r["buffer"])
        text = f"建议{leave:%H:%M}出门，平时为{normal:%H:%M}。"
        rain = self.one("weather.rain", r["area"], r["weather"])
        if rain and rain.value.get("rain") is True:
            text += "沿途有雨，记得带伞。"
        due = leave.timestamp() - 60 * r.get("lead", 0)
        yield (
            str(now.date()),
            text,
            due,
            min(traffic.expires_at, leave.timestamp() + 60),
        )

    def sensor(self, r, now):
        row = self.one(r["kind"], r["scope"], r["source"])
        key = r["id"]
        try:
            value = float(row.value[r["field"]]) if row else math.nan
        except (TypeError, ValueError, KeyError):
            value = math.nan
        if not math.isfinite(value) or value <= r["reset"]:
            self.rising.pop(key, None)
            self.latched.discard(key)
            return
        if value < r["high"] and key not in self.latched:
            self.rising.pop(key, None)
            return
        since = self.rising.setdefault(key, now.timestamp())
        due = since + r.get("hold", 0)
        if now.timestamp() >= due:
            self.latched.add(key)
        yield str(since), r["message"], due, row.expires_at

    def lesson(self, r, now):
        if not self.runtime.household.can_report(r["member"], r["student"]):
            return
        for row in self.hub.latest(
            "english.lesson.completed.v1", "member/" + r["student"], "runtime"
        ):
            yield row.id, "本次英语练习已完成。", row.received_at, row.expires_at

    def tick(self):
        # Rebuild pending from current facts and current consents, never a stale payload.
        ts = self.hub.clock()
        self.sent = {k: v for k, v in self.sent.items() if v > ts}
        self.pending = {}
        for key, r in self.rules.items():
            try:
                if (
                    r.get("enabled") is not True
                    or r["member"] not in self.runtime.household.members
                ):
                    continue
                channel = self.config["receivers"][r["target"]]
                if (
                    channel.get("member") != r["member"]
                    or channel.get("type") != "mock"
                ):
                    continue
                personal = r.get("scope", "").startswith("member/")
                if personal and r["scope"].split("/")[1] != r["member"]:
                    continue
                if (personal or r["type"] != "sensor") and channel.get(
                    "private"
                ) is not True:
                    continue
                now = datetime.fromtimestamp(
                    ts, ZoneInfo(r.get("zone", "Asia/Shanghai"))
                )
                for eid, text, due, expiry in self.handlers[r["type"]](r, now):
                    token = key + ":" + eid
                    if token in self.sent or ts >= expiry:
                        continue
                    n = Notice(token, r["member"], r["target"], text, due, expiry)
                    if (
                        ts < due
                        or in_quiet_hours(now, r.get("quiet"))
                        or self.busy(n.target)
                    ):
                        self.pending[token] = n
                        continue
                    action = actions.Action(
                        "notify", n.target, {"member": n.recipient, "rule": key}
                    )
                    ctx = actions.Context("event", token, expiry, n.recipient)
                    result = self.gate.execute(
                        ctx, action, lambda _: self.inbox.append(n)
                    )
                    if result.status == "accepted":
                        self.sent[token] = ts + 86400
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "rule %s skipped (%s)", key, type(exc).__name__
                )

    async def run(self):
        while True:
            self.tick()
            try:
                await asyncio.wait_for(self.queue.get(), 1)
            except TimeoutError:
                pass

    async def start(self, *_):
        if not self.rules or self.task:
            return
        scopes = set()
        kinds = {"traffic.time", "weather.rain", "english.lesson.completed.v1"}
        for r in self.rules.values():
            scopes.update(
                [
                    r.get("scope", ""),
                    r.get("area", ""),
                    "member/" + r.get("student", ""),
                ]
            )
            kinds.add(r.get("kind", ""))
        self.queue = self.hub.subscribe(scopes, kinds)
        self.runtime.emit = self.emit
        self.task = asyncio.create_task(self.run())

    async def close(self, *_):
        if self.task:
            self.runtime.emit = None
            self.hub.unsubscribe(self.queue)
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
