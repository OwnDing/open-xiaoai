"""The voice terminal: wake word → listen → server reply → play, one device, half duplex."""

import asyncio
import collections
import locale
import logging
import threading
import time
from dataclasses import dataclass, field

import numpy as np

from .audio import read_audio, refresh_devices, trim_silence
from .codec import OpusDecoder, OpusEncoder
from .config import TerminalConfig
from .exit_words import match_exit_words
from .protocol import XiaozhiConnection
from .health import HealthLog

log = logging.getLogger(__name__)

RATE = 16000
PROMPT_RATE = 48000
# The backend is usually on the same LAN or host; after it restarts the
# terminal should be back within seconds.
RECONNECT_MAX_DELAY = 10.0
AUDIO_RETRY_SECONDS = 5.0
AUDIO_CHECK_SECONDS = 1.0
# While the mic stays silent after a reopen, recover and reopen again this often.
SILENT_RETRY_SECONDS = 300.0
RECOVER_TIMEOUT_SECONDS = 60.0
# After an exit word, drop the server's answer to it (until its tts stop) at most this long.
EXIT_DROP_SECONDS = 30.0


class Mode:
    OFF = "off"  # mic ignored (playing, waiting for the server)
    WAKE = "wake"  # wake-word detection
    GUARD = "guard"  # just played something: keep pre-roll, but its echo must not count as speech
    WAIT_SPEECH = "wait_speech"  # awake, waiting for the user to start talking
    STREAM = "stream"  # uploading the utterance


class State:
    CONNECTING = "connecting"
    STANDBY = "standby"
    AWAKE = "awake"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"


@dataclass
class Event:
    kind: str
    data: object = None
    at: float = field(default_factory=time.monotonic)


class FrameRouter:
    """Runs on the mic thread; posts ("wake", word), ("speech_start", packets),
    ("audio", packets) and ("speech_end", None) to the event loop in order."""

    def __init__(self, wake, speech, encoder: OpusEncoder, pre_roll_ms: int, post, health=None):
        self.health = health
        self._wake, self._speech, self._encoder = wake, speech, encoder
        self._post = post
        self._ring = collections.deque()
        self._ring_limit = int(pre_roll_ms * RATE / 1000)
        self._ring_size = 0
        self._lock = threading.Lock()
        self.mode = Mode.OFF
        self.peak = 0.0  # diagnostics: loudest sample since entering WAIT_SPEECH

    def set_mode(self, mode: str):
        with self._lock:
            if mode == Mode.WAKE and self._wake is not None:
                self._wake.reset()
            elif mode == Mode.GUARD:
                self._clear_ring()
            elif mode == Mode.WAIT_SPEECH:
                self._speech.reset(in_utterance=False)
                if self.mode != Mode.GUARD:
                    self._clear_ring()  # after a guard the ring holds speech that began early
                self.peak = 0.0
            self.mode = mode
            if self.health:
                self.health.emit("router_mode", mode=mode)

    def _clear_ring(self):
        self._ring.clear()
        self._ring_size = 0

    def _remember(self, frame):
        self._ring.append(frame)
        self._ring_size += len(frame)
        while self._ring_size - len(self._ring[0]) >= self._ring_limit:
            self._ring_size -= len(self._ring.popleft())

    @property
    def speech_max_prob(self) -> float:
        return getattr(self._speech, "max_prob", 0.0)

    def on_frame(self, frame: np.ndarray):
        if self.health:
            self.health.pcm(frame)
        with self._lock:
            if self.health and self.mode != Mode.WAKE:
                self.health.kws(len(frame), self.mode)
            if self.mode == Mode.WAKE:
                if self._wake is None and self.health:
                    self.health.kws(len(frame), "disabled")
                if self._wake is not None:
                    started = time.monotonic()
                    try:
                        word = self._wake.accept(frame)
                    except Exception:
                        if self.health:
                            self.health.kws(len(frame), "active", time.monotonic()-started, error=True)
                        raise
                    if self.health:
                        self.health.kws(len(frame), "active", time.monotonic()-started, hit=bool(word))
                    if word:
                        self.mode = Mode.OFF
                        self._post("wake", word)
            elif self.mode == Mode.GUARD:
                self._remember(frame)
            elif self.mode == Mode.WAIT_SPEECH:
                self.peak = max(self.peak, float(np.max(np.abs(frame))))
                self._remember(frame)
                if "start" in self._speech.accept(frame):
                    self._encoder.reset()
                    packets = self._encoder.encode(np.concatenate(self._ring))
                    self._ring.clear()
                    self._ring_size = 0
                    self.mode = Mode.STREAM
                    self._post("speech_start", packets)
            elif self.mode == Mode.STREAM:
                events = self._speech.accept(frame)
                packets = self._encoder.encode(frame)
                if packets:
                    self._post("audio", packets)
                if "end" in events:
                    self.mode = Mode.OFF
                    self._post("speech_end", None)


