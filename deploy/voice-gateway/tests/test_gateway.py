"""Unit and WebSocket protocol integration tests for voice-gateway."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import websockets

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.config import GatewayConfig
from gateway.health import sanitize
from gateway.llm import LLMBridge
from gateway.main import VoiceGatewayApp
from gateway.text import SentenceSplitter, clean_markdown
from gateway.tts import DeviceTTSPipeline, SilenceTrimmer


class FakeASR:
    def __init__(self, transcript: str = "客厅灯开着吗？"):
        self.transcript = transcript
        self.model_path = Path("fake.onnx")
        self.utterances = 0
        self.total_infer_s = 0.0
        self.calls: list[tuple[int, int]] = []

    async def transcribe_pcm16(self, pcm: bytes, sample_rate: int = 16000) -> tuple[str, float]:
        self.utterances += 1
        self.calls.append((len(pcm), sample_rate))
        return self.transcript, 0.05


class FakeLLMProvider:
    def __init__(self, chunks_fn=None):
        self.chunks_fn = chunks_fn or (lambda sid, dialogue: ["客厅灯", "现在是开着的。", "需要我帮您关掉吗？"])
        self.calls: list[tuple[str, list[dict]]] = []

    def response(self, session_id: str, dialogue: list[dict], **_kwargs):
        self.calls.append((session_id, dialogue))
        for item in self.chunks_fn(session_id, dialogue):
            yield item


class FakePCMBackend:
    def __init__(self, fail: bool = False, tag: str = "fake"):
        self.fail = fail
        self.tag = tag
        self.texts: list[str] = []

    async def stream_pcm(self, text: str, abort_event: asyncio.Event):
        self.texts.append(text)
        if self.fail:
            raise RuntimeError(f"{self.tag} failed")
        # 180 ms of 24 kHz sine wave (3 full 60 ms Opus frames).
        t = np.arange(24000 * 180 // 1000, dtype=np.float32) / 24000.0
        pcm = (np.sin(2 * np.pi * 440.0 * t) * 8000.0).astype("<i2").tobytes()
        if not abort_event.is_set():
            yield pcm

    async def close(self) -> None:
        return


class TestTextAndConfig(unittest.TestCase):
    def test_clean_markdown_strips_markup_and_emoji(self):
        cleaned = clean_markdown("**你好**，`客厅灯` 已打开 😊 [详情](https://example.com)")
        self.assertEqual(cleaned, "你好，客厅灯 已打开 详情")

    def test_sentence_splitter_fast_first_cut_and_decimal_protection(self):
        sp = SentenceSplitter()
        out = []
        for token in ["空调", "现在", "是26", ".5度，", "室外", "天气很好。", "记得添衣"]:
            out.extend(sp.feed(token))
        out.extend(sp.flush())
        self.assertEqual(out, ["空调现在是26.5度，", "室外天气很好。", "记得添衣"])

    def test_sentence_splitter_time_protection(self):
        sp = SentenceSplitter()
        out = sp.feed("现在是11:30，准备出发。") + sp.flush()
        self.assertEqual(out, ["现在是11:30，", "准备出发。"])

    def test_config_reads_xiaozhi_format(self):
        raw = {
            "selected_module": {"ASR": "SherpaASR", "LLM": "HermesAgentLLM", "TTS": "SherpaOnnxTTS"},
            "ASR": {"SherpaASR": {"type": "sherpa_onnx_local", "model_dir": "models/sherpa-onnx-sense-voice"}},
            "TTS": {"EdgeStreamTTS": {"type": "edge_stream", "voice": "zh-CN-XiaoxiaoNeural"}},
            "voice_devices": {
                "02:76:74:00:00:01": {
                    "output": "server_audio",
                    "tts": "EdgeStreamTTS",
                    "room": "书房",
                    "reply_style": "sentence",
                    "send_interval_ms": 50,
                },
                "02:76:74:00:00:02": {
                    "output": "server_audio",
                    "tts": "EdgeTTS",
                    "room": "卧室",
                },
            },
        }
        cfg = GatewayConfig(raw, base_dir=Path("/tmp/gw"))
        self.assertFalse(cfg.wants_server_audio("aa:bb:cc:dd:ee:ff"))
        self.assertTrue(cfg.wants_server_audio("02:76:74:00:00:01"))
        p1 = cfg.device_profile("02:76:74:00:00:01")
        self.assertEqual(p1.tts_name, "EdgeStreamTTS")
        self.assertEqual(p1.room, "书房")
        self.assertEqual(p1.send_interval_ms, 50)
        p2 = cfg.device_profile("02:76:74:00:00:02")
        self.assertEqual(p2.tts_name, "EdgeTTS")
        self.assertEqual(p2.tts_config["type"], "edge")

    def test_silence_trimmer_keeps_speech_and_trims_edges(self):
        trimmer = SilenceTrimmer(sample_rate=24000)
        silence = b"\x00\x00" * 12000  # 500 ms silence
        loud = np.full(2400, 4000, dtype="<i2").tobytes()  # 100 ms loud
        out = trimmer.push(silence) + trimmer.push(loud) + trimmer.push(silence) + trimmer.finish()
        # 30 ms lead + 100 ms loud + 250 ms tail = 380 ms (9120 samples = 18240 bytes)
        self.assertEqual(len(out), (720 + 2400 + 6000) * 2)

    def test_health_sanitize_allowlist(self):
        clean = sanitize(
            {"schema": 1, "rms": 120.5, "secret_token": "drop-me", "window": {"wake_hits": 2, "bad": 9}}
        )
        self.assertEqual(clean, {"schema": 1, "rms": 120.5, "window": {"wake_hits": 2}})


class TestTTSFallback(unittest.IsolatedAsyncioTestCase):
    async def test_edge_failure_falls_back_to_sherpa(self):
        pipe = DeviceTTSPipeline(
            {"type": "edge_stream", "voice": "zh-CN-XiaoxiaoNeural"},
            {"type": "index_stream", "api_url": "http://sherpa-tts:11996/tts"},
        )
        pipe.primary = FakePCMBackend(fail=True, tag="edge_stream")
        pipe._edge_fallback = FakePCMBackend(fail=True, tag="edge")
        pipe._sherpa_fallback = FakePCMBackend(fail=False, tag="sherpa")

        chunks = []
        async for pcm in pipe.stream_pcm("测试回退", asyncio.Event()):
            chunks.append(pcm)
        self.assertTrue(chunks)
        self.assertEqual(pipe._sherpa_fallback.texts, ["测试回退"])


class TestProtocolE2E(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        raw = {
            "selected_module": {"ASR": "SherpaASR", "LLM": "HermesAgentLLM", "TTS": "SherpaOnnxTTS"},
            "voice_devices": {
                "02:76:74:00:00:01": {
                    "output": "server_audio",
                    "tts": "SherpaOnnxTTS",
                    "room": "书房",
                    "reply_style": "sentence",
                    "send_interval_ms": 10,
                }
            },
        }
        self.config = GatewayConfig(raw, base_dir=Path(self._tmp.name))
        self.config.health_log_path = Path(self._tmp.name) / "audio-health.jsonl"
        self.asr = FakeASR("把灯打开")
        self.llm_provider = FakeLLMProvider()
        self.app = VoiceGatewayApp(self.config, asr=self.asr, llm=LLMBridge(self.llm_provider))

        # Patch DeviceTTSPipeline so server_audio tests run without network/sidecar.
        self._tts_patch = patch("gateway.session.DeviceTTSPipeline", self._fake_tts_pipeline)
        self._tts_patch.start()

        self.server = await websockets.serve(self.app.handle_ws, "127.0.0.1", 0, max_size=None)
        self.port = self.server.sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{self.port}/xiaozhi/v1/"

    @staticmethod
    def _fake_tts_pipeline(*_args, **_kwargs):
        class _Pipe:
            async def warm_up(self):
                return

            async def stream_pcm(self, text: str, abort_event: asyncio.Event):
                async for pcm in FakePCMBackend().stream_pcm(text, abort_event):
                    yield pcm

            async def close(self):
                return

        return _Pipe()

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()
        await self.app.close()
        self._tts_patch.stop()
        self._tmp.cleanup()

    async def _connect(self, device_id: str, features=None):
        headers = {
            "Authorization": "Bearer test",
            "Protocol-Version": "1",
            "Device-Id": device_id,
            "Client-Id": f"client-{device_id}",
        }
        ws = await websockets.connect(self.url, additional_headers=headers, max_size=None)
        await ws.send(
            json.dumps(
                {
                    "type": "hello",
                    "features": features or {},
                    "version": 1,
                    "transport": "websocket",
                    "audio_params": {
                        "format": "opus",
                        "sample_rate": 16000,
                        "channels": 1,
                        "frame_duration": 60,
                    },
                }
            )
        )
        hello = json.loads(await asyncio.wait_for(ws.recv(), 5))
        self.assertEqual(hello["type"], "hello")
        self.assertTrue(hello["session_id"])
        return ws, hello["session_id"]

    async def test_device_id_alone_does_not_authorize_restricted_ws(self):
        for settings in (
            {"XIAOQI_POLICY":"missing.json"},
            {"XIAOQI_DEVICE_TOKENS":"broken"},
            {"XIAOQI_DEVICE_TOKENS":'{"hall":"test","desk":"another"}'},
            {"XIAOQI_DEVICE_TOKENS":'{"hall":"test","desk":"test"}'},
        ):
            with patch.dict("os.environ",settings):
                self.app.config = GatewayConfig({},base_dir=Path(self._tmp.name))
                async with websockets.connect(self.url,additional_headers={
                    "Device-Id":"desk","Authorization":"Bearer test"
                }) as ws:
                    await asyncio.wait_for(ws.wait_closed(),1)
                    self.assertEqual(ws.close_code,1008)
                self.assertFalse(self.app.registry.all())
        with patch.dict("os.environ",{"XIAOQI_POLICY":"missing.json","XIAOQI_DEVICE_TOKENS":'{"desk":"test"}'}):
            self.app.config = GatewayConfig({},base_dir=Path(self._tmp.name))
            ws, _ = await self._connect("desk")
            await ws.close()

    async def test_native_xiaomi_text_only_and_ping_and_health(self):
        ws, sid = await self._connect("aa:bb:cc:dd:ee:01")
        try:
            # Ping -> Pong
            await ws.send(json.dumps({"session_id": sid, "type": "ping"}))
            pong = json.loads(await asyncio.wait_for(ws.recv(), 5))
            self.assertEqual(pong["type"], "pong")

            # Audio health ignored by turn flow and logged
            await ws.send(json.dumps({"type": "audio_health", "health": {"schema": 1, "rms": 42.0}}))

            # Text turn via detect
            await ws.send(json.dumps({"session_id": sid, "type": "listen", "state": "detect", "text": "你好"}))
            events, audio_count = [], 0
            while True:
                msg = await asyncio.wait_for(ws.recv(), 5)
                if isinstance(msg, bytes):
                    audio_count += 1
                    continue
                data = json.loads(msg)
                events.append(data)
                if data.get("type") == "tts" and data.get("state") == "stop":
                    break

            self.assertEqual(audio_count, 0)
            self.assertEqual(events[0]["type"], "stt")
            self.assertEqual(events[0]["text"], "你好")
            tts_states = [e["state"] for e in events if e["type"] == "tts"]
            self.assertEqual(tts_states[0], "start")
            self.assertEqual(tts_states[-1], "stop")
            spoken = "".join(e.get("text", "") for e in events if e.get("state") == "sentence_start")
            self.assertIn("客厅灯现在是开着的", spoken)
        finally:
            await ws.close()

    async def test_line_number_in_stream_is_spoken_in_english(self):
        self.llm_provider.chunks_fn = lambda *_: ["Go to Li", "ne ", "2", "，去2号线。"]
        ws, sid = await self._connect("aa:bb:cc:dd:ee:01")
        try:
            await ws.send(json.dumps({"type": "listen", "state": "detect", "text": "怎么问路"}))
            spoken = []
            while True:
                frame = json.loads(await asyncio.wait_for(ws.recv(), 3))
                if frame.get("state") == "sentence_start":
                    spoken.append(frame["text"])
                if frame.get("state") == "stop":
                    break
            self.assertEqual("".join(spoken), "Go to Line two，去2号线。")
        finally:
            await ws.close()

    async def test_server_audio_device_room_context_and_opus_frames(self):
        ws, sid = await self._connect("02:76:74:00:00:01")
        try:
            await ws.send(
                json.dumps({"session_id": sid, "type": "listen", "state": "detect", "text": "灯开着吗"})
            )
            sentences, audio_packets = [], 0
            while True:
                msg = await asyncio.wait_for(ws.recv(), 5)
                if isinstance(msg, bytes):
                    audio_packets += 1
                    continue
                data = json.loads(msg)
                if data.get("type") == "tts" and data.get("state") == "sentence_start":
                    sentences.append(data["text"])
                if data.get("type") == "tts" and data.get("state") == "stop":
                    break
            self.assertTrue(sentences)
            self.assertGreaterEqual(audio_packets, 3)
            # Verify room context was injected into the system message sent to Hermes.
            _, dialogue = self.llm_provider.calls[-1]
            self.assertIn("Device room: 书房", dialogue[0]["content"])
            self.assertIn("Reply style:", dialogue[0]["content"])
        finally:
            await ws.close()

    async def test_empty_llm_reply_still_emits_start_and_stop(self):
        # Mirrors silent music "暂停" command where hermes.py yields nothing.
        self.llm_provider.chunks_fn = lambda _sid, _d: []
        ws, sid = await self._connect("aa:bb:cc:dd:ee:02")
        try:
            await ws.send(json.dumps({"session_id": sid, "type": "listen", "state": "detect", "text": "暂停"}))
            seen = []
            while True:
                data = json.loads(await asyncio.wait_for(ws.recv(), 5))
                seen.append((data.get("type"), data.get("state")))
                if data.get("type") == "tts" and data.get("state") == "stop":
                    break
            self.assertEqual(seen, [("stt", None), ("tts", "start"), ("tts", "stop")])
        finally:
            await ws.close()

    async def test_proactive_announce_to_connected_device(self):
        ws, _sid = await self._connect("02:76:74:00:00:01")
        try:
            await asyncio.sleep(0.05)
            targets = self.app.registry.find(room="书房")
            self.assertEqual(len(targets), 1)
            ann_task = asyncio.create_task(targets[0].announce("洗衣机洗完了。"))
            sentences, audio_packets = [], 0
            while True:
                msg = await asyncio.wait_for(ws.recv(), 5)
                if isinstance(msg, bytes):
                    audio_packets += 1
                    continue
                data = json.loads(msg)
                if data.get("type") == "tts" and data.get("state") == "sentence_start":
                    sentences.append(data["text"])
                if data.get("type") == "tts" and data.get("state") == "stop":
                    break
            self.assertTrue(await ann_task)
            self.assertEqual(sentences, ["洗衣机洗完了。"])
            self.assertGreaterEqual(audio_packets, 3)
        finally:
            await ws.close()

    async def test_opus_roundtrip_audio_turn(self):
        try:
            import opuslib_next as opuslib
        except ImportError:
            self.skipTest("opuslib_next not installed in local test env")
        enc = opuslib.Encoder(16000, 1, opuslib.APPLICATION_VOIP)
        pcm = (np.sin(2 * np.pi * 300 * np.arange(960) / 16000.0) * 5000).astype("<i2").tobytes()
        frame = enc.encode(pcm, 960)

        ws, sid = await self._connect("aa:bb:cc:dd:ee:03")
        try:
            await ws.send(json.dumps({"session_id": sid, "type": "listen", "state": "start", "mode": "manual"}))
            for _ in range(5):
                await ws.send(frame)
            await ws.send(json.dumps({"session_id": sid, "type": "listen", "state": "stop"}))
            stt_text = None
            while True:
                data = json.loads(await asyncio.wait_for(ws.recv(), 5))
                if data.get("type") == "stt":
                    stt_text = data.get("text")
                if data.get("type") == "tts" and data.get("state") == "stop":
                    break
            self.assertEqual(stt_text, "把灯打开")
            self.assertEqual(len(self.asr.calls), 1)
        finally:
            await ws.close()

    async def test_study_never_reaches_home_and_restores_native(self):
        from gateway.study.service import Service
        from gateway.apps.catalog import build

        device = "aa:bb:cc:dd:ee:01"
        self.app.study = Service(":memory:", {"student": {"devices": [device], "child": True}})
        self.app.runtime = build(self.app.study)
        ws, sid = await self._connect(device)

        async def ask(text):
            await ws.send(json.dumps({"type": "listen", "state": "detect", "text": text}))
            packets, events = [], []
            while True:
                frame = await asyncio.wait_for(ws.recv(), 3)
                if isinstance(frame, bytes):
                    packets.append(frame)
                    continue
                events.append(json.loads(frame))
                if events[-1].get("state") == "stop":
                    return packets, events

        try:
            with patch.dict("os.environ", {"STUDY_XIAOMI_AUDIO": "1"}):
                packets, events = await ask("开始英语学习")
                self.assertTrue(packets)
                self.assertTrue(events[0]["study"])
                self.assertEqual(events[1]["mode"], "study")
                self.assertEqual(next(e for e in events if e.get("state") == "start")["output"], "server_audio")
                for phrase in ("Goodbye", "把客厅灯关了", "播放音乐", "打开电视", "再说一遍"):
                    await ask(phrase)
                _, events = await ask("退出学习")
                self.assertEqual(events[1]["mode"], "normal")
                await ask("把客厅灯关掉用英语怎么说")
                self.assertFalse(self.llm_provider.calls)
                packets, events = await ask("打开电视")
                self.assertFalse(packets)
                self.assertEqual(len(self.llm_provider.calls), 1)
                self.assertNotIn("Goodbye", str(self.llm_provider.calls))
        finally:
            await ws.close()

    async def test_household_side_effects(self):
        from unittest.mock import Mock, AsyncMock
        from gateway.study.service import Service
        from gateway.apps.catalog import build
        from gateway.llm import load_hermes_provider

        root = ROOT.parent / "hermes"
        provider = load_hermes_provider(
            root / "xiaozhi-provider", {"api_key": "test"}, (root / "profile/mcp/home_rules",)
        )
        ha = Mock(return_value=[("tool", "ha_call_service"), ("text", "开好了。")])
        provider._events = ha
        provider.scenes = Mock()
        provider.scenes.match.side_effect = lambda text: (
            ("我回来了", "script.home", "开灯") if text.startswith("我回来了") else None
        )
        provider.scenes.run.return_value = ({}, "欢迎回来。")
        provider.music = Mock()
        provider.music.handle.side_effect = lambda text: "播放了。" if text == "播放音乐" else None
        self.app.llm = LLMBridge(provider)
        self.app.study = Service(":memory:", {"student": {"devices": ["mic"]}})
        self.app.runtime = build(self.app.study)
        self.app.study.notify = AsyncMock()
        ws, sid = await self._connect("mic")
        (session,) = self.app.registry.all()
        session._append_history = Mock(wraps=session._append_history)

        async def ask(text):
            await ws.send(json.dumps({"type": "listen", "state": "detect", "text": text}))
            while json.loads(await asyncio.wait_for(ws.recv(), 3)).get("state") != "stop":
                pass

        async with ws:
            for phrase in ("我回来了用英语怎么说", "开始英语学习", "我回来了，开灯", "播放音乐"):
                await ask(phrase)
            with patch.object(self.app.study.engine, "handle", side_effect=TimeoutError()):
                await ask("开灯")
            await ask("退出学习")
            for mock in (
                provider.scenes.match,
                provider.music.handle,
                ha,
                session._append_history,
                self.app.study.notify,
            ):
                mock.assert_not_called()
            for phrase in ("打开客厅灯", "我回来了，开灯", "播放音乐"):
                await ask(phrase)
            provider.scenes.run.assert_called_once_with("我回来了", "script.home")
            self.assertEqual(ha.call_count, 2)
            self.assertEqual(provider.music.handle.call_count, 3)
            self.assertEqual(session._append_history.call_count, 3)

    async def test_two_rooms_paired_parent_and_disconnect(self):
        from aiohttp.test_utils import TestClient, TestServer
        from gateway.apps.catalog import build
        from gateway.runtime.identity import Household
        from gateway.study.service import Service

        self.app.study = Service(
            ":memory:", {"学生": {"child": True, "devices": ["desk"], "qq": ["parent"]}}, "demo"
        )
        self.app.runtime = build(self.app.study)
        family = Household({"adult": {"qq": ["parent"]}, "child": {"study": "学生", "guardians": ["adult"]}})
        self.app.runtime.household = self.app.study.household = family
        desk, key = await self._connect("desk", {"interaction": 1, "card": True})
        hall, _ = await self._connect("hall")

        async def ask(ws, text):
            await ws.send(json.dumps({"type": "listen", "state": "detect", "text": text}))
            events = []
            while True:
                packet = json.loads(await asyncio.wait_for(ws.recv(), 2))
                events.append(packet)
                if packet.get("state") == "stop":
                    return events

        async with desk, hall, TestClient(TestServer(self.app.build_http_app())) as client:
            entry = await ask(desk, "开始英语学习")
            self.assertNotIn("study", entry[0])
            self.assertEqual(entry[1]["mode"], "activity")
            self.assertTrue(any(p["type"] == "card" for p in entry))
            (desk_session,) = self.app.registry.find(device_id="desk")
            self.assertFalse(await desk_session.announce("打扰"))
            lesson, home, dm = await asyncio.gather(
                ask(desk, "我回来了，开灯"),
                ask(hall, "打开客厅灯"),
                client.post(
                    "/runtime/qq",
                    json={"chat": "parent", "text": "查看学习报告 学生", "id": "r1"},
                    headers={"Authorization": "Bearer demo"},
                ),
            )
            self.assertTrue(lesson[0]["exclusive"])
            self.assertNotIn("exclusive", home[0])
            self.assertEqual(dm.status, 200)
            self.assertIn("近七天", (await dm.json())["reply"])
            self.assertEqual(len(self.llm_provider.calls), 1)
            self.assertNotIn("我回来了", str(self.llm_provider.calls))
            self.assertIn(key, self.app.runtime.sessions)
            self.assertFalse(desk_session._history)
        await asyncio.sleep(0.02)
        self.assertFalse(self.app.runtime.sessions)
        self.assertFalse(self.app.study.cards)

    async def test_voiceprint_budget_and_text_turn_has_no_inherited_identity(self):
        import opuslib_next
        from gateway.apps.catalog import build
        from gateway.runtime.identity import Household, Evidence
        from gateway.study.service import Service
        import time

        self.app.study = Service(":memory:", {"A": {"devices": ["desk"]}, "B": {"devices": ["desk"]}})
        self.app.runtime = build(self.app.study)
        self.app.runtime.household = Household(
            {"child": {"voiceprints": ["1"], "devices": ["desk"], "study": "B"}}
        )
        slow = asyncio.Event()

        async def identify(wav, key, device, turn):
            if slow.is_set():
                await asyncio.sleep(2)
            return Evidence(turn, "1", time.time(), time.time() + 2)

        self.app.voiceprint.enabled = True
        self.app.voiceprint.identify = identify
        self.asr.transcript = "开始英语学习"
        enc = opuslib_next.Encoder(16000, 1, opuslib_next.APPLICATION_VOIP)
        ws, key = await self._connect("desk")

        async def turn(text=None):
            if text:
                await ws.send(json.dumps({"type": "listen", "state": "detect", "text": text}))
            else:
                await ws.send('{"type":"listen","state":"start"}')
                await ws.send(enc.encode(bytes(1920), 960))
                await ws.send('{"type":"listen","state":"stop"}')
            while json.loads(await asyncio.wait_for(ws.recv(), 0.7)).get("state") != "stop":
                pass

        async with ws:
            await turn()
            self.assertEqual(self.app.study.bindings[key], "B")
            await turn("退出学习")
            await turn("开始学习")
            self.assertEqual(self.app.study.bindings[key], "")
            await turn("取消")
            slow.set()
            await turn()
            self.assertEqual(self.app.study.bindings[key], "")
            await turn("取消")
            self.asr.transcript = "开灯"
            await turn()
            self.assertEqual(len(self.llm_provider.calls), 1)

    async def test_private_action_http_binding_proof_and_duplicate(self):
        from aiohttp.test_utils import TestClient, TestServer
        from gateway.actions import Broker, actions
        from gateway.runtime.identity import Household

        self.app.runtime.household = Household({"adult": {"qq": ["one"]}, "child": {"qq": ["two"]}})
        rules = {
            "private": {
                "adult": [
                    {
                        "name": "调温",
                        "kind": "ha.climate.set_temperature",
                        "target": "climate.demo",
                        "params": {"temperature": 25},
                    }
                ]
            }
        }
        sent = []
        self.app.broker = Broker(actions.Gate(lambda: rules), sent.append)
        with patch.dict("os.environ", {"XIAOQI_TOKEN": "demo", "XIAOQI_QQ_CHATS": "one,two"}):
            async with TestClient(TestServer(self.app.build_http_app())) as client:

                async def ask(chat, text, mid):
                    resp = await client.post(
                        "/runtime/qq",
                        headers={"Authorization": "Bearer demo"},
                        json={"chat": chat, "member": "adult", "text": text, "id": mid},
                    )
                    return (await resp.json())["reply"]

                self.assertNotIn("确认操作", await ask("two", "申请操作 调温", "a"))
                challenge = await ask("one", "申请操作 调温", "a")
                proof = challenge.split()[-1]
                await ask("two", "确认操作 " + proof, "b")
                self.assertFalse(sent)
                for _ in range(2):
                    self.assertIn("已受理", await ask("one", "确认操作 " + proof, "b"))
                self.assertEqual(sent, [actions.parse(rules["private"]["adult"][0])])

    async def test_bad_optional_settings_keep_home_available(self):
        raw = {
            "voiceprint": {"url": "http://invalid", "timeout_s": "broken"},
            "xiaoqi": {
                "members": {"bad": {"qq": "bad"}},
                "sources": [None, {"enabled": True}],
                "subscriptions": None,
            },
        }
        with patch.dict("os.environ", {"STUDY_DB": ":memory:", "STUDY_PROFILES": "[]", "XIAOQI_APPS": "{"}):
            app = VoiceGatewayApp(
                GatewayConfig(raw, base_dir=Path(self._tmp.name)), asr=self.asr, llm=self.app.llm
            )
        try:
            from gateway.runtime import Turn

            self.assertFalse(app.voiceprint.enabled)
            self.assertIsNone(await app.runtime.dispatch(Turn("room", "开灯")))
            self.assertFalse((await app.runtime.dispatch(Turn("room", "开始学习"))).active)
        finally:
            await app.close()

    async def test_disable_stops_synthesis_and_clears_profile(self):
        from gateway.runtime import Manifest, Reply
        from unittest.mock import AsyncMock
        app = AsyncMock()
        app.handle.return_value = Reply("answer", active=True, card="question")
        self.app.runtime.register(Manifest("game", ("开始游戏",)), lambda: app)
        device = "02:76:74:00:00:01"
        ws, _ = await self._connect(device, {"interaction":1, "card":True})
        started = asyncio.Event()

        async def slow(*args):
            started.set()
            await asyncio.Event().wait()
            yield b"late"

        async with ws:
            (session,) = self.app.registry.find(device_id=device)
            with patch.object(session._tts, "stream_pcm", slow):
                await ws.send(json.dumps({"type":"listen","state":"detect","text":"开始游戏"}))
                await asyncio.wait_for(started.wait(),1)
                await asyncio.wait_for(self.app.runtime.disable("game"),1)
                frames = []
                while True:
                    packet = json.loads(await asyncio.wait_for(ws.recv(),1))
                    frames.append(packet)
                    if packet.get("type")=="card" and not packet["text"]:
                        break
                self.assertTrue(any(f.get("state")=="stop" for f in frames))
                self.assertTrue(any(f.get("mode")=="normal" for f in frames))
                self.assertFalse(session.status_dict()["busy"])

    async def test_unlisted_voiceprint_device_never_uploads(self):
        from gateway.runtime.identity import Household
        from unittest.mock import AsyncMock
        self.app.runtime.household = Household({"person":{"devices":["other"],"voiceprints":["demo"]}})
        self.app.voiceprint.enabled = True
        self.app.voiceprint.identify = AsyncMock()
        ws, _ = await self._connect("desk")
        async with ws:
            (session,) = self.app.registry.find(device_id="desk")
            with patch.object(session._decoder,"decode_frames",return_value=bytes(4096)):
                await session._run_audio_turn([b"synthetic"])
            self.app.voiceprint.identify.assert_not_called()
            self.assertEqual(len(self.llm_provider.calls),1)

    async def test_activity_expires_while_listening(self):
        from gateway.runtime import Manifest, Reply
        from unittest.mock import AsyncMock
        app = AsyncMock()
        app.handle.return_value = Reply("请回答", active=True, card="question")
        self.app.runtime.register(Manifest("game", ("开始游戏",)), lambda: app)
        ws, sid = await self._connect("desk", {"interaction":1, "card":True})
        async with ws:
            (session,) = self.app.registry.find(device_id="desk")
            await session._run_text_turn("开始游戏")
            await session._on_text(json.dumps({"type":"listen","state":"start"}))
            await self.app.runtime.disable("game")
            with patch.object(session._decoder, "decode_frames", return_value=bytes(4096)):
                session._opus_frames.append(b"synthetic")
                await session._on_text(json.dumps({"type":"listen","state":"stop"}))
                await session._turn_task
            self.assertEqual(self.llm_provider.calls, [])
            frames = []
            while len([f for f in frames if f.get("state")=="stop"])<2:
                frames.append(json.loads(await asyncio.wait_for(ws.recv(), 2)))
            self.assertTrue(any(f["type"]=="card" and not f["text"] for f in frames))

    async def test_abort_cancels_slow_turn(self):
        import time as _time

        def slow_gen(_sid, _dialogue):
            yield "这是一段很长的故事，"
            for _ in range(30):
                _time.sleep(0.05)
                yield "接下来发生了很多事情。"

        self.llm_provider.chunks_fn = slow_gen
        ws, sid = await self._connect("aa:bb:cc:dd:ee:04")
        try:
            await ws.send(
                json.dumps({"session_id": sid, "type": "listen", "state": "detect", "text": "讲故事"})
            )
            got_first = False
            while not got_first:
                data = json.loads(await asyncio.wait_for(ws.recv(), 5))
                if data.get("type") == "tts" and data.get("state") == "sentence_start":
                    got_first = True
            await ws.send(json.dumps({"session_id": sid, "type": "abort"}))
            # Turn should emit tts:stop quickly and not hang for 1.5s+.
            stopped = False
            while not stopped:
                data = json.loads(await asyncio.wait_for(ws.recv(), 2))
                if data.get("type") == "tts" and data.get("state") == "stop":
                    stopped = True
            self.assertTrue(stopped)
        finally:
            await ws.close()

    async def test_http_health_status_and_announce(self):
        from aiohttp.test_utils import TestClient, TestServer

        self.config.announce_token = "secret-123"
        async with TestClient(TestServer(self.app.build_http_app())) as client:
            resp = await client.get("/health")
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            self.assertEqual(body["status"], "ok")

            # Unauthorized announce rejected
            resp = await client.post("/announce", json={"room": "书房", "text": "hi"})
            self.assertEqual(resp.status, 401)

            ws, _sid = await self._connect("02:76:74:00:00:01")
            try:
                await asyncio.sleep(0.05)
                resp = await client.get("/status")
                status = await resp.json()
                self.assertEqual(len(status["devices"]), 1)
                self.assertEqual(status["devices"][0]["room"], "书房")

                ann_req = asyncio.create_task(
                    client.post(
                        "/announce",
                        json={"room": "书房", "text": "门没关好。"},
                        headers={"Authorization": "Bearer secret-123"},
                    )
                )
                seen_text = ""
                while True:
                    msg = await asyncio.wait_for(ws.recv(), 5)
                    if isinstance(msg, bytes):
                        continue
                    data = json.loads(msg)
                    if data.get("state") == "sentence_start":
                        seen_text += data.get("text", "")
                    if data.get("state") == "stop":
                        break
                ann_resp = await ann_req
                self.assertEqual(ann_resp.status, 200)
                self.assertEqual(seen_text, "门没关好。")
            finally:
                await ws.close()


if __name__ == "__main__":
    unittest.main()
