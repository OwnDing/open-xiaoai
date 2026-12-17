"""Account bindings are trusted configuration. Acoustic evidence is only a hint."""

from dataclasses import dataclass
import time


@dataclass(frozen=True)
class Evidence:
    turn_id: str
    subject: str
    observed_at: float
    expires_at: float
    source: str = "voiceprint"
    status: str = "fresh"

    @classmethod
    def from_decision(cls, turn_id, decision, now=None):
        # feat/voiceprint Decision.summary explicitly distinguishes carried matches.
        now = time.time() if now is None else now
        subject = (decision.get("member") or {}).get("id")
        if (
            not subject
            or decision.get("fresh") is not True
            or decision.get("decided_by") not in ("voice", "voice_short")
        ):
            return None
        return cls(turn_id, str(subject), now, now + 2)


class Household:
    def __init__(self, members=None):
        self.members = members or {}
        self.by_chat = {}
        self.by_voice = {}
        for mid, profile in self.members.items():
            for field, index in (("qq", self.by_chat), ("voiceprints", self.by_voice)):
                for subject in profile.get(field, []):
                    if (
                        not mid
                        or not isinstance(subject, str)
                        or not subject
                        or subject in index
                    ):
                        raise ValueError("ambiguous member binding")
                    index[subject] = mid

    def hint(self, evidence, turn_id, device, now=None):
        now = time.time() if now is None else now
        if (
            not isinstance(evidence, Evidence)
            or evidence.source != "voiceprint"
            or evidence.turn_id != turn_id
            or evidence.status != "fresh"
            or not evidence.observed_at <= now < evidence.expires_at
        ):
            return ""
        mid = self.by_voice.get(evidence.subject)
        profile = self.members.get(mid, {})
        if device not in profile.get("devices", []):
            return ""
        return profile.get("study", "")

    def can_report(self, viewer, subject):
        return bool(
            viewer in self.members
            and subject in self.members
            and (
                viewer == subject
                or viewer in self.members[subject].get("guardians", [])
            )
        )
