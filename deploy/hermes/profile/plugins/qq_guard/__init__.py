"""qq_guard: QQ private chats go through the speaker's tool-call guard.

A message from QQ normally reaches Hermes' agent directly, without the checks
the speaker's xiaozhi provider (deploy/hermes/xiaozhi-provider/hermes.py) runs
around it. This plugin answers a paired user's plain text message itself, with
that same provider:

- saved scene phrases and music requests run without the model;
- a reply that says a device was switched, a rule saved or a state read, with
  no tool call behind it this turn, is dropped and the request retried once
  with a reminder (then "这次没有真正执行成功……");
- device, history and TV questions must call their tools.

The provider talks to Hermes' own API server (stateless chat completions with
the conversation so far, like the speaker), so these turns are api_server
sessions. The plugin keeps the last few QQ turns per chat as that history.

Everything else is left to Hermes (return None): other platforms, groups,
slash commands, images/voice/files, unpaired senders (they still get the
pairing flow). Once dispatched, failures cannot be replayed to another agent.

Files: hermes.py is copied next to this file by install.sh; scene_run.py and
ha.py are read from $HERMES_HOME/mcp/home_rules (installed for the MCP server).
"""

import asyncio
import importlib.util
import json
import logging
import os
import sqlite3
from contextlib import closing
import sys
import threading
import time
import types
import urllib.request
from datetime import datetime
from pathlib import Path

logger = logging.getLogger("hermes_plugins.qq_guard")

HERE = Path(__file__).resolve().parent
HERMES_HOME = Path(os.environ.get("HERMES_HOME", "/opt/data"))
HISTORY_FILE = HERMES_HOME / "qq_guard_history.json"
KEEP_MESSAGES = 12  # the last six exchanges
IDLE_RESET_S = 30 * 60  # a new conversation after half an hour of quiet
WEEKDAYS = "一二三四五六日"

# Replies for QQ instead of the speaker's "你再说一遍吧".
PROVIDER_CONFIG = {
    "base_url": "http://127.0.0.1:8642/v1",
    "model_name": "xiaoqi-home",
    "search_filler": "",
    "search_failed_reply": "这次没查到，你再问我一次吧。",
    "claim_failed_reply": "这次没有真正执行成功，你再发一遍吧。",
    "state_failed_reply": "这次没查到设备现在的状态，你再问我一次吧。",
    "save_failed_reply": "这次没有保存成功，你再发一遍吧。",
    "delete_failed_reply": "这次没有删成，你再发一遍吧。",
    "music_url": "http://host.docker.internal:4400",
    "timeout": {"connect": 3.0, "read": 120.0},
}
EMPTY_REPLY = "这次没有得到回答，你再发一遍吧。"


class _LoguruStyle:
    """The provider logs like loguru: logger.bind(tag=...).warning(...)."""

    def bind(self, **_):
        return self

    def __getattr__(self, level):
        return getattr(logger, level)


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_provider_module(provider_path=HERE / "hermes.py", home_rules=HERMES_HOME / "mcp" / "home_rules"):
    """hermes.py with xiaozhi-server's two imports stubbed and home_rules' scene_run/ha."""
    stubs = {
        "config": types.ModuleType("config"),
        "config.logger": types.SimpleNamespace(setup_logging=lambda: _LoguruStyle()),
        "core": types.ModuleType("core"),
        "core.providers": types.ModuleType("core.providers"),
        "core.providers.llm": types.ModuleType("core.providers.llm"),
        "core.providers.llm.base": types.SimpleNamespace(LLMProviderBase=object),
        "xq_actions": _load_module("xq_actions", home_rules / "xq_actions.py"),
        "scene_run": _load_module("qq_guard_scene_run", home_rules / "scene_run.py"),
    }
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    try:
        saved["ha"] = sys.modules.get("ha")
        sys.modules["ha"] = _load_module("qq_guard_ha", home_rules / "ha.py")
        return _load_module("qq_guard_provider", provider_path)
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


