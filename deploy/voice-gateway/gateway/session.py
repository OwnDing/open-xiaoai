"""Per-WebSocket device session implementing the Xiaozhi v1 voice protocol."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from contextlib import aclosing
from datetime import datetime
from typing import Any

from . import interaction, multilingual
from .actions import actions
from .config import DeviceProfile, GatewayConfig
from .health import AudioHealthSink
from .llm import LLMBridge
from .opus import UPLINK_RATE, ContinuousOpusEncoder24k, OpusDecoder16k, pcm16_to_wav
from .runtime import Runtime, Turn
from .text import SentenceSplitter, clean_markdown, speech_text, spoken_len
from .tts import DeviceTTSPipeline
from .voiceprint import VoiceprintClient

log = logging.getLogger("voice-gateway.session")

WEEKDAYS = "一二三四五六日"
# Send the first few Opus packets immediately to prime the terminal's jitter
# buffer before pacing at send_interval_ms.
PREBUFFER_PACKETS = 4


class SessionRegistry:
    """Tracks live WebSocket device sessions for /status and /announce."""

    def __init__(self) -> None:
        self._sessions: dict[str, "DeviceSession"] = {}

    def add(self, session: "DeviceSession") -> None:
        self._sessions[session.session_id] = session

    def remove(self, session: "DeviceSession") -> None:
        if self._sessions.get(session.session_id) is session:
            self._sessions.pop(session.session_id, None)

    def all(self) -> list["DeviceSession"]:
        return list(self._sessions.values())

    def find(self, device_id: str | None = None, room: str | None = None) -> list["DeviceSession"]:
        wanted_dev = (device_id or "").strip().lower()
        wanted_room = (room or "").strip()
        matches: list["DeviceSession"] = []
        for s in self._sessions.values():
            if wanted_dev and s.device_id.lower() != wanted_dev:
                continue
            if wanted_room and s.profile.room != wanted_room:
                continue
            matches.append(s)
        return matches


class DeviceSession:
    """Manages one connected voice terminal (小爱桥接 / PC voice-terminal / ESP32)."""

    def __init__(
        self,
        ws: Any,
        config: GatewayConfig,
        asr: Any,
        llm: LLMBridge,
        voiceprint: VoiceprintClient,
        health: AudioHealthSink,
        registry: SessionRegistry,
        device_id: str,
        client_id: str,
        runtime: Runtime,
    ):
        self.runtime = runtime
        self._voices = {}
        self._voice_warmup = None
        self._generic_protocol = False
        self._cards = False
        self._card_visible = False
        self._activity_output = None
        self._capture_owner = None
        self.ws = ws
        self.config = config
        self.asr = asr
        self.llm = llm
        self.voiceprint = voiceprint
        self.health = health
        self.registry = registry
        self.device_id = device_id or ""
        self.client_id = client_id or ""
        self.session_id = str(uuid.uuid4())
        self.profile: DeviceProfile = config.device_profile(self.device_id)
        self.connected_at = time.time()
        self.turns = 0
        self.last_stt = ""
        self.last_reply = ""

        self._send_lock = asyncio.Lock()
        self._listening = False
        self._opus_frames: list[bytes] = []
        self._opus_packets_total = 0
        self._opus_bytes_total = 0
        self._decoder = OpusDecoder16k()
        self._encoder = ContinuousOpusEncoder24k() if self.profile.server_audio else None
        self._tts = (
            DeviceTTSPipeline(self.profile.tts_config, config.fallback_sherpa_config)
            if self.profile.server_audio
            else None
        )
        self._history: list[dict[str, str]] = []
        self._history_at = 0.0
        self._turn_task: asyncio.Task[None] | None = None
        self._turn_abort = asyncio.Event()
        self._closed = False
        self._warmup_task: asyncio.Task[None] | None = None
        # Max 60 ms packets buffered per utterance (~2x max_audio_s for safety).
        self._max_frames = max(50, int(config.max_audio_s * 1000 // 60) + 20)

    def status_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "device_id": self.device_id,
            "client_id": self.client_id,
            "room": self.profile.room,
            "output": "server_audio" if self.profile.server_audio else "native_xiaomi",
            "tts": self.profile.tts_name if self.profile.server_audio else "native",
            "connected_s": round(time.time() - self.connected_at, 1),
            "turns": self.turns,
            "busy": self._turn_task is not None and not self._turn_task.done(),
            "last_stt": self.last_stt,
            "last_reply": self.last_reply[:80],
        }

    async def send_json(self, payload: dict[str, Any]) -> None:
        if self._closed:
            return
        data = json.dumps({"session_id": self.session_id, **payload}, ensure_ascii=False)
        async with self._send_lock:
            if not self._closed:
                await self.ws.send(data)

    async def send_audio(self, packet: bytes) -> None:
        if self._closed:
            return
        async with self._send_lock:
            if not self._closed:
                await self.ws.send(packet)

    # ---- lifecycle ---------------------------------------------------------

    async def run(self) -> None:
        self.registry.add(self)
        log.info(
            "connected device=%s session=%s output=%s tts=%s room=%s",
            self.device_id or "-",
            self.session_id[:8],
            "server_audio" if self.profile.server_audio else "native_xiaomi",
            self.profile.tts_name if self.profile.server_audio else "native",
            self.profile.room or "-",
        )
        if self._tts is not None:
            self._warmup_task = asyncio.create_task(self._tts.warm_up())
        try:
            async for message in self.ws:
                if isinstance(message, bytes):
                    self._on_binary(message)
                elif isinstance(message, str):
                    await self._on_text(message)
        except Exception as exc:
            log.info("disconnected device=%s session=%s (%s)", self.device_id or "-", self.session_id[:8], exc)
        finally:
            self._closed = True
            self.registry.remove(self)
            await self._cancel_turn()
            await self.runtime.disconnect(self.session_id)
            if self._voice_warmup:
                self._voice_warmup.cancel()
                await asyncio.gather(self._voice_warmup, return_exceptions=True)
            for pipeline in self._voices.values():
                await pipeline.close()
            if self._warmup_task is not None and not self._warmup_task.done():
                self._warmup_task.cancel()
            if self._tts is not None:
                await self._tts.close()
            log.info(
                "closed device=%s session=%s turns=%d", self.device_id or "-", self.session_id[:8], self.turns
            )

    def _on_binary(self, packet: bytes) -> None:
        self._opus_packets_total += 1
        self._opus_bytes_total += len(packet)
        if self._listening and len(self._opus_frames) < self._max_frames:
            self._opus_frames.append(packet)

    async def _on_text(self, raw: str) -> None:
        # Fast path for audio_health diagnostics (matches audio_health.py).
        if len(raw) <= 16384 and '"audio_health"' in raw:
            try:
                pkt = json.loads(raw)
                if isinstance(pkt, dict) and pkt.get("type") == "audio_health":
                    self.health.record(
                        self.device_id,
                        self.session_id,
                        pkt.get("health"),
                        self._opus_packets_total,
                        self._opus_bytes_total,
                    )
                    return
            except ValueError:
                pass

        try:
            data = json.loads(raw)
        except ValueError:
            log.warning("ignoring non-JSON message from %s", self.device_id)
            return
        if not isinstance(data, dict):
            return

        msg_type = data.get("type")
        if msg_type == "ping":
            await self.send_json({"type": "pong"})
            return
        if msg_type == "hello":
            features = data.get("features")
            if isinstance(features, dict):
                self._generic_protocol = features.get("interaction") == 1
                self._cards = features.get("card") is True
            await self.send_json(
                {
                    "type": "hello",
                    "version": 1,
                    "transport": "websocket",
                    "features": {"interaction": 1, "card": True},
                    "audio_params": {
                        "format": "opus",
                        "sample_rate": 24000,
                        "channels": 1,
                        "frame_duration": 60,
                    },
                }
            )
            return
        if msg_type == "abort":
            await self._cancel_turn()
            return
        if msg_type == "listen":
            state = data.get("state")
            if state == "start":
                owner = self.runtime.sessions.get(self.session_id)
                await self._cancel_turn()
                self._capture_owner = owner
                if self._voice_warmup is None or self._voice_warmup.done():
                    self._voice_warmup = asyncio.create_task(self._prepare_voices(owner))
                self._opus_frames.clear()
                self._listening = True
                log.debug("listen start device=%s mode=%s", self.device_id, data.get("mode", "manual"))
            elif state == "stop":
                self._listening = False
                frames = list(self._opus_frames)
                self._opus_frames.clear()
                owner, self._capture_owner = self._capture_owner, None
                if frames:
                    self._start_turn(self._run_audio_turn(frames, owner))
            elif state == "detect":
                text = str(data.get("text") or "").strip()
                if text:
                    owner = self.runtime.sessions.get(self.session_id)
                    await self._cancel_turn()
                    self._start_turn(self._run_text_turn(text, owner=owner))
            return
        if msg_type == "iot":
            return
        log.debug("unhandled message from %s: %s", self.device_id, msg_type)

    # ---- turn management ---------------------------------------------------

    def _start_turn(self, coro) -> None:
        self._turn_abort = asyncio.Event()
        self._turn_task = asyncio.create_task(coro)

    async def _cancel_turn(self) -> None:
        self._capture_owner = None
        self._listening = False
        self._opus_frames.clear()
        self._turn_abort.set()
        task = self._turn_task
        self._turn_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=2.0)
            except asyncio.TimeoutError:
                pass

    def _build_context_message(self) -> dict[str, str]:
        now = datetime.now()
        lines = [
            f"- Current time: {now:%H:%M}",
            f"- Today's date: {now:%Y-%m-%d} 星期{WEEKDAYS[now.weekday()]}",
        ]
        lines.extend(self.config.context_lines(self.profile))
        return {"role": "system", "content": "<context>\n" + "\n".join(lines) + "\n</context>"}

    def _get_history(self) -> list[dict[str, str]]:
        if self._history and time.monotonic() - self._history_at > self.config.history_idle_reset_s:
            self._history.clear()
        return [dict(m) for m in self._history]

    def _append_history(self, user_text: str, reply_text: str) -> None:
        self._history.append({"role": "user", "content": user_text})
        self._history.append({"role": "assistant", "content": reply_text})
        limit = self.config.history_max_messages
        if limit > 0 and len(self._history) > limit:
            self._history = self._history[-limit:]
        self._history_at = time.monotonic()

    async def _run_audio_turn(self, frames: list[bytes], owner=None) -> None:
        abort = self._turn_abort
        t0 = time.perf_counter()
        max_samples = int(self.config.max_audio_s * UPLINK_RATE)
        pcm = await asyncio.to_thread(self._decoder.decode_frames, frames, max_samples)
        if not pcm or abort.is_set():
            return

        # Run ASR and optional voiceprint identification in parallel so
        # voiceprint adds zero latency when faster than ASR.
        turn_id = uuid.uuid4().hex
        asr_task = asyncio.create_task(self.asr.transcribe_pcm16(pcm, UPLINK_RATE))
        vp_task = (
            asyncio.create_task(
                self.voiceprint.identify(
                    pcm16_to_wav(pcm, UPLINK_RATE), self.session_id, self.device_id, turn_id
                )
            )
            if self.voiceprint.enabled and self.runtime.household.allows_voice(self.device_id)
            else None
        )
        speaker = ""
        try:
            text, asr_s = await asr_task
            if vp_task and self.runtime.wants_speaker(self.session_id, text):
                done, _ = await asyncio.wait({vp_task}, timeout=0.12)
                if done and not vp_task.cancelled() and not vp_task.exception():
                    speaker = self.runtime.household.hint(vp_task.result(), turn_id, self.device_id)
        finally:
            if vp_task:
                vp_task.cancel()
                vp_task.add_done_callback(lambda t: None if t.cancelled() else t.exception())

        if abort.is_set():
            return
        text = text.strip()
        if not text or spoken_len(text) == 0:
            log.info("ASR empty device=%s frames=%d %.2fs", self.device_id, len(frames), asr_s)
            return
        log.info("ASR device=%s %.2fs (total %.2fs)", self.device_id, asr_s, time.perf_counter() - t0)
        await self._run_text_turn(text, speaker, turn_id, owner)

    async def _run_text_turn(self, text: str, speaker="", turn_id=None, owner=None) -> None:
        abort = self._turn_abort
        started = time.perf_counter()
        self.turns += 1
        outputs = ("text",)
        if self.profile.server_audio:
            outputs += ("audio",)
        if self._cards:
            outputs += ("card",)
        turn = Turn(
            self.session_id,
            text,
            device=self.device_id,
            speaker=speaker,
            id=turn_id or uuid.uuid4().hex,
            outputs=outputs,
        )
        marked = False

        async def claim():
            nonlocal marked
            self.last_stt = self.last_reply = ""
            marked = True
            await self.send_json(interaction.transcript(text, self._generic_protocol))

        result = await self.runtime.dispatch(turn, claimed=claim, reset=self._reset_profile, expected=owner)
        if abort.is_set():
            return
        if result is not None:
            if not marked:
                await claim()
            self._activity_output = asyncio.current_task()
            try:
                await self._activity_reply(result, abort)
            finally:
                self._activity_output = None
            return
        self.last_stt = text
        self.last_reply = ""

        await self.send_json({"type": "stt", "text": text})
        if abort.is_set():
            return

        dialogue = [self._build_context_message(), *self._get_history(), {"role": "user", "content": text}]
        turn_state = {"tts_started": False}
        reply_parts: list[str] = []

        try:
            if not self.profile.server_audio:
                await self._stream_text_only(dialogue, abort, reply_parts, turn_state)
            else:
                await self._stream_server_audio(dialogue, abort, reply_parts, turn_state)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Turn failed device=%s error=%s", self.device_id, type(exc).__name__)
            if not abort.is_set():
                fallback = "抱歉，刚才处理出了点问题，你再说一遍吧。"
                if not turn_state["tts_started"]:
                    await self.send_json({"type": "tts", "state": "start"})
                    turn_state["tts_started"] = True
                if not self.profile.server_audio:
                    await self.send_json({"type": "tts", "state": "sentence_start", "text": fallback})
                else:
                    await self._speak_single_audio(fallback, abort)
                reply_parts.append(fallback)
        finally:
            if turn_state["tts_started"] and not self._closed:
                try:
                    await self.send_json({"type": "tts", "state": "stop"})
                except Exception:
                    pass

        full_reply = "".join(reply_parts).strip()
        self.last_reply = full_reply
        if full_reply and not abort.is_set():
            self._append_history(text, full_reply)
        log.info(
            "turn done device=%s %.2fs aborted=%s turn=%s",
            self.device_id,
            time.perf_counter() - started,
            abort.is_set(),
            turn.id,
        )

    async def _card(self, text=""):
        if self._cards and (text or self._card_visible):
            self._card_visible = bool(text)
            await self.send_json({"type": "card", "text": text, "ttl_s": 120 if text else 0})

    async def _reset_profile(self):
        if self._activity_output is not None and self._activity_output is self._turn_task:
            await self._cancel_turn()
        await self.send_json(interaction.mode())
        await self._card()

    async def _activity_reply(self, result, abort):
        state = {"tts_started": False}
        try:
            await self.send_json(interaction.mode(result.active, result.profile, self._generic_protocol))
            await self._card(result.card if result.active else "")
            if not result.text:
                await self.send_json({"type": "tts", "state": "start"})
                state["tts_started"] = True
                return
            if not self.profile.server_audio and (
                result.profile.audio_mode != "server_audio" or not result.profile.voices
            ):
                await self.send_json({"type": "tts", "state": "start"})
                state["tts_started"] = True
                await self.send_json({"type": "tts", "state": "sentence_start", "text": speech_text(result.text)})
            else:
                if self._encoder is None:
                    self._encoder = ContinuousOpusEncoder24k()
                await self._stream_server_audio([], abort, [], state, result)
        except Exception as exc:
            log.warning("Activity output failed (%s)", type(exc).__name__)
            if not abort.is_set():
                if not self.profile.server_audio and not state["tts_started"]:
                    await self.send_json({"type": "tts", "state": "start"})
                    state["tts_started"] = True
                    await self.send_json({"type": "tts", "state": "sentence_start",
                                          "text": speech_text(result.text)})
                    return
                if not state["tts_started"]:
                    await self.send_json({"type": "tts", "state": "start"})
                    state["tts_started"] = True
                fallback = "语音服务暂时不可用，请稍后重试。"
                if self.profile.server_audio:
                    await self._speak_single_audio(fallback, abort)
                else:
                    if self._encoder is not None:
                        await self.send_json({"type": "tts", "state": "stop"})
                        await self.send_json({"type": "tts", "state": "start"})
                    await self.send_json({"type": "tts", "state": "sentence_start", "text": fallback})
        finally:
            if state["tts_started"] and not self._closed:
                await self.send_json({"type": "tts", "state": "stop"})

    async def _prepare_voices(self, owner):
        # Handshake only. Never send a transcript or audio on this path.
        try:
            if owner:
                profile = owner.profile
            else:
                profile = None
                for entry in self.runtime.entries.values():
                    warm = getattr(entry.app, "warm_profile", None)
                    if entry.enabled and warm:
                        profile = warm(self.device_id)
                        if profile:
                            break
            if not profile or not profile.voices:
                return
            if not self.profile.server_audio and profile.audio_mode != "server_audio":
                return
            async with asyncio.timeout(3):
                pipes = [await self._voice_pipeline(voice, profile) for _, voice in profile.voices]
                await asyncio.gather(*(p.warm_up() for p in pipes), return_exceptions=True)
        except Exception as exc:
            log.debug("Optional voice warm-up skipped (%s)", type(exc).__name__)

    async def _select_voice(self, seg, profile):
        lang = "en" if re.search("[a-zA-Z]", seg) and not re.search("[一-龥]", seg) else "zh"
        voice = dict(profile.voices).get(lang)
        if not voice:
            return self._tts
        return await self._voice_pipeline(voice, profile)

    async def _voice_pipeline(self, voice, profile):
        rate = profile.rate
        key = voice
        if key not in self._voices:
            for old in list(self._voices):
                if old not in dict(profile.voices).values():
                    await self._voices.pop(old).close()
            self._voices[key] = DeviceTTSPipeline(
                {"type": "edge_stream", "voice": voice, "rate": f"{rate:+d}%"}
            )
        pipeline = self._voices[key]
        if hasattr(pipeline, "set_activity_rate"):
            pipeline.set_activity_rate(rate)
        return pipeline

    async def _stream_text_only(
        self,
        dialogue: list[dict[str, str]],
        abort: asyncio.Event,
        reply_parts: list[str],
        turn_state: dict[str, bool],
    ) -> None:
        splitter = SentenceSplitter()

        async def emit(seg: str) -> None:
            if abort.is_set() or not seg:
                return
            if not turn_state["tts_started"]:
                await self.send_json({"type": "tts", "state": "start"})
                turn_state["tts_started"] = True
            await self.send_json({"type": "tts", "state": "sentence_start", "text": speech_text(seg)})
            reply_parts.append(seg)

        async for chunk in self.llm.stream_reply(self.session_id, dialogue, abort):
            if abort.is_set():
                return
            for seg in splitter.feed(chunk):
                await emit(seg)
        if not abort.is_set():
            for seg in splitter.flush():
                await emit(seg)
            # Even when a shortcut intentionally speaks nothing (e.g. music "暂停"),
            # send start+stop so the XiaoAi bridge finishes its turn cleanly.
            if not turn_state["tts_started"]:
                await self.send_json({"type": "tts", "state": "start"})
                turn_state["tts_started"] = True

    async def _stream_server_audio(
        self,
        dialogue: list[dict[str, str]],
        abort: asyncio.Event,
        reply_parts: list[str],
        turn_state: dict[str, bool],
        activity=None,
    ) -> None:
        assert self._encoder is not None
        self._encoder.reset()
        seg_queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=8)
        llm_error: list[Exception] = []

        async def producer() -> None:
            splitter = SentenceSplitter()
            try:
                if activity is not None:
                    for seg in splitter.feed(activity.text) + splitter.flush():
                        await seg_queue.put(seg)
                    return
                async for chunk in self.llm.stream_reply(self.session_id, dialogue, abort):
                    if abort.is_set():
                        return
                    for seg in splitter.feed(chunk):
                        await seg_queue.put(seg)
                if not abort.is_set():
                    for seg in splitter.flush():
                        await seg_queue.put(seg)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                llm_error.append(exc)
            finally:
                if not abort.is_set() and not asyncio.current_task().cancelling():
                    await seg_queue.put(None)

        mixed = activity is not None and activity.profile.voices
        streamed_native = mixed and not self.profile.server_audio
        clock = multilingual.playback_clock() if streamed_native else time.monotonic
        synthesis_start = clock()
        prod_task = None if mixed else asyncio.create_task(producer())
        sent_packets = 0
        interval_s = self.profile.send_interval_ms / 1000.0
        next_deadline = 0.0
        pacer = multilingual.PlaybackPacer(interval_s, PREBUFFER_PACKETS, clock) if streamed_native else None

        async def send_opus_packet(pkt: bytes) -> None:
            nonlocal sent_packets, next_deadline
            if abort.is_set():
                return
            now = clock()
            if not sent_packets and activity is not None:
                log.info("activity first Opus device=%s tts=%.3fs", self.device_id, now - synthesis_start)
            if pacer:
                await pacer.wait()
                if not abort.is_set():
                    await self.send_audio(pkt)
                    sent_packets += 1
                return
            if sent_packets < PREBUFFER_PACKETS:
                await self.send_audio(pkt)
                sent_packets += 1
                next_deadline = now + interval_s
            else:
                if now < next_deadline:
                    await asyncio.sleep(next_deadline - now)
                if abort.is_set():
                    return
                await self.send_audio(pkt)
                sent_packets += 1
                # Avoid falling permanently behind if a slow TTS gap occurred.
                next_deadline = max(next_deadline + interval_s, time.monotonic())

        try:
            if mixed:
                async def select(seg):
                    return await self._select_voice(seg, activity.profile)

                async with aclosing(multilingual.stream_parts(activity.text, select, abort)) as stream:
                    async for seg, pcm in stream:
                        if abort.is_set():
                            return
                        if not turn_state["tts_started"]:
                            await self.send_json({"type": "tts", "state": "start", "output": "server_audio"})
                            turn_state["tts_started"] = True
                        if seg is not None:
                            await self.send_json({"type": "tts", "state": "sentence_start", "text": seg})
                        for pkt in self._encoder.encode(pcm):
                            await send_opus_packet(pkt)
                if not turn_state["tts_started"] and not abort.is_set():
                    raise RuntimeError("No speakable audio")
                if not abort.is_set():
                    for pkt in self._encoder.flush():
                        await send_opus_packet(pkt)
                return
            while True:
                seg = await seg_queue.get()
                if seg is None:
                    break
                if abort.is_set():
                    break
                if not turn_state["tts_started"]:
                    await self.send_json(
                        {"type": "tts", "state": "start", **({"output": "server_audio"} if activity else {})}
                    )
                    turn_state["tts_started"] = True
                reply_parts.append(seg)
                announced_seg = False
                pipeline = await self._select_voice(seg, activity.profile) if activity else self._tts
                async for pcm in pipeline.stream_pcm(speech_text(seg), abort):
                    if abort.is_set():
                        break
                    if not announced_seg:
                        await self.send_json({"type": "tts", "state": "sentence_start", "text": seg})
                        announced_seg = True
                    for pkt in self._encoder.encode(pcm):
                        await send_opus_packet(pkt)
                if not announced_seg and not abort.is_set():
                    # Still send text notification even if TTS produced no audio.
                    await self.send_json({"type": "tts", "state": "sentence_start", "text": seg})

            if not abort.is_set():
                if llm_error:
                    raise llm_error[0]
                if not turn_state["tts_started"]:
                    await self.send_json(
                        {"type": "tts", "state": "start", **({"output": "server_audio"} if activity else {})}
                    )
                    turn_state["tts_started"] = True
                for pkt in self._encoder.flush():
                    await send_opus_packet(pkt)
        finally:
            if pacer and sent_packets:
                log.info("activity playback frames=%d max_gap_ms=%.1f rebuffers=%d aborted=%s",
                         sent_packets, pacer.max_gap * 1000, pacer.rebuffers, abort.is_set())
            if prod_task and not prod_task.done():
                prod_task.cancel()
                await asyncio.gather(prod_task, return_exceptions=True)

    async def _speak_single_audio(self, text: str, abort: asyncio.Event) -> None:
        if self._tts is None or self._encoder is None:
            return
        self._encoder.reset()
        await self.send_json({"type": "tts", "state": "sentence_start", "text": text})
        interval_s = self.profile.send_interval_ms / 1000.0
        sent = 0
        async for pcm in self._tts.stream_pcm(text, abort):
            if abort.is_set():
                return
            for pkt in self._encoder.encode(pcm):
                await self.send_audio(pkt)
                sent += 1
                if sent >= PREBUFFER_PACKETS:
                    await asyncio.sleep(interval_s)
        for pkt in self._encoder.flush():
            if abort.is_set():
                return
            await self.send_audio(pkt)

    # ---- proactive announcement (POST /announce) ---------------------------

    async def announce(self, text: str) -> bool:
        """Push a proactive spoken announcement to this terminal if idle."""
        clean = clean_markdown(text).strip()
        if not clean or self._closed or self._listening or self.session_id in self.runtime.sessions:
            return False
        if self._turn_task is not None and not self._turn_task.done():
            return False
        if (
            actions.gate.decision(actions.now_context("http"), actions.Action("announce", self.device_id, {}))
            != "allowed"
        ):
            return False
        abort = asyncio.Event()
        self._turn_abort = abort

        async def _run() -> None:
            tts_started = False
            try:
                await self.send_json({"type": "tts", "state": "start"})
                tts_started = True
                if not self.profile.server_audio:
                    await self.send_json({"type": "tts", "state": "sentence_start", "text": clean})
                else:
                    await self._speak_single_audio(clean, abort)
            finally:
                if tts_started and not self._closed:
                    try:
                        await self.send_json({"type": "tts", "state": "stop"})
                    except Exception:
                        pass

        self._turn_task = asyncio.create_task(_run())
        await self._turn_task
        return True
