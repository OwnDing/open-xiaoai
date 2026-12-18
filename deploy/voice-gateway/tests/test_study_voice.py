import asyncio
import os
import unittest
from contextlib import aclosing
from unittest.mock import patch

from gateway.apps.catalog import build
from gateway.multilingual import segments, stream_parts
from gateway.runtime import Turn
from gateway.study.service import Service
from gateway.study.spoken import same_sounds
from gateway.tts import DeviceTTSPipeline


class Practice(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.study = Service(
            ":memory:", {"demo": {"devices": ["desk"], "qq": ["chat"]}}
        )
        self.addAsyncCleanup(self.study.close)
        self.runtime = build(self.study, {})
        self.addAsyncCleanup(self.runtime.close)

    async def ask(self, text):
        return await self.runtime.dispatch(Turn("session", text, device="desk"))

    def results(self):
        return [
            row[0]
            for row in self.study.engine.store.db.execute(
                "select result from attempts order by rowid"
            )
        ]

    async def test_english_voice_only_whole_tokens(self):
        await self.ask("学英语")
        await self.ask("遇见")
        self.assertIn("Nice to meet you", (await self.ask("Meat!")).text)
        self.assertIn("说对了", (await self.ask("Nice too meat you.")).text)
        self.assertIn("说对了", (await self.ask("Nice to sea you again.")).text)
        self.assertEqual(self.results(), ["correct", "correct", "repeat", "correct"])
        for wrong in ("met", "meats", "meet me", "meatball", "meat 打开电视"):
            self.assertFalse(same_sounds(wrong, "meet"))
        self.assertFalse(same_sounds("Take Line Three", "Take Line Two"))

    async def test_typed_spelling_still_matters(self):
        await self.study.qq_turn("qq", "chat", "学英语")
        await self.study.qq_turn("qq", "chat", "遇见")
        await self.study.qq_turn("qq", "chat", "meat")
        self.assertEqual(self.results(), ["correct", "partial"])

    async def test_retry_slow_model_skip_and_resume(self):
        await self.ask("学英语")
        await self.ask("遇见")
        self.assertIn("再试", (await self.ask("met")).text)
        await self.ask("再说一遍")
        model = await self.ask("mit")
        self.assertIn("meet", model.text)
        self.assertLess(model.profile.rate, 0)
        next_question = await self.ask("mid")
        self.assertIn("先跳过", next_question.text)
        self.assertEqual(next_question.profile.rate, 0)
        self.assertEqual(self.results(), ["correct", "uncertain", "hint", "skipped"])
        await self.ask("退出学习")
        self.assertIn("Nice to meet", (await self.ask("继续学习")).text)
        self.assertIn("再试", (await self.ask("hello")).text)

    async def test_drill_recovers_and_resets(self):
        await self.ask("背单词")
        await self.ask("met")
        self.assertIn("meet", (await self.ask("mit")).text)
        self.assertIn("来自", (await self.ask("meat")).text)
        self.assertEqual(self.results(), ["hinted"])
        for _ in range(3):
            result = await self.ask("test")
        self.assertIn("咖啡", result.text)
        self.assertEqual(self.results(), ["hinted", "skipped"])

    async def test_retry_does_not_reward_prompted_attempt(self):
        await self.ask("学英语")
        await self.ask("遇见")
        await self.ask("met")
        await self.ask("met")
        await self.ask("meat")
        self.assertEqual(self.results()[-1], "hinted")

    async def test_only_opted_in_devices_warm_up(self):
        app = self.runtime.entries["english"].app
        with patch.dict(os.environ, STUDY_XIAOMI_AUDIO="1"):
            self.assertIsNone(app.warm_profile("other"))
            self.assertEqual(app.warm_profile("desk").audio_mode, "server_audio")
        with patch.dict(os.environ, STUDY_XIAOMI_AUDIO="0"):
            self.assertIsNone(app.warm_profile("desk"))


class Bilingual(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_order_no_duplicate_stream(self):
        ready = asyncio.Event()

        class Voice:
            async def stream_pcm(self, text, abort):
                if text.startswith("听"):
                    await asyncio.wait_for(ready.wait(), 1)
                else:
                    ready.set()
                yield text.encode()

        voices = [Voice(), Voice()]

        async def select(seg):
            return voices[int(seg.startswith("Take"))]

        pieces = [
            pcm.decode()
            async for _, pcm in stream_parts(
                "听一听。跟我读，Take Line 2. 再来。", select, asyncio.Event()
            )
        ]
        self.assertEqual(pieces, ["听一听。跟我读，", "Take Line two.", "再来。"])
        self.assertEqual(
            list(segments("遇见。meet。跟读。")), ["遇见。", "meet", "。跟读。"]
        )

    async def test_cancel_stops_lookahead(self):
        closed = asyncio.Event()
        started = asyncio.Event()

        class Voice:
            async def stream_pcm(self, text, abort):
                if text == "meet":
                    try:
                        started.set()
                        await asyncio.Event().wait()
                    finally:
                        closed.set()
                else:
                    await started.wait()
                    yield b"first"

        async def select(seg):
            return Voice()

        async with aclosing(
            stream_parts("遇见。meet", select, asyncio.Event())
        ) as stream:
            self.assertEqual((await asyncio.wait_for(anext(stream), 1))[1], b"first")
        self.assertTrue(closed.is_set())

    async def test_rate_change_preserves_connection(self):
        pipe = DeviceTTSPipeline({"type": "edge_stream", "voice": "en-US-JennyNeural"})
        self.addAsyncCleanup(pipe.close)
        primary = pipe.primary
        for rate in (-15, 0):
            pipe.set_activity_rate(rate)
            self.assertIs(pipe.primary, primary)
            self.assertEqual(primary._tts_config.rate, f"{rate:+d}%")


class Terminal(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import AsyncMock
        from gateway.session import DeviceSession, SessionRegistry
        from gateway.config import GatewayConfig

        self.enterContext(
            patch.dict(
                os.environ,
                STUDY_XIAOMI_AUDIO="1",
                XIAOZHI_TTS_OUTPUT_MODE="native_xiaomi",
            )
        )
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.service = Service(":memory:", {"demo": {"devices": ["desk"]}})
        self.addAsyncCleanup(self.service.close)
        self.runtime = build(
            self.service,
            {
                "arithmetic": {
                    "enabled": True,
                    "devices": ["desk"],
                    "grants": ["storage.private"],
                    "options": {"db": tmp + "/math.db"},
                }
            },
        )
        self.addAsyncCleanup(self.runtime.close)
        self.ws = AsyncMock()
        self.device = DeviceSession(
            self.ws,
            GatewayConfig({}, base_dir=Path(tmp)),
            None,
            None,
            None,
            None,
            SessionRegistry(),
            "desk",
            "test",
            self.runtime,
        )

    async def say(self, text):
        import json

        self.ws.reset_mock()
        await self.device._run_text_turn(text)
        packets = [c.args[0] for c in self.ws.send.await_args_list]
        return [json.loads(p) for p in packets if isinstance(p, str)], [
            p for p in packets if isinstance(p, bytes)
        ]

    async def test_tts_only_in_english(self):
        used = []
        warm = []

        class Pipe:
            def __init__(self, cfg):
                self.name = cfg["voice"]

            async def warm_up(self):
                warm.append(self.name)

            async def stream_pcm(self, text, abort):
                used.append((self.name, text))
                yield b"\0" * 2880

        with patch("gateway.session.DeviceTTSPipeline", Pipe):
            await self.device._prepare_voices(None)
            self.assertCountEqual(warm, ["en-US-JennyNeural", "zh-CN-XiaoxiaoNeural"])
            self.assertFalse(used)
            events, packets = await self.say("学英语")
            self.assertTrue(packets)
            self.assertIn("server_audio", [e.get("output") for e in events])
            self.assertEqual(
                [v for v, _ in used],
                ["zh-CN-XiaoxiaoNeural", "en-US-JennyNeural", "zh-CN-XiaoxiaoNeural"],
            )
            self.assertIn("meet", used[1][1])
            await self.say("退出学习")
            used.clear()
            events, packets = await self.say("开始口算")
            self.assertFalse(used or packets)
            self.assertNotIn("server_audio", [e.get("output") for e in events])

    async def test_timeout_uses_one_native_reply_before_any_audio(self):
        class Stall:
            def __init__(self, cfg):
                pass

            async def stream_pcm(self, text, abort):
                await asyncio.Event().wait()
                yield b""

        with (
            patch("gateway.session.DeviceTTSPipeline", Stall),
            patch("gateway.multilingual.AUDIO_WAIT", 0.03),
        ):
            events, packets = await asyncio.wait_for(self.say("学英语"), 1)
            self.assertFalse(packets)
            self.assertEqual(
                [e["state"] for e in events if e["type"] == "tts"],
                ["start", "sentence_start", "stop"],
            )
            self.assertNotIn("server_audio", [e.get("output") for e in events])
            self.assertIn("meet", "".join(e.get("text", "") for e in events))
            self.assertIn(self.device.session_id, self.runtime.sessions)