def context_message(now=None):
    """The real-time facts the speaker's xiaozhi sends, for a QQ chat."""
    now = now or datetime.now()
    return {
        "role": "system",
        "content": (
            "<context>\n"
            f"- Current time: {now:%H:%M}\n"
            f"- Today's date: {now:%Y-%m-%d} 星期{WEEKDAYS[now.weekday()]}\n"
            "- Device room: 不在任何房间——这是主人在 QQ 私聊里发来的文字消息，人可能不在家；"
            "没说房间的设备请求要先问是哪个房间\n"
            "- Reply style: QQ 文字聊天，回答会显示成文字而不是念出来，简短清楚即可\n"
            "</context>"
        ),
    }


class History:
    """The last turns of each QQ chat, kept across restarts."""

    def __init__(self, path=HISTORY_FILE):
        self.path = Path(path)
        self.lock = threading.Lock()
        try:
            self.chats = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.chats = {}

    def get(self, chat_id, now=None):
        now = now or time.time()
        with self.lock:
            chat = self.chats.get(chat_id) or {}
            if now - chat.get("at", 0) > IDLE_RESET_S:
                return []
            return [dict(m) for m in chat.get("messages", [])]

    def add(self, chat_id, request, reply, now=None):
        now = now or time.time()
        with self.lock:
            messages = self.get_unlocked(chat_id, now)
            messages += [{"role": "user", "content": request}, {"role": "assistant", "content": reply}]
            self.chats[chat_id] = {"at": now, "messages": messages[-KEEP_MESSAGES:]}
            try:
                self.path.write_text(json.dumps(self.chats, ensure_ascii=False), encoding="utf-8")
            except OSError as e:
                logger.warning("[qq_guard] history not saved: %s", e)

    def get_unlocked(self, chat_id, now):
        chat = self.chats.get(chat_id) or {}
        return [] if now - chat.get("at", 0) > IDLE_RESET_S else list(chat.get("messages", []))


def handles(event):
    """A plain text DM on QQ (not a slash command, no media)."""
    source = getattr(event, "source", None)
    platform = getattr(getattr(source, "platform", None), "value", None)
    if platform != "qqbot" or getattr(source, "chat_type", None) != "dm":
        return False
    text = (getattr(event, "text", None) or "").strip()
    if not text or text.startswith("/") or getattr(event, "media_urls", None):
        return False
    message_type = getattr(getattr(event, "message_type", None), "value", "text")
    return str(message_type).lower() == "text"


