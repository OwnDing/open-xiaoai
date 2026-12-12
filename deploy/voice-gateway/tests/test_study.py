import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway.study.engine import Engine, Tutor, intent
from gateway.study.service import Service
from gateway.study.store import schedule
from gateway.text import SentenceSplitter


class Learning(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "learn.db"
        self.engine = Engine(self.path, Tutor())
        self.addCleanup(lambda: self.engine.close())

    async def step(self, text, key="a", child=True):
        return await self.engine.handle(key, text, "孩子" if child else "家长", child)

    async def test_resume_hint_and_stale_device(self):
        self.assertIn("apple", (await self.step("开始今天的英语学习")).text)
        await self.step("开始学习", "b")
        await self.step("苹果")
        self.assertIn("另一端", (await self.step("苹果", "b")).text)
        await self.step("爱跑")
        await self.step("提示")
        self.engine.close()
        self.engine = Engine(self.path, Tutor())
        self.assertIn("苹果", (await self.step("继续英语学习")).text)
        await self.step("apple")
        await self.step("I like apples.")
        reply = await self.step("I like bananas.")
        self.assertFalse(reply.active)
        for evidence in (
            "独立答对2次",
            "提示后完成1次",
            "跟读1次",
            "识别待确认1次",
            "累计学完1课",
        ):
            self.assertIn(evidence, reply.text)
        self.assertIn("meet", (await self.step("开始学习", child=False)).text)

    async def test_full_courses_and_reviews(self):
        for child in (False, True):
            for offset in range(14):
                with patch(
                    "gateway.study.store.today",
                    return_value=date(2026, 1, 1) + timedelta(days=offset),
                ):
                    turn = await self.step("开始学习", child=child)
                    attempts = 0
                    while turn.active:
                        attempts += 1
                        self.assertLessEqual(attempts, 12)
                        turn = await self.step(
                            self.engine.sessions["a"].target, child=child
                        )
                    self.assertIn(f"累计学完{offset + 1}课", turn.text)

    async def test_uncertain_does_not_schedule(self):
        await self.step("学英语")
        await self.step("没听清")
        self.assertEqual(
            self.engine.store.db.execute("SELECT COUNT(*) FROM progress").fetchone()[0],
            0,
        )
        await self.step("跳过")
        self.assertEqual(
            self.engine.store.db.execute("SELECT repetitions FROM progress").fetchone()[
                0
            ],
            0,
        )
        self.assertEqual(schedule(1, 1, 2.5, 5)[:2], (2, 6))

    async def test_role_and_exit(self):
        self.engine.tutor.reply = AsyncMock(return_value="What would you like?")
        await self.step("开始口语对练，点餐")
        await self.step("慢一点")
        for i in range(20):
            turn = await self.step("Goodbye" if i % 2 else "Turn off the lights.")
            self.assertEqual(turn.text, "What would you like?")
        self.assertEqual(self.engine.tutor.reply.await_count, 21)
        self.assertIn("互动20轮", (await self.step("退出学习")).text)
        self.assertFalse(self.engine.route("a", "关灯"))

    def test_split_and_route(self):
        for phrase in (
            "英语怎么说打开电视",
            "把客厅灯关了用英语怎么说",
            "开始学习",
            "我要学英语",
            "开始今天的英语学习",
        ):
            self.assertTrue(intent(phrase), phrase)
        self.assertFalse(intent("打开电视"))
        splitter = SentenceSplitter()
        out = []
        for c in "Mr. Green is here. I like apples. She likes oranges.":
            out += splitter.feed(c)
        self.assertEqual(
            out + splitter.flush(),
            ["Mr. Green is here.", "I like apples.", "She likes oranges."],
        )
        self.assertEqual(
            SentenceSplitter(max_chars=8).feed("Go to the supermarket."),
            ["Go to the", "supermarket."],
        )


class Channels(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.service = Service(
            ":memory:",
            {
                "妈妈": {"devices": ["mic"], "qq": ["m"]},
                "孩子": {"child": True, "devices": ["mic"], "qq": ["c", "m"]},
            },
            "secret",
            "board",
        )
        self.addCleanup(self.service.engine.close)
        app = web.Application()
        self.service.routes(app)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_binding_board_and_import(self):
        req = {"chat": "c", "text": "导入词表\ndog 狗"}
        self.assertEqual((await self.client.post("/study/qq", json=req)).status, 401)
        headers = {"Authorization": "Bearer secret"}
        self.assertIn(
            "已导入",
            (
                await (
                    await self.client.post("/study/qq", json=req, headers=headers)
                ).json()
            )["reply"],
        )
        self.assertIn("谁", (await self.service.voice("a", "mic", "开始学习")).text)
        self.assertIn("狗", (await self.service.voice("a", "mic", "我是孩子")).text)
        self.assertEqual(
            (await self.client.get("/study/card?device=mic", headers=headers)).status,
            401,
        )
        card = await self.client.get(
            "/study/card?device=mic", headers={"Authorization": "Bearer board"}
        )
        self.assertIn("狗", (await card.json())["card"])
        self.assertIn("meet", (await self.service.voice("a", "mic", "我是妈妈")).text)
        req["text"] = "查看学习报告 妈妈"
        self.assertEqual(
            (await self.client.post("/study/qq", json=req, headers=headers)).status, 403
        )

    async def test_reports_are_opt_in(self):
        service = self.service
        service.profiles["孩子"]["notify_home"] = True
        service.notify = AsyncMock()
        with patch.dict("os.environ", {"STUDY_WEBHOOK_SECRET": "test"}):
            await service.voice("a", "mic", "开始英语学习", "孩子")
            await service.voice("a", "mic", "退出学习")
            await service.voice("a", "mic", "开始英语学习", "妈妈")
            await service.voice("a", "mic", "退出学习")
            await service.close()
        service.notify.assert_awaited_once()
        self.assertIn("孩子", service.notify.await_args.args[0])

    async def test_home_token_only_reads_opted_in_report(self):
        service = self.service
        service.report_token = "other"
        app = web.Application()
        service.routes(app)
        async with TestClient(TestServer(app)) as client:
            headers = {"Authorization": "Bearer other"}
            path = "/study/report?person=妈妈"
            self.assertEqual((await client.get(path, headers=headers)).status, 403)
            service.profiles["妈妈"]["share_home"] = True
            self.assertEqual((await client.get(path, headers=headers)).status, 200)
            self.assertEqual(
                (await client.post("/study/qq", headers=headers)).status, 401
            )

    async def test_role_keeps_topic_when_selecting_person(self):
        self.service.engine.tutor.reply = AsyncMock(return_value="Welcome!")
        await self.service.voice("a", "mic", "开始口语对练，酒店入住")
        result = await self.service.voice("a", "mic", "我是妈妈")
        self.assertEqual(result.text, "Welcome!")
        self.assertEqual(self.service.engine.sessions["a"].topic, "酒店入住")

    async def test_model_contract_and_failed_connection(self):
        async def completion(request):
            data = await request.json()
            self.assertNotIn("tools", data)
            self.assertEqual(data["messages"][0]["role"], "system")
            return web.json_response({"choices": [{"message": {"content": "Hello!"}}]})

        app = web.Application()
        app.router.add_post("/completions", completion)
        async with TestServer(app) as server:
            tutor = Tutor(str(server.make_url("/completions")), "", "local")
            self.assertEqual(await tutor.reply("test", []), "Hello!")
        self.assertIsNone(await tutor.reply("test", []))


class Drills(unittest.IsolatedAsyncioTestCase):
    async def test_extra_practice_preserves_daily_checkpoint(self):
        e = Engine(":memory:", Tutor())
        self.addCleanup(e.close)

        async def ask(text):
            return await e.handle("voice", text, "小明", True)

        await ask("我要学英语")
        await ask("苹果")
        self.assertIn("I like apples", (await ask("练英语听力")).text)
        await ask("我喜欢苹果")
        await ask("我看见一只猫")
        self.assertFalse((await ask("它是红色的")).active)
        self.assertIn("苹果", (await ask("继续学习")).text)
        await ask("背单词")
        await ask("apple")
        await ask("cat")
        self.assertFalse((await ask("red")).active)
