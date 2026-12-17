"""Local, trusted plugin catalog. Factories receive only their own services."""

import json
import os
from ..runtime import Manifest, Runtime
from .english import SPEC, English, matches


def build(service, settings=None):
    runtime = Runtime()
    runtime.register(
        SPEC,
        lambda: English(service),
        match=matches,
        enabled=service is not None,
        grants=("storage.private",),
    )
    if settings is None:
        try:
            settings = json.loads(os.getenv("XIAOQI_APPS") or "{}")
        except ValueError:
            settings = {}
    install(runtime, settings if isinstance(settings, dict) else {})
    return runtime


def install(runtime, settings):
    """Manifest comes from reviewed source. Household config cannot select arbitrary imports."""
    from dataclasses import replace
    from importlib import import_module
    from pathlib import Path
    import json
    import logging

    try:
        manifests = json.loads(Path(__file__).with_name("installed.json").read_text())
        if not isinstance(manifests, list):
            raise ValueError("expected array")
    except (OSError, ValueError):
        logging.getLogger(__name__).error("Cannot load optional application catalog")
        return
    for manifest in manifests:
        try:
            spec = Manifest(**manifest)
            if not isinstance(spec.id, str) or not spec.id.isidentifier():
                raise ValueError("invalid plugin id")
            config = settings.get(spec.id, {})
            if not isinstance(config, dict):
                config = {}

            def scope(name, config=config):
                values = config.get(name, [])
                if not isinstance(values, list) or not all(
                    isinstance(v, str) for v in values
                ):
                    return ()
                return tuple(values)

            spec = replace(spec, devices=scope("devices"), chats=scope("chats"))

            def create(spec=spec, config=config):
                module = import_module("." + spec.id, __package__)
                return module.build(config.get("options", {}))

            runtime.register(
                spec,
                create,
                enabled=config.get("enabled") is True,
                grants=scope("grants"),
            )
        except (TypeError, ValueError, AttributeError) as exc:
            logging.getLogger(__name__).error(
                "Rejected plugin manifest (%s)", type(exc).__name__
            )