class Guard:
    def __init__(self):
        self._provider = None
        self._failed_at = float("-inf")
        self.history = History()
        self.locks = {}
        self.pending = {}

    def provider(self):
        if self._provider is None and time.monotonic() - self._failed_at > 60:
            try:
                module = load_provider_module()
                config = dict(
                    PROVIDER_CONFIG,
                    api_key=os.environ.get("API_SERVER_KEY", ""),
                    ha_url=os.environ.get("HASS_URL"),
                    ha_token=os.environ.get("HASS_TOKEN"),
                )
                self._provider = module.LLMProvider(config)
                logger.info("[qq_guard] voice guard loaded for QQ chats")
            except Exception:
                self._failed_at = time.monotonic()
                logger.exception("[qq_guard] could not load the voice guard")
        return self._provider

    def answer(self, provider, chat_id, request):
        dialogue = [context_message()] + self.history.get(chat_id) + [{"role": "user", "content": request}]
        reply = "".join(part for part in provider.response(f"qq-{chat_id}", dialogue) if isinstance(part, str))
        return reply.strip()

    def route(self, chat_id, text, message_id, active):
        def listed(name):
            return str(chat_id) in {v.strip() for v in os.getenv(name, "").split(",") if v.strip()}

        modern = listed("XIAOQI_QQ_CHATS")
        legacy = listed("STUDY_QQ_CHATS")
        operation = text.startswith(("申请操作 ", "确认操作 "))
        if not modern and operation:
            return "当前私聊未绑定操作权限。", active
        if not modern and not legacy:
            return ("应用已暂停，请重新发送。" if active else None), False
        token = os.getenv("XIAOQI_TOKEN" if modern else "STUDY_TOKEN")
        if not token:
            return "应用凭据未配置，本次没有执行家庭指令。", True
        path = "/runtime/qq" if modern else "/study/qq"
        req = urllib.request.Request(
            "http://voice-gateway:8003" + path,
            data=json.dumps({"chat": str(chat_id), "text": text, "id": message_id, "active": active}).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + token},
        )
        try:
            with urllib.request.urlopen(req, timeout=16) as response:
                result = json.load(response)
                if result.get("status") == "claimed" and isinstance(result.get("reply"), str):
                    return result["reply"], bool(result.get("active"))
                if not active and not operation and result.get("status") == "unclaimed" and result.get("reply") is None:
                    return None, False
        except Exception:
            pass
        if operation:
            return "操作结果未知，请先核实，勿重复发送。", True
        return "应用服务连接失败，没有执行额外家庭指令，请先核实处理结果。", True

    def journal(self, chat, mid, *, finish=None):
        # Persist only ids and routing flags. Reserve BEFORE dispatch, never replay an unknown result.
        with closing(sqlite3.connect(self.history.path.with_suffix(".sqlite3"))) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS seen(chat,mid,at,PRIMARY KEY(chat,mid))")
            db.execute("CREATE TABLE IF NOT EXISTS routing(chat PRIMARY KEY,active)")
            if finish is not None:
                db.execute("INSERT OR REPLACE INTO routing VALUES (?,?)", (chat, finish))
                return
            db.execute("DELETE FROM seen WHERE at < ?", (time.time() - 86400,))
            if not db.execute("INSERT OR IGNORE INTO seen VALUES (?,?,?)", (chat, mid, time.time())).rowcount:
                return None
            old = db.execute("SELECT active FROM routing WHERE chat=?", (chat,)).fetchone()
            db.execute("INSERT OR REPLACE INTO routing VALUES (?,1)", (chat,))
            return bool(old and old[0])

    async def on_dispatch(self, event=None, gateway=None, **_):
        try:
            if not handles(event) or gateway is None or not gateway._is_user_authorized(event.source):
                return None
            source = event.source
            adapter = gateway._delivery_adapter_for(source)
            if adapter is None:
                return {"action": "skip"}
        except Exception:
            logger.exception("[qq_guard] check failed")
            return {"action": "skip"}
        chat_id, request = source.chat_id, event.text.strip()
        async with self.locks.setdefault(chat_id, asyncio.Lock()):
            try:
                await adapter.send_typing(chat_id)
            except Exception:
                pass
            mid = str(getattr(event, "message_id", "") or "")
            skip = {"action": "skip", "reason": "handled by qq_guard"}
            if not mid:
                try:
                    await adapter.send(chat_id, "缺少消息编号，无法安全处理，请重新发送。")
                except Exception:
                    logger.warning("[qq_guard] delivery failed")
                return skip
            key = (chat_id, mid)
            try:
                active = await asyncio.to_thread(self.journal, chat_id, mid)
                if active is None:
                    if key not in self.pending:
                        return skip
                    deadline, reply = self.pending[key]
                    if time.monotonic() >= deadline:
                        self.pending.pop(key, None)
                        return skip
                else:
                    reply, active = await asyncio.to_thread(self.route, chat_id, request, mid, active)
                    if reply is None:
                        await asyncio.to_thread(self.journal, chat_id, mid, finish=False)
                        provider = self.provider()
                        if provider is None:
                            reply = "家庭服务暂时不可用。"
                        else:
                            reply = await asyncio.to_thread(self.answer, provider, chat_id, request) or EMPTY_REPLY
                            self.history.add(chat_id, request, reply)
                    else:
                        await asyncio.to_thread(self.journal, chat_id, mid, finish=active)
            except Exception:
                logger.warning("[qq_guard] outcome unknown, suppressing replay")
                reply = "本次处理结果未知，请先核实。"
            if len(self.pending) >= 128:
                self.pending.pop(next(iter(self.pending)))
            self.pending.setdefault(key, (time.monotonic() + 60, reply))
            try:
                result = await adapter.send(chat_id, reply, reply_to=event.message_id)
                if getattr(result, "success", True):
                    self.pending.pop(key, None)
            except Exception:
                logger.warning("[qq_guard] delivery failed")
            return skip


def register(ctx):
    ctx.register_hook("pre_gateway_dispatch", Guard().on_dispatch)
