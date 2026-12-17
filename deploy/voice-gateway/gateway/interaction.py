"""Xiaozhi v1 compatibility lives here, including the legacy study flag."""


def transcript(text, generic=False):
    data = {"type": "stt", "text": text, "exclusive": True}
    if not generic:
        data["study"] = True
    return data


def mode(active=False, profile=None, generic=False):
    if not active or not profile:
        return {"type": "session_mode", "mode": "normal"}
    return {
        "type": "session_mode",
        "mode": "activity" if generic else "study",
        "exclusive": True,
        "silence_ms": min(3000, max(300, profile.silence_ms)),
        "idle_timeout_s": min(120, max(5, profile.idle_timeout_s)),
        "exit_policy": profile.exit_policy,
        "audio_mode": profile.audio_mode,
        "language": profile.language,
    }
