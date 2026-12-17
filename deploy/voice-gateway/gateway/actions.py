"""Trusted adapter for paired confirmations and fixed local timer templates."""

import asyncio
import importlib.util
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from .runtime import Reply


def load_actions():
    directory = Path(os.getenv("HOME_RULES_DIR", "/app/home-rules"))
    if not directory.is_dir():
        directory = (
            Path(__file__).resolve().parents[2] / "hermes/profile/mcp/home_rules"
        )
    spec = importlib.util.spec_from_file_location(
        "xq_actions", directory / "xq_actions.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


actions = load_actions()


def send_ha(action):
    """The only private actuator. Never accept a URL, service or target from conversation."""
    if not re.fullmatch(r"ha\.[a-z0-9_]+\.[a-z0-9_]+", action.kind) or not re.fullmatch(
        r"[a-z0-9_]+\.[a-z0-9_]+", action.target
    ):
        return actions.Receipt("denied")
    _, domain, service = action.kind.split(".")
    if domain != action.target.split(".")[0] or domain in (
        "script",
        "automation",
        "scene",
        "shell_command",
    ):
        return actions.Receipt("denied")
    try:
        result = httpx.post(
            os.environ["XIAOQI_HA_URL"].rstrip("/")
            + f"/api/services/{domain}/{service}",
            headers={"Authorization": "Bearer " + os.environ["XIAOQI_HA_TOKEN"]},
            json={**action.params, "entity_id": action.target},
            timeout=4,
            follow_redirects=False,
        )
        return actions.Receipt("accepted" if result.is_success else "failed")
    except httpx.TransportError:
        return actions.Receipt("unknown")


class Broker:
    def __init__(self, gate=actions.gate, send=send_ha):
        self.gate, self.send = gate, send
        self.waiting = {}
        self.task = None

    async def query(self, turn):
        text = turn.text.strip()
        if not text.startswith(("申请操作 ", "确认操作 ")):
            return None
        if turn.source != "qq" or not turn.member:
            return Reply("仅限已绑定成员私聊。")
        now = self.gate.clock()
        self.waiting = {k: v for k, v in self.waiting.items() if v[0].expires > now}
        key = (turn.key, turn.member)
        try:
            if text.startswith("申请操作 "):
                rows = (self.gate.load() or {}).get("private", {}).get(turn.member, [])
                row = next(r for r in rows if r["name"] == text[5:].strip())
                ctx = actions.Context(
                    "qq",
                    actions.fingerprint([turn.key, turn.id]),
                    now + 60,
                    turn.member,
                )
                action = actions.parse(row)
                result = self.gate.challenge(ctx, action)
                if result.status == "confirm":
                    self.waiting[key] = (ctx, action)
                    args = json.dumps(action.params, ensure_ascii=False, sort_keys=True)
                    return Reply(
                        f"请核对 {action.kind} {action.target} {args}。60 秒内单独回复 确认操作 {result.value}"
                    )
            elif key in self.waiting:
                ctx, action = self.waiting.pop(key)
                result = await asyncio.to_thread(
                    self.gate.execute, ctx, action, self.send, text[5:].strip()
                )
                return Reply(
                    {
                        "accepted": "已受理，待设备核实。",
                        "verified": "状态已核实。",
                        "unknown": "结果未知，请先核实。",
                    }.get(result.status, "未执行。")
                )
        except (TypeError, ValueError, KeyError, StopIteration, AttributeError):
            pass
        return Reply("操作未获授权或确认已过期。")

    def run_job(self, name, at, db):
        # Called from the scheduler, never from a prompt. Re-read grants at fire time.
        rules = self.gate.load() or {}
        row = rules.get("jobs", {}).get(name)
        if not row or not row.get("owner") or row.get("enabled") is not True:
            return actions.Receipt("denied")
        action = actions.parse(row)
        owner = row["owner"]
        when = datetime.fromtimestamp(at, ZoneInfo(row.get("zone", "Asia/Shanghai")))
        grant = actions.job_digest(name, row)
        if when.strftime("%H:%M") != row["at"]:
            return actions.Receipt("denied")
        slot = name + ":" + when.strftime("%Y-%m-%d-%H%M")
        ctx = actions.Context(
            "cron", slot, int(at) + 60 - when.second, owner, job=name, grant=grant
        )
        if self.gate.decision(ctx, action) != "allowed":
            return actions.Receipt("denied")
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("CREATE TABLE IF NOT EXISTS jobs(slot PRIMARY KEY,ts REAL)")
            conn.execute("DELETE FROM jobs WHERE ts<?", (at - 604800,))
            if not conn.execute(
                "INSERT OR IGNORE INTO jobs VALUES (?,?)", (slot, at)
            ).rowcount:
                return actions.Receipt("duplicate")
        return self.gate.execute(ctx, action, self.send)

    async def start(self, *_):
        path = os.getenv("XIAOQI_JOB_DB")
        if path and os.getenv("XIAOQI_POLICY"):
            self.task = asyncio.create_task(self.run(path))

    async def run(self, path):
        while True:
            rules = self.gate.load() or {}
            jobs = rules.get("jobs")
            for name in jobs if isinstance(jobs, dict) else ():
                try:
                    await asyncio.to_thread(self.run_job, name, time.time(), path)
                except Exception:
                    import logging

                    logging.getLogger(__name__).warning(
                        "job failed, will not replay a reserved slot"
                    )
            await asyncio.sleep(20)

    async def close(self, *_):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
