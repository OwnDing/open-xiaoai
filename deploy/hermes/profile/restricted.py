"""Generate a separate, restricted profile offline without touching the live Hermes home."""

import sys
from pathlib import Path
import yaml


def restrict(config, path):
    disabled = config["agent"]["disabled_toolsets"]
    for name in ("homeassistant", "cronjob", "web", "send_message"):
        if name not in disabled:
            disabled.append(name)
    for platform, tools in config["platform_toolsets"].items():
        config["platform_toolsets"][platform] = [
            name for name in tools if name not in disabled
        ]
    for server in config["mcp_servers"].values():
        server.setdefault("env", {})["XIAOQI_POLICY"] = path
    return config


if __name__ == "__main__":
    print(
        yaml.safe_dump(
            restrict(yaml.safe_load(Path(sys.argv[1]).read_text()), sys.argv[2]),
            allow_unicode=True,
            sort_keys=False,
        )
    )