def tone_prompt(freqs, seconds=0.12, gap=0.04, amplitude=0.3):
    parts = []
    for freq in freqs:
        t = np.arange(int(seconds * PROMPT_RATE)) / PROMPT_RATE
        y = amplitude * np.sin(2 * np.pi * freq * t)
        fade = int(0.01 * PROMPT_RATE)
        y[:fade] *= np.linspace(0, 1, fade)
        y[-fade:] *= np.linspace(1, 0, fade)
        parts += [y, np.zeros(int(gap * PROMPT_RATE))]
    return np.concatenate(parts).astype(np.float32)


DEFAULT_PROMPTS = {
    "wake": (660, 990),
    "no_reply": (440, 440),
    "goodbye": (990, 660),
}


class Terminal:
    def __init__(self, config: TerminalConfig, make_mic, speaker, wake_detector, speech_detector,
                 connection_factory=XiaozhiConnection):
        """make_mic(on_frame) builds the (real or file) microphone."""
        self.config = config
        self._exclusive_turn = False
        self._normal_silence = config.vad.min_silence_ms
        self._normal_idle = config.session.idle_timeout_s
        self._make_mic = make_mic
        self._connection_factory = connection_factory
        self.speaker = speaker
        self.mic = None
        self.health = HealthLog("terminal", config.device_id, config.path("logs/audio-health.jsonl"))
        self._health_send_task = None
        self.router = FrameRouter(wake_detector, speech_detector, OpusEncoder(), config.vad.pre_roll_ms, self._post_from_mic, self.health)
        self._decoder = OpusDecoder()
        self.conn: XiaozhiConnection | None = None
        self.state = State.CONNECTING
        self.loop: asyncio.AbstractEventLoop | None = None
        self._uplink: asyncio.Queue = asyncio.Queue()
        self._events: asyncio.Queue = asyncio.Queue()
        self._dialog: asyncio.Task | None = None
        self._accept_audio = False
        self._drop_reply_until = 0.0  # the conversation was ended by an exit word
        self._audio_ok = False
        self._silent_attempts = 0  # reopens since the mic last had sound
        self._silent_retry_at = 0.0
        self._prompts = self._load_prompts()
        self.stats = {"turns": 0, "last_stt": "", "last_reply": "", "last_turn": {}, "reconnects": 0}
        self._turn = {}
        self._stopping = asyncio.Event()

    # ---- setup -------------------------------------------------------------

    def _load_prompts(self):
        session = self.config.session
        prompts = {}
        for name, freqs in DEFAULT_PROMPTS.items():
            path = getattr(session, f"{name}_prompt")
            if path:
                samples, rate = read_audio(self.config.path(path))
                prompts[name] = (trim_silence(samples, rate), rate)
            else:
                prompts[name] = (tone_prompt(freqs), PROMPT_RATE)
        return prompts

    def _post_from_mic(self, kind, data):
        self.loop.call_soon_threadsafe(self._uplink.put_nowait, Event(kind, data))

    def _start_audio(self) -> bool:
        try:
            self.speaker.start()
            self.mic = self._make_mic(self.router.on_frame)
            self.mic.start()
            self.health.emit("capture_start", **getattr(self.mic, "health", lambda: {})())
            self._audio_ok = True
            return True
        except Exception as exc:
            self.health.emit("capture_start_error", error=type(exc).__name__, message=str(exc))
            log.warning("audio devices unavailable: %s", exc)
            self._stop_audio()
            return False

    def _stop_audio(self):
        if self.mic is not None:
            self.health.emit("capture_stop", **getattr(self.mic, "health", lambda: {})())
            self.mic.stop()
            self.mic = None
        self.speaker.stop()
        self._audio_ok = False

    async def run(self):
        self.loop = asyncio.get_running_loop()
        self.health.start(self._health_probe, self._health_observer)
        self.health.emit("wake_config", enabled=self.router._wake is not None,
                         keywords_score=self.config.wake.score,
                         keywords_threshold=self.config.wake.threshold,
                         max_active_paths=self.config.wake.max_active_paths,
                         stream_offsets_ms=self.config.wake.stream_offsets_ms)
        self._start_audio()
        tasks = [
            asyncio.create_task(self._uplink_loop(), name="uplink"),
            asyncio.create_task(self._connection_loop(), name="connection"),
            asyncio.create_task(self._audio_health_loop(), name="audio-health"),
        ]
        try:
            await self._stopping.wait()
        finally:
            await self.stop_dialog(notify_server=False)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if self.conn is not None:
                await self.conn.close()
            self._stop_audio()
            if self._health_send_task is not None:
                self._health_send_task.cancel()
                await asyncio.gather(self._health_send_task, return_exceptions=True)
            self.health.close()

    def _health_probe(self):
        return {"state": self.state, "mode": self.router.mode, "connected": bool(self.conn and self.conn.is_open),
                "audio_ok": self._audio_ok, "uplink_queue_events": self._uplink.qsize(),
                "reconnects_total": self.stats["reconnects"], **getattr(self.mic, "health", lambda: {})()}

    def _health_observer(self, summary):
        if self.loop and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._queue_health_summary, summary)

    def _queue_health_summary(self, summary):
        if self._health_send_task is None or self._health_send_task.done():
            self._health_send_task = asyncio.create_task(self._send_health_summary(summary))
        else:
            self.health.count("health_mirror_dropped")

    async def _send_health_summary(self, summary):
        conn = self.conn
        if conn and conn.is_open and hasattr(conn, "send_json"):
            try:
                await asyncio.wait_for(conn.send_json({"type": "audio_health", "health": summary}), timeout=1.0)
            except Exception:
                self.health.count("health_mirror_errors")

    def shutdown(self):
        self._stopping.set()

    async def _audio_health_loop(self):
        while True:
            await asyncio.sleep(AUDIO_RETRY_SECONDS if not self._audio_ok else AUDIO_CHECK_SECONDS)
            recover = False
            if self._audio_ok:
                if self.mic is not None and self.mic.stalled:
                    self.health.emit("capture_stalled", **self._health_probe())
                    log.warning("microphone stalled; reopening audio devices")
                else:
                    recover = self._check_silence()
                    if recover is None:
                        continue
                await self.stop_dialog(notify_server=True)
            self._stop_audio()
            if recover:
                await self._run_recover_command()
            try:
                refresh_devices()
            except Exception:
                pass
            if self._start_audio():
                log.info("audio devices reopened")
                if self._dialog is None:
                    self.router.set_mode(Mode.WAKE)

    def _check_silence(self):
        """None: the mic is fine. False: reopen it. True: run the recovery command, then reopen."""
        mic, audio = self.mic, self.config.audio
        if mic is None:
            return None
        if self._silent_attempts and getattr(mic, "heard_sound", True):
            log.info("microphone has sound again")
            self.health.emit("capture_sound_back", attempts=self._silent_attempts)
            self._silent_attempts, self._silent_retry_at = 0, 0.0
        silent = getattr(mic, "silent_s", 0.0)
        if not audio.silent_reopen_s or silent < audio.silent_reopen_s or time.monotonic() < self._silent_retry_at:
            return None
        self._silent_attempts += 1
        self.health.emit("capture_silent", silent_s=round(silent, 1), attempt=self._silent_attempts, **self._health_probe())
        log.warning("microphone sent only silence for %.0f s; reopening audio devices (attempt %d)",
                    silent, self._silent_attempts)
        if self._silent_attempts == 1:
            return False
        self._silent_retry_at = time.monotonic() + SILENT_RETRY_SECONDS
        return bool(audio.silent_recover_command)

    async def _run_recover_command(self):
        command = self.config.audio.silent_recover_command
        log.warning("still silent; running silent_recover_command: %s", command)
        started = time.monotonic()
        returncode, output = None, ""
        try:
            proc = await asyncio.create_subprocess_shell(
                command, cwd=self.config.base_dir,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            )
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), RECOVER_TIMEOUT_SECONDS)
                output = out.decode(locale.getencoding(), errors="replace").strip()
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                output = f"killed after {RECOVER_TIMEOUT_SECONDS:.0f} s"
            returncode = proc.returncode
        except Exception as exc:
            output = f"{type(exc).__name__}: {exc}"
        self.health.emit("silent_recover", returncode=returncode, seconds=round(time.monotonic() - started, 1))
        log.log(logging.INFO if returncode == 0 else logging.WARNING,
                "silent_recover_command exited %s: %s", returncode, output[-500:])

    async def _connection_loop(self):
        delay = 1.0
        while True:
            conn = self._connection_factory(
                self.config.server.websocket_url, self.config.device_id, self.config.client_id,
                self.config.server.access_token, self._on_json, self._on_audio,
            )
            try:
                await conn.connect()
            except Exception as exc:
                log.warning("connect failed: %s; retry in %.0f s", exc, delay)
                await conn.close()
                await asyncio.sleep(delay)
                delay = min(delay * 2, RECONNECT_MAX_DELAY)
                continue
            delay = 1.0
            self.conn = conn
            self.health.emit("connected")
            if self._dialog is None:
                self.state = State.STANDBY
                self.router.set_mode(Mode.WAKE)
            await conn.closed.wait()
            self.conn = None
            self._session_mode({})
            self.health.emit("disconnected")
            self.stats["reconnects"] += 1
            if self._dialog is not None:
                log.warning("connection lost during a conversation; back to standby")
                await self.stop_dialog(notify_server=False)
            self.state = State.CONNECTING

    # ---- mic → server ------------------------------------------------------

    async def _uplink_loop(self):
        while True:
            event = await self._uplink.get()
            try:
                if event.kind == "wake":
                    log.info("wake word: %s", event.data)
                    if self._dialog is None and self.conn is not None:
                        self.start_dialog("wake")
                    else:
                        self.router.set_mode(Mode.WAKE if self._dialog is None else self.router.mode)
                    continue
                if self.conn is None:
                    continue
                if event.kind == "speech_start":
                    log.info("speech start")
                    await self.conn.listen_start("manual")
                    for packet in event.data:
                        await self.conn.send_audio(packet)
                    self._events.put_nowait(event)
                elif event.kind == "audio":
                    for packet in event.data:
                        await self.conn.send_audio(packet)
                elif event.kind == "speech_end":
                    log.info("speech end")
                    await self.conn.listen_stop()
                    self._events.put_nowait(event)
            except ConnectionError:
                pass
            except Exception:
                log.exception("uplink failed for %s", event.kind)

    # ---- server → terminal ---------------------------------------------------

    def _session_mode(self, data):
        exclusive = data.get("exclusive", data.get("mode") == "study") is True
        silence, idle = data.get("silence_ms", 1700), data.get("idle_timeout_s", 55)
        valid = exclusive and type(silence) is int and type(idle) is int
        self.config.vad.min_silence_ms = max(300, min(3000, silence)) if valid else self._normal_silence
        self.config.session.idle_timeout_s = max(5, min(120, idle)) if valid else self._normal_idle

    def _on_json(self, data: dict):
        kind = data.get("type")
        if kind == "session_mode":
            self._session_mode(data)
        elif kind == "stt":
            text = data.get("text", "")
            self._exclusive_turn = bool(data.get("exclusive", data.get("study")))
            self.stats["last_stt"] = "" if self._exclusive_turn else text
            if self._exclusive_turn:
                self.stats["last_reply"] = ""
            word = None
            if self._dialog is not None and not self._exclusive_turn:
                word = match_exit_words(text, self.config.session.exit_words, self.config.wake.keywords)
            if word:
                # The server answers it anyway, right after this message: don't play that.
                self._drop_reply_until = time.monotonic() + EXIT_DROP_SECONDS
            self._events.put_nowait(Event("exit" if word else "stt", text))
        elif kind == "tts":
            state = data.get("state")
            if time.monotonic() < self._drop_reply_until:
                if state == "stop":
                    self._drop_reply_until = 0.0
                log.debug("dropped tts %s after an exit word", state)
                return
            if state == "start":
                self._decoder.reset()
                self._accept_audio = True
                self.stats["last_reply"] = ""
                if self._dialog is None:
                    self.start_dialog("server")
                self._events.put_nowait(Event("tts_start"))
            elif state == "sentence_start":
                text = data.get("text", "")
                if text and not self._exclusive_turn:
                    self.stats["last_reply"] += text
            elif state == "stop":
                self._events.put_nowait(Event("tts_stop"))
        elif kind not in ("llm", "pong"):
            log.debug("server message type: %s", kind)

    def _on_audio(self, packet: bytes):
        if not self._accept_audio:
            return
        if "first_audio" not in self._turn:
            self._turn["first_audio"] = time.monotonic()
        try:
            self.speaker.feed(self._decoder.decode(packet))
        except Exception:
            log.exception("decoding server audio failed")

    # ---- conversation ------------------------------------------------------

    def start_dialog(self, trigger: str, text: str = ""):
        previous = self._dialog
        self._dialog = asyncio.create_task(self._dialog_run(trigger, text, previous), name=f"dialog-{trigger}")

    async def stop_dialog(self, notify_server: bool = True):
        task, self._dialog = self._dialog, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._accept_audio = False
        self.speaker.flush()
        if notify_server and self.conn is not None:
            try:
                await self.conn.abort()
            except ConnectionError:
                pass
        self.state = State.STANDBY if self.conn is not None else State.CONNECTING
        self.router.set_mode(Mode.WAKE)

    async def _wait(self, kinds, timeout):
        """Next event of the given kinds; None on timeout. Other events are dropped."""
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            try:
                event = await asyncio.wait_for(self._events.get(), remaining)
            except asyncio.TimeoutError:
                return None
            if event.kind in kinds:
                return event
            log.debug("ignored %s while waiting for %s", event.kind, kinds)

    def _drain_events(self):
        while not self._events.empty():
            self._events.get_nowait()

    async def _play_prompt(self, name):
        self.router.set_mode(Mode.OFF)
        samples, rate = self._prompts[name]
        self.speaker.play(samples, rate)
        await self.speaker.drained()
        await self._guard()

    async def _guard(self):
        """Let the speaker's echo die out before listening (audio is kept as pre-roll)."""
        self.router.set_mode(Mode.GUARD)
        await asyncio.sleep(self.config.session.tts_end_guard_ms / 1000)

    async def _dialog_run(self, trigger, text, previous):
        if previous is not None and not previous.done():
            previous.cancel()
            await asyncio.gather(previous, return_exceptions=True)
        session = self.config.session
        me = asyncio.current_task()
        try:
            self.router.set_mode(Mode.OFF)
            if trigger != "server":
                self._drain_events()
                self._accept_audio = False
                self._drop_reply_until = 0.0
                self.speaker.flush()
            if trigger in ("wake", "manual"):
                await self._play_prompt("wake")
            if trigger == "text":
                if self.conn is None:
                    log.warning("not connected; dropped text request")
                    return
                self._turn = {"speech_end": time.monotonic()}
                self.state = State.THINKING
                await self.conn.listen_detect(text)
                await self._await_reply()
            elif trigger == "server":
                self._turn = {"speech_end": time.monotonic()}
                await self._await_reply(started=True)
            while True:
                self.state = State.AWAKE
                self.router.set_mode(Mode.WAIT_SPEECH)
                event = await self._wait({"speech_start", "tts_start"}, session.idle_timeout_s)
                if event is None:
                    log.info(
                        "no speech for %.0f s; standby (max speech prob %.2f, mic peak %.1f dBFS)",
                        session.idle_timeout_s, self.router.speech_max_prob,
                        20 * np.log10(max(self.router.peak, 1e-9)),
                    )
                    await self._play_prompt("goodbye")
                    break
                if event.kind == "tts_start":
                    # A late answer arrived before the user spoke again: play it.
                    self.router.set_mode(Mode.OFF)
                    self._turn = {"speech_end": event.at}
                    await self._await_reply(started=True)
                    continue
                self.state = State.LISTENING
                if await self._wait({"speech_end"}, self.config.vad.max_utterance_s + 5) is None:
                    log.warning("utterance did not end; standby")
                    break
                self._turn = {"speech_end": time.monotonic()}
                self.state = State.THINKING
                result = await self._await_reply()
                if result == "exit":
                    log.info("exit word; standby")
                    self._accept_audio = False
                    self.speaker.flush()
                    if self.conn is not None:
                        try:
                            await self.conn.abort()
                        except ConnectionError:
                            pass  # the server closes the connection on 退出 itself
                    await self._play_prompt("goodbye")
                    break
                if result == "no_reply":
                    await self._play_prompt("no_reply")
        finally:
            self._accept_audio = False
            if self._dialog is me:
                self._dialog = None
                self.state = State.STANDBY if self.conn is not None else State.CONNECTING
                self.router.set_mode(Mode.WAKE)

    async def _await_reply(self, started=False) -> str:
        session = self.config.session
        if not started:
            event = await self._wait({"stt", "tts_start", "exit"}, session.no_reply_timeout_s)
            if event is None:
                log.info("no recognition result")
                return "no_reply"
            if event.kind == "exit":
                return "exit"
            if event.kind == "stt":
                self._turn["stt"] = event.at
                if await self._wait({"tts_start"}, session.reply_timeout_s) is None:
                    log.warning("no reply within %.0f s", session.reply_timeout_s)
                    return "timeout"
        self._turn["tts_start"] = time.monotonic()
        self.state = State.SPEAKING
        stopped = await self._wait({"tts_stop"}, session.reply_timeout_s)
        self.speaker.end_stream()
        await self.speaker.drained()
        self._turn["played"] = time.monotonic()
        self._record_turn()
        await self._guard()
        return "answered" if stopped else "timeout"

    def _record_turn(self):
        start = self._turn.get("speech_end")
        if start is None:
            return
        self.stats["turns"] += 1
        self.stats["last_turn"] = {
            key: round(value - start, 3) for key, value in self._turn.items() if key != "speech_end"
        }
        log.info("turn timings (s after speech end): %s", self.stats["last_turn"])

    def status(self) -> dict:
        return {
            "name": self.config.name,
            "device_id": self.config.device_id,
            "state": self.state,
            "mode": self.router.mode,
            "connected": self.conn is not None and self.conn.is_open,
            "audio_ok": self._audio_ok,
            "mic_silent_s": round(getattr(self.mic, "silent_s", 0.0), 1),
            "audio_health": self.health.peek(),
            "mic": getattr(self.mic, "name", ""),
            "speaker": self.speaker.name,
            "playback_underruns": getattr(self.speaker, "underruns", 0),
            **self.stats,
        }
