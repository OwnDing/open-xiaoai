"""Read-only HA state and mapped JSON feeds. No text is sent to the agent."""

import json
import logging
import os
import math
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import aiohttp

from ..runtime import Observation, plain
from . import Hub


def timestamp(value, default):
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    dt = datetime.fromisoformat(value)
    if not dt.tzinfo:
        raise ValueError("timestamp must include timezone")
    return dt.timestamp()


def field(row, path):
    for segment in path.split("."):
        row = row[segment]
    return row


class JsonFeed:
    basis = "reported"

    def __init__(self, cfg, clock=time.time):
        self.cfg = cfg
        self.clock = clock
        self.name, self.kind, self.scope = (cfg[k] for k in ("name", "kind", "scope"))
        self.interval = max(0, float(cfg.get("interval", 0)))
        self.minimum = max(0.1, float(cfg.get("minimum", 5)))
        self.timeout = max(0.05, min(10, float(cfg.get("timeout", 2))))
        self.ttl = float(cfg.get("ttl", 120))
        if (
            not all(
                map(
                    math.isfinite, (self.interval, self.minimum, self.timeout, self.ttl)
                )
            )
            or self.ttl <= 0
        ):
            raise ValueError("invalid feed time")
        window = cfg.get("window")
        if window is not None and (
            not isinstance(window, list)
            or len(window) != 2
            or not all(re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", v) for v in window)
        ):
            raise ValueError("invalid window")
        self.url = cfg["url"]
        self.fields = cfg["fields"]
        self.zone = ZoneInfo(cfg.get("zone", "Asia/Shanghai"))

    def in_window(self, now):
        window = self.cfg.get("window")
        if not window:
            return True
        hm = datetime.fromtimestamp(now, self.zone).strftime("%H:%M")
        start, end = window
        return start <= hm < end if start <= end else hm >= start or hm < end

    def parse(self, row, now):
        quality = row.get("quality", "valid")
        values = (
            {}
            if quality != "valid"
            else {k: field(row, v) for k, v in self.fields.items()}
        )
        observed = timestamp(row.get("observed_at"), now)
        return Observation(
            str(row.get("id", self.name)),
            self.kind,
            self.name,
            self.scope,
            observed,
            now,
            min(
                timestamp(row.get("expires_at"), observed + self.ttl),
                observed + self.ttl,
            ),
            values,
            quality,
            int(row.get("revision", 0)),
            timestamp(row.get("effective_at"), 0),
            str(row.get("link", "")),
            self.basis,
        )

    async def snapshot(self):
        headers = {}
        if self.cfg.get("token_env"):
            headers["Authorization"] = "Bearer " + os.environ[self.cfg["token_env"]]
        async with aiohttp.ClientSession() as client:
            async with client.get(
                self.url, headers=headers, allow_redirects=False
            ) as response:
                if response.status != 200:
                    raise ValueError("feed unavailable")
                data = bytearray()
                async for block in response.content.iter_chunked(65536):
                    data.extend(block)
                    if len(data) > 1048576:
                        raise ValueError("feed too large")
                rows = json.loads(data)
        if self.cfg.get("items"):
            rows = field(rows, self.cfg["items"])
        now = self.clock()
        return [
            self.parse(r, now)
            for r in (rows if isinstance(rows, list) else [rows])[:128]
        ]


class HAState(JsonFeed):
    basis = "measured"

    def parse(self, row, now):
        if row["entity_id"] != self.cfg["entity"]:
            raise ValueError("wrong entity")
        if row["state"] in ("unknown", "unavailable", None):
            row = dict(row, quality="offline")
        return super().parse(dict(row, id=row["entity_id"]), now)


class Weather(JsonFeed):
    basis = "forecast"


class Traffic(JsonFeed):
    basis = "estimated"


class Bulletin(JsonFeed):
    pass


SOURCES = {
    "ha": HAState,
    "weather": Weather,
    "traffic": Traffic,
    "bulletin": Bulletin,
    "json": JsonFeed,
}


def configured(config, clock=time.time):
    hub = Hub(clock)
    for cfg in config.get("sources", []):
        try:
            if cfg.get("enabled") is True:
                hub.add(SOURCES[cfg["type"]](cfg, clock))
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "skipped source (%s)", type(exc).__name__
            )
    for q in config.get("questions", []):
        if not isinstance(q, dict) or not isinstance(q.get("ask"), str):
            continue
        key = plain(q["ask"])
        if not key:
            continue
        if key in hub.questions or not all(
            isinstance(q.get(k), str) and q[k]
            for k in ("kind", "scope", "field", "label")
        ):
            hub.questions[key] = {"blocked": True}
        else:
            hub.questions[key] = q
    return hub
