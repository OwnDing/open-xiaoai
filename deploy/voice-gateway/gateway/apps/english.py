"""Adapter around the existing SQLite-backed curriculum."""

import os

from ..commands import request
from ..runtime import InteractionProfile, Manifest, Reply
from ..study.engine import END, TTL, intent, plain

SPEC = Manifest(
    "english",
    ("开始英语学习", "继续学英语"),
    TTL,
    speaker_hint=True,
    handles_exit=True,
    requires=("storage.private",),
    emits=("english.lesson.completed.v1",),
)


def matches(text):
    return intent(text) or any(
        request(plain(text)).startswith(word) for word in END if word != "退出"
    )


class English:
    def __init__(self, service):
        self.service = service

    @staticmethod
    def profile(silence=1600, rate=0):
        return InteractionProfile(
            silence,
            audio_mode="server_audio"
            if os.getenv("STUDY_XIAOMI_AUDIO") == "1"
            else "default",
            language="mixed",
            rate=rate,
            voices=(
                ("en", os.getenv("STUDY_EN_VOICE") or "en-US-JennyNeural"),
                ("zh", os.getenv("STUDY_ZH_VOICE") or "zh-CN-XiaoxiaoNeural"),
            ),
        )

    def warm_profile(self, device):
        if os.getenv("STUDY_XIAOMI_AUDIO") != "1":
            return None
        for settings in self.service.profiles.values():
            if device and device.lower() in [
                d.lower() for d in settings.get("devices", [])
            ]:
                return self.profile(rate=-15 if settings.get("child") else 0)
        return None

    async def handle(self, turn, state):
        text = turn.text
        tail = False
        cmd = request(plain(text))
        for word in sorted(END - {"退出"}, key=len, reverse=True):
            if cmd.startswith(word) and cmd != word:
                text, tail = word, True
                break
        service = self.service
        person = service.bindings.get(turn.key)
        if turn.source == "qq":
            try:
                result = await service.qq_turn(turn.key, turn.device, text)
            except PermissionError:
                return Reply(
                    "无权访问。", turn.key in service.engine.sessions, denied=True
                )
        else:
            result = await service.voice(turn.key, turn.device, text, turn.speaker)
        profile = self.profile(result.silence, result.rate)
        events = (
            (("english.lesson.completed.v1", {"profile": person}),)
            if result.completed and person
            else ()
        )
        return Reply(
            result.text + ("其他指令请再说一次。" if tail else ""),
            result.active,
            card=result.card,
            profile=profile,
            events=events,
        )

    async def close(self, key, reason):
        self.service.forget(key)
