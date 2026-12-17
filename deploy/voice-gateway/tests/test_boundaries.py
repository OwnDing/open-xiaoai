import asyncio
import threading
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from gateway.apps.catalog import build
from gateway.llm import LLMBridge
from gateway.runtime import Reply
from gateway.runtime_http import configure
from gateway.study.service import Service


class Boundaries(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        service = Service(":memory:", {"A": {"qq": ["old"]}}, "study")
        self.addAsyncCleanup(service.close)
        self.runtime = build(service)
        self.addAsyncCleanup(self.runtime.close)
        self.runtime.query = AsyncMock(return_value=Reply("private"))

    async def start(self, token):
        app = web.Application()
        with patch.dict(
            "os.environ", {"XIAOQI_TOKEN": token, "XIAOQI_QQ_CHATS": "new"}
        ):
            configure(app, self.runtime, self.runtime.entries["english"].app.service)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def post(self, token, chat, text="通勤", path="/runtime/qq"):
        return await self.client.post(
            path,
            json={"id": "a", "chat": chat, "text": text},
            headers={"Authorization": "Bearer " + token},
        )

    async def test_legacy_token_cannot_inherit_new_list_or_private_query(self):
        await self.start("")
        self.assertIn((await self.post("study", "new")).status, (401, 403))
        self.assertNotEqual(
            (await (await self.post("study", "old")).json())["reply"], "private"
        )
        self.runtime.query.assert_not_awaited()

    async def test_reusing_study_secret_never_promotes_it(self):
        await self.start("study")
        self.assertEqual((await self.post("study", "new")).status, 403)
        self.runtime.query.assert_not_awaited()

    async def test_two_independent_tokens(self):
        await self.start("modern")
        self.assertIn(
            (await self.post("modern", "new", "申请操作 调温", "/study/qq")).status,
            (401, 403),
        )
        self.assertIn((await self.post("modern", "old")).status, (401, 403))
        self.assertIn((await self.post("study", "new")).status, (401, 403))
        self.assertEqual(
            (await self.post("study", "old", "开始英语学习", "/study/qq")).status, 200
        )
        self.assertEqual(
            (await (await self.post("modern", "new")).json())["reply"], "private"
        )

    async def test_worker_observes_abort_before_first_chunk(self):
        started, release, finished = (
            threading.Event(),
            threading.Event(),
            threading.Event(),
        )
        writes = []

        class Provider:
            supports_cancellation = True

            def response(self, sid, messages, cancelled=lambda: False):
                started.set()
                release.wait(2)
                if not cancelled():
                    writes.append(sid)
                finished.set()
                yield "done"

        abort = asyncio.Event()
        stream = LLMBridge(Provider()).stream_reply("s", [], abort)
        task = asyncio.create_task(anext(stream, None))
        self.assertTrue(await asyncio.to_thread(started.wait, 1))
        abort.set()
        self.assertIsNone(await task)
        release.set()
        self.assertTrue(await asyncio.to_thread(finished.wait, 1))
        self.assertFalse(writes)
