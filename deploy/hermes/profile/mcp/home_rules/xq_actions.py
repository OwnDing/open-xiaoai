"""Shared action boundary for trusted host adapters. No model-supplied principals."""

import hashlib
import json
import os
import re
import secrets
import threading
import time
import uuid
from collections import OrderedDict
from contextvars import ContextVar

from pathlib import Path
from typing import NamedTuple


current = ContextVar("action_context", default=None)
cancelled = ContextVar("action_cancelled", default=lambda: False)


class Context(NamedTuple):
    source: str
    request: str
    expires: float
    actor: str = ""
    app: str = "home"
    job: str = ""
    grant: str = ""


class Action(NamedTuple):
    kind: str
    target: str
    params: dict


class Receipt(NamedTuple):
    status: str
    value: object = None


def fingerprint(action):
    wire = json.dumps(
        action,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(wire.encode()).hexdigest()


def parse(row):
    return Action(row["kind"], row["target"], row.get("params", {}))


def job_digest(name, job):
    return fingerprint(
        [name, job["owner"], job["at"], job.get("zone", "Asia/Shanghai"), parse(job)]
    )


def now_context(source):
    return Context(source, uuid.uuid4().hex, time.time() + 30)


def policy():
    path = os.getenv("XIAOQI_POLICY", "")
    if not path:
        return None  # legacy profile, public integrations only
    try:
        rules = json.loads(Path(path).read_text())
        if isinstance(rules, dict):
            return rules
    except (OSError, ValueError):
        pass
    return {}


def eligible(action):
    if not isinstance(action.params, dict) or not isinstance(action.target, str):
        return False
    if not action.kind.startswith("ha."):
        return True
    match = re.fullmatch(r"ha\.([a-z0-9_]+)\.[a-z0-9_]+", action.kind)
    return bool(
        match
        and match[1]
        not in {"script", "automation", "scene", "shell_command", "homeassistant"}
        and re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", action.target)
        and (
            match[1] == action.target.partition(".")[0]
            or (
                action.kind == "ha.androidtv.adb_command"
                and action.target.startswith("media_player.")
            )
        )
        and not {"entity_id", "area_id", "device_id", "floor_id", "label_id", "target"}
        & action.params.keys()
        and not re.search(r"{[{%#]", json.dumps(action.params))
    )


def public(action, rules):
    if action.kind.startswith(
        ("ha.lock.", "ha.alarm_control_panel.", "ha.valve.", "ha.water_heater.")
    ):
        return False
    if action.kind.startswith("ha.") and action.target.partition(".")[0] in {
        "lock",
        "alarm_control_panel",
        "valve",
        "water_heater",
    }:
        return False
    if rules is None:
        return True
    if action.kind in {"music", "tv"}:
        paths = rules.get("media", {}).get(action.kind, [])
        if isinstance(paths, list) and action.target in paths:
            return True
    return any(
        fingerprint(action) == fingerprint(parse(row))
        for row in rules.get("public", [])
    )


class Gate:
    def __init__(self, load=policy, clock=time.time):
        self.load, self.clock = load, clock
        self.lock = threading.Lock()
        self.pending = {}
        self.receipts = OrderedDict()

    def decision(self, ctx, action):
        if (
            ctx.expires <= self.clock()
            or ctx.app != "home"
            or ctx.source
            not in (
                "voice",
                "qq",
                "mcp",
                "cron",
                "provider",
                "notify",
                "http",
                "ha",
                "event",
            )
        ):
            return "denied"
        try:
            rules = self.load()
            if rules is not None and not eligible(action):
                return "denied"
            if ctx.source == "cron":
                job = (rules or {}).get("jobs", {}).get(ctx.job, {})
                grants = (rules or {}).get("schedule_grants", {}).get(ctx.actor, [])
                if (
                    not ctx.actor
                    or not ctx.job
                    or job.get("enabled") is not True
                    or job["owner"] != ctx.actor
                    or job_digest(ctx.job, job) != ctx.grant
                    or not isinstance(grants, list)
                    or ctx.grant not in grants
                    or fingerprint(parse(job)) != fingerprint(action)
                ):
                    return "denied"
            if public(action, rules):
                return "allowed"
            if rules and ctx.source == "qq" and ctx.actor:
                for row in rules.get("private", {}).get(ctx.actor, []):
                    if fingerprint(parse(row)) == fingerprint(action):
                        return "confirm"
        except (TypeError, KeyError, AttributeError, ValueError, OSError):
            pass
        return "denied"

    def challenge(self, ctx, action):
        # A request for a challenge has no actuator, even if policy changes.
        with self.lock:
            if self.decision(ctx, action) != "confirm":
                return Receipt("denied")
            return self._issue(ctx, fingerprint(action))

    def _issue(self, ctx, digest):
        self.pending = {
            k: v for k, v in self.pending.items() if v[0].expires > self.clock()
        }
        token = secrets.token_urlsafe(12)
        self.pending[token] = (ctx, digest)
        return Receipt("confirm", token)

    def execute(self, ctx, action, send, proof=None):
        # Bind the canonical copy that actually gets dispatched, even if a caller mutates its dict.
        action = Action(
            action.kind,
            action.target,
            json.loads(json.dumps(action.params, allow_nan=False)),
        )
        digest = fingerprint(action)
        key = (ctx.source, ctx.actor, ctx.app, ctx.request)
        with self.lock:
            decision = self.decision(ctx, action)
            if decision == "denied" or cancelled.get()():
                return Receipt("denied")
            if key in self.receipts:
                saved, result = self.receipts[key]
                return result if saved == digest else Receipt("denied")
            if proof is not None and decision != "confirm":
                return Receipt("denied")
            if decision == "confirm":
                if proof is None:
                    return self._issue(ctx, digest)
                if self.pending.get(proof) != (ctx, digest):
                    return Receipt("denied")
                del self.pending[proof]
            self.receipts[key] = (digest, Receipt("unknown"))
            if len(self.receipts) > 4096:
                self.receipts.popitem(last=False)
        try:
            value = send(action)
            result = value if isinstance(value, Receipt) else Receipt("accepted", value)
        except (TimeoutError, ConnectionError, OSError):
            result = Receipt("unknown")
        except Exception:
            result = Receipt("failed")
        with self.lock:
            self.receipts[key] = (digest, result)
        return result


gate = Gate()


def require(action, source="mcp"):
    if gate.decision(now_context(source), action) != "allowed":
        raise PermissionError("操作不在当前许可范围内")


def ha_action(path, data):
    _, _, _, domain, service = path.split("/")
    return Action(
        f"ha.{domain}.{service}",
        str(data.get("entity_id", "")),
        {k: v for k, v in data.items() if k != "entity_id"},
    )


def inspect_scene(ha, entity, stack=()):
    """Accept only explicit, synchronous, static HA service steps. Check every leaf."""
    if (
        not re.fullmatch(r"script\.xiaoqi_scene_[a-z0-9_]+", entity)
        or entity in stack
        or len(stack) >= 4
    ):
        raise PermissionError("无法核对场景")
    steps = ha.get_config("script", entity.partition(".")[2])["sequence"]
    if not steps or len(steps) > 20:
        raise PermissionError("场景为空或过长")
    leaves = []
    for step in steps:
        if set(step) - {"action", "service", "target", "data", "alias"} or (
            "service" in step and "action" in step
        ):
            raise PermissionError("不支持动态或延时步骤")
        op = step.get("action") or step.get("service", "")
        data = dict(step.get("data") or {})
        target = step.get("target") or {}
        if (
            set(target) - {"entity_id"}
            or target.keys() & data.keys()
            or {"area_id", "device_id", "floor_id", "label_id", "target"} & data.keys()
            or re.search(r"{[{%#]", json.dumps(step))
        ):
            raise PermissionError("目标不明确")
        obj = target.get("entity_id", data.pop("entity_id", ""))
        if op.startswith("script."):
            if data or (op != "script.turn_on" and obj):
                raise PermissionError("不允许动态脚本参数")
            leaves.extend(
                inspect_scene(
                    ha, obj if op == "script.turn_on" else op, stack + (entity,)
                )
            )
        else:
            if not obj:
                raise PermissionError("目标为空")
            for item in obj if isinstance(obj, list) else [obj]:
                if not item or op.split(".")[0] != item.split(".")[0]:
                    raise PermissionError("目标不明确")
                action = Action("ha." + op, item, data)
                require(action)
                leaves.append(action)
    return leaves


def check_ha(ha, method, path, body):
    if method == "GET" or (method == "POST" and path == "/api/template"):
        return
    if path.startswith("/api/services/"):
        action = ha_action(path, body or {})
        if action.kind == "ha.script.turn_on" and policy() is not None:
            leaves = inspect_scene(ha, action.target)
            action = Action("scene", action.target, {"digest": fingerprint(leaves)})
            require(action)
            if set(body) != {"entity_id"}:
                raise PermissionError("场景参数未获授权")
            return action
    else:
        action = Action("config." + method, path, body or {})
    require(action)
    return action


def perform(action, transport, source="mcp"):
    """Execute at a synchronous I/O boundary, retaining exceptions for legacy error handling."""
    if cancelled.get()():
        raise InterruptedError("请求已打断")
    if action is None:
        return transport()
    failure = []

    def run(_):
        try:
            if cancelled.get()():
                raise InterruptedError("请求已打断")
            return transport()
        except Exception as exc:
            failure.append(exc)
            raise

    ctx = current.get() or now_context(source)
    ctx = ctx._replace(request=ctx.request + ":" + fingerprint(action))
    result = gate.execute(ctx, action, run)
    if failure:
        raise failure[0]
    if result.status == "denied":
        raise PermissionError("操作未获授权")
    if result.status not in ("accepted", "verified"):
        raise TimeoutError("结果未知")
    return result.value
