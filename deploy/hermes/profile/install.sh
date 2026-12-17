#!/bin/sh
# Copy the tracked voice-profile files into the Hermes data volume.
# This container is dedicated to the speaker, so its default Hermes home
# (/opt/data) is the "xiaoqi-home" profile.
# Run through: docker compose run --rm --entrypoint sh hermes /seed/profile/install.sh
set -eu

HOME_DIR=/opt/data
mkdir -p "$HOME_DIR/skills"
# Never seed Hermes' bundled skill catalog: it would bloat every voice prompt.
touch "$HOME_DIR/.no-bundled-skills"
cp /seed/profile/config.yaml "$HOME_DIR/config.yaml"
cp /seed/profile/SOUL.md "$HOME_DIR/SOUL.md"
cp -R /seed/profile/skills/. "$HOME_DIR/skills/"
# MCP servers (config.yaml mcp_servers): voice-taught scenes and linkages,
# device history and the TV (home_history and tv_control import home_rules' HA
# client) and music.
mkdir -p "$HOME_DIR/mcp"
if [ -n "${STUDY_REPORT_TOKEN:-}" ]; then
    sed '/^mcp_servers:$/r /seed/profile/mcp/study_coach/config.fragment' \
        /seed/profile/config.yaml > "$HOME_DIR/config.yaml"
fi
if [ -n "${XIAOQI_POLICY:-}" ]; then
    /opt/hermes/.venv/bin/python /seed/profile/restricted.py "$HOME_DIR/config.yaml" "$XIAOQI_POLICY" > "$HOME_DIR/config.restricted"
    mv "$HOME_DIR/config.restricted" "$HOME_DIR/config.yaml"
fi
for server in home_rules home_history xiaoqi_music tv_control study_coach; do
    rm -rf "$HOME_DIR/mcp/$server"
    cp -R "/seed/profile/mcp/$server" "$HOME_DIR/mcp/"
done
# QQ text chats through the speaker's tool-call guard (config.yaml plugins.enabled):
# the plugin plus the xiaozhi provider it runs (mounted at /seed/xiaozhi-provider).
mkdir -p "$HOME_DIR/plugins"
rm -rf "$HOME_DIR/plugins/qq_guard"
cp -R /seed/profile/plugins/qq_guard "$HOME_DIR/plugins/"
cp /seed/xiaozhi-provider/hermes.py "$HOME_DIR/plugins/qq_guard/hermes.py"
chown -R 10000:10000 "$HOME_DIR"
echo "Installed xiaoqi-home profile files into $HOME_DIR"
