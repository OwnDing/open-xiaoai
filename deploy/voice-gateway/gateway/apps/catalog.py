"""Local, trusted plugin catalog. Factories receive only their own services."""

from ..runtime import Runtime
from .english import SPEC, English, matches


def build(service):
    runtime = Runtime()
    runtime.register(
        SPEC,
        lambda: English(service),
        match=matches,
        enabled=service is not None,
        grants=("storage.private",),
    )
    return runtime
