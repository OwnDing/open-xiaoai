import asyncio
import unittest
from unittest.mock import AsyncMock

from gateway.apps.catalog import build
from gateway.runtime import Manifest, Reply, Turn
from gateway.study.service import Service


class Routing(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.service = Service(":memory:", {"student": {"devices": ["a"]}})
        self.runtime = build(self.service)
        self.addAsyncCleanup(self.service.close)
        self.addAsyncCleanup(self.runtime.close)

    async def ask(self, text, key="mic"):
        return await self.runtime.dispatch(Turn(key, text, device="a"))

    async def test_compound_exit_and_reconnect(self):
        self.assertTrue((await self.ask("开始英语学习")).active)
        self.assertIsNone(await self.ask("关灯", "hall"))
        self.assertTrue((await self.ask("我回来了")).active)
        self.assertFalse((await self.ask("退出学习，关灯")).active)
        self.assertFalse(self.service.cards)
        self.assertIsNone(await self.ask("关灯"))
        await self.ask("继续学英语")
        await self.runtime.disconnect("mic")
        self.assertFalse(self.service.bindings)
        self.assertIsNone(await self.ask("开灯", "mic2"))

    async def test_registration_and_disabled(self):
        with self.assertRaises(ValueError):
            self.runtime.register(Manifest("dup", ("开始英语学习！",)), object)
        for name, kwargs in (
            ("api", dict(api=2)),
            ("db", dict(requires=("db",))),
            ("broken", {}),
        ):
            self.runtime.register(Manifest(name, (name,), **kwargs), lambda: 1 / 0)
            self.assertFalse((await self.ask(name)).active)
        await self.ask("开始学习")
        await self.runtime.disable("english")
        self.assertFalse(self.service.bindings)
        self.assertFalse((await self.ask("我回来了用英语怎么说")).active)
        self.assertIsNone(await self.ask("我回来了"))

    async def test_stale_timer_and_expiry(self):
        app = AsyncMock()
        app.handle.return_value = Reply("ok", True)
        self.runtime.register(Manifest("a", ("启动",), idle=0.04), lambda: app)
        await self.ask("启动")
        old = self.runtime.sessions["mic"]
        timer = old.timer
        await self.ask("下一题")
        await self.runtime._expire("mic", old, timer)
        app.close.assert_not_called()
        await asyncio.sleep(0.08)
        app.close.assert_awaited_once_with("mic", "expired")

    async def test_cancelled_start_keeps_exclusive_claim(self):
        entered = asyncio.Event()

        async def block(*args):
            entered.set()
            await asyncio.Event().wait()

        self.service.voice = block
        task = asyncio.create_task(self.ask("开始英语学习"))
        await entered.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertIn("mic", self.runtime.sessions)
        self.assertFalse((await self.ask("退出应用，播放音乐")).active)
        self.assertIsNone(await self.ask("播放音乐"))

    async def test_deadline_and_dynamic_collision(self):
        app = AsyncMock()
        app.handle.side_effect = lambda *_: Reply("test", True)
        self.runtime.register(
            Manifest("other", ("其他",)),
            lambda: app,
            match=lambda t: t == "开始英语学习",
        )
        self.assertIn("明确", (await self.ask("开始英语学习")).text)
        self.assertFalse(self.runtime.sessions)
        result = await self.runtime.dispatch(Turn("mic", "其他", deadline=0))
        self.assertIn("重试", result.text)
        self.assertTrue((await self.ask("开灯")).active)

    async def test_failing_shutdown_does_not_block_other_plugins(self):
        app = AsyncMock()
        app.handle.return_value = Reply("ok", True)
        app.shutdown.side_effect = RuntimeError()
        self.runtime.register(Manifest("example", ("测试应用",)), lambda: app)
        await self.ask("测试应用")
        await self.runtime.disable("example")
        app.shutdown.assert_awaited_once()
        app.close.assert_awaited_once_with("mic", "disabled")
        self.assertFalse((await self.ask("测试应用")).active)
        self.assertTrue((await self.ask("开始英语学习")).active)

    async def test_event_listener_failure_keeps_reply(self):
        app = AsyncMock()
        app.handle.return_value = Reply("done", events=(("done", {}),))
        self.runtime.register(Manifest("a", ("小测试",), emits=("done",)), lambda: app)
        self.runtime.emit = lambda *_: 1 / 0
        self.assertEqual((await self.ask("小测试")).text, "done")
        self.assertIsNone(await self.ask("开灯"))
