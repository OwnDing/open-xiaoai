import asyncio
import json
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from gateway.apps.catalog import build
from gateway.runtime import Turn
from gateway.runtime_http import routes


class Extension(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = {
            "arithmetic": {
                "enabled": True,
                "devices": ["desk"],
                "chats": ["one"],
                "grants": ["storage.private"],
                "options": {"db": tmp.name + "/test.db"},
            }
        }
        self.enterContext(
            patch.dict("os.environ", {"XIAOQI_APPS": json.dumps(self.settings)})
        )
        self.enterContext(patch("random.sample", return_value=[5, 3]))
        self.runtime = build(None)
        self.addAsyncCleanup(self.runtime.close)

    async def test_three_rounds_and_recovery(self):
        async def ask(text):
            return await self.runtime.dispatch(Turn("s", text, device="desk"))

        self.assertFalse(
            (await self.runtime.dispatch(Turn("x", "开始口算", device="hall"))).active
        )
        initial = await ask("开始数学口算")
        self.assertEqual(initial.card, "5 + 3 = ?")
        self.assertEqual(initial.profile.silence_ms, 750)
        self.assertIn("第1题", (await ask("开灯")).text)
        await ask("提示")
        await ask("八")
        self.assertFalse((await ask("退出口算，播放音乐")).active)
        self.assertIsNone(await ask("播放音乐"))
        await self.runtime.close()
        self.runtime = build(None)
        self.addAsyncCleanup(self.runtime.close)
        self.assertIn("第2题", (await ask("继续口算")).text)
        await ask("二")
        self.assertIn("独立答对2题", (await ask("8")).text)
        self.assertFalse(self.runtime.sessions)

    async def test_paired_dm_duplicate_and_reset(self):
        app = web.Application()
        routes(app, self.runtime, "secret", {"one"})
        async with TestClient(TestServer(app)) as client:

            async def ask(mid, text, active=False):
                response = await client.post(
                    "/runtime/qq",
                    headers={"Authorization": "Bearer secret"},
                    json={"chat": "one", "text": text, "id": mid, "active": active},
                )
                return await response.json()

            self.assertEqual((await ask(0, "开灯"))["status"], "unclaimed")
            await ask("a", "开始口算")
            replies = await asyncio.gather(ask("b", "8"), ask("b", "8"))
            self.assertEqual(replies[0], replies[1])
            self.assertIn("第2题", replies[0]["reply"])
            await self.runtime.disconnect("qq:one")
            self.assertIn("重置", (await ask("c", "开灯", True))["reply"])

    async def test_malformed_number_does_not_advance(self):
        async def ask(text):
            return await self.runtime.dispatch(Turn("s", text, device="desk"))

        await ask("开始口算")
        for text in ("-8", "0.8", "1+1", "8/2"):
            self.assertIn("第1题", (await ask(text)).text)
        self.assertIn("答对", (await ask("答案是八。")).text)

    async def test_disable_unrelated_app_does_not_lose_receipts(self):
        async def ask(text, mid):
            return await self.runtime.dispatch(Turn("qq:one", text, "qq", "one", mid))

        await ask("开始口算", "a")
        answer = await ask("八", "b")
        await self.runtime.disable("english")
        self.assertEqual(await ask("八", "b"), answer)
        self.assertIn("第3题", (await ask("二", "c")).text)
