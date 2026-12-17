"""Xiaozhi v1 compatibility lives here, including the legacy study flag."""

from .runtime import InteractionProfile


def transcript(text):
    return {"type": "stt", "text": text, "study": True, "exclusive": True}


def mode(active=False, profile=InteractionProfile()):
    if not active:
        return {"type": "session_mode", "mode": "normal"}
    return {
        "type": "session_mode",
        "mode": "study",
        "exclusive": True,
        "silence_ms": min(3000, max(300, profile.silence_ms)),
        "idle_timeout_s": min(120, max(5, profile.idle_timeout_s)),
        "exit_policy": profile.exit_policy,
        "audio_mode": profile.audio_mode,
        "language": profile.language,
    }
