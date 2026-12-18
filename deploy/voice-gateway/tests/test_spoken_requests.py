import tempfile
import unittest
from pathlib import Path

from gateway.apps.catalog import build
from gateway.runtime import Turn
from gateway.study.engine import Tutor
from gateway.study.service import Service
from gateway.text import speech_text


class SpokenRequests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.study = Service(":memory:", {"demo": {"devices": ["desk"]}})
        self.study.engine.tutor = Tutor()
        self.addAsyncCleanup(self.study.close)
        self.runtime = build(
            self.study,
            {
                "arithmetic": {
                    "enabled": True,
                    "devices": ["desk"],
                    "grants": ["storage.private"],
                    "options": {"db": str(Path(tmp.name) / "math.sqlite3")},
                }
            },
        )
        self.addAsyncCleanup(self.runtime.close)

    async def ask(self, text):
        return await self.runtime.dispatch(Turn("demo", text, device="desk"))

    async def test_spoken_session(self):
        self.assertIn("meet", (await self.ask("好的，我们现在来开始学习英语。")).text)
        self.assertIn("地铁", (await self.ask("练口语对话。")).text)
        self.assertIn("Which line", (await self.ask("我想练坐地铁。")).text)
        self.assertIn("Go to Line Two", (await self.ask("Go to line 2.")).text)
        self.assertIn("Take Line Two", (await self.ask("Take line three")).text)
        self.assertIn("先跳过", (await self.ask("T line, to.")).text)
        for text in ("打开电视", "Take line two, turn off the lights"):
            self.assertIn("Which line", (await self.ask("练口语对话，坐地铁")).text)
            self.assertIn("Take Line Two", (await self.ask(text)).text)
        self.assertIn("对了", (await self.ask("Take line, too.")).text)
        self.assertIn("对了", (await self.ask("Which line should I take?")).text)
        self.assertFalse((await self.ask("Thanks.")).active)
        self.assertIn("meet", (await self.ask("继续英语学习")).text)
        self.assertFalse((await self.ask("好了好了，退出学习，我不想学了。")).active)
        self.assertIn("第1题", (await self.ask("我们现在来练习口算。")).text)
        self.assertFalse((await self.ask("那我们暂停口算吧")).active)
        self.assertIsNone(await self.ask("今天天气怎么样"))

    async def test_english_numerals(self):
        for n in ["2", "Two", "to", "too"]:
            self.assertIn("Which line", (await self.ask("练口语对话，坐地铁")).text)
            self.assertIn("对了", (await self.ask("Take Line " + n)).text)
            await self.ask("退出学习")
        self.assertIn(
            "What would you like", (await self.ask("开始口语对练，点咖啡")).text
        )
        self.assertIn("外带", (await self.ask("A coffee, please.")).text)

    async def test_normal_conversation_does_not_start_exercises(self):
        for text in (
            "今天不练习口算",
            "先别开始学习英语",
            "小七，播放英语歌",
            "明天提醒我开始口算",
            "帮我查地铁线路",
            "我不想练口语对话",
            "英语口语怎么提高？",
        ):
            self.assertIsNone(await self.ask(text), text)

    def test_spoken_labels(self):
        self.assertEqual(
            speech_text("Go to Line 2. 坐2号线。Take line 12 to Gate 21."),
            "Go to Line two. 坐2号线。Take line twelve to Gate twenty one.",
        )
        for text in (
            "频道2，音量22",
            "Room 2.5",
            "online 2",
            "Line 02",
            "2号线",
            "Line 2A",
            "Bus 2:30",
        ):
            self.assertEqual(speech_text(text), text)
