#!/usr/bin/env bash
# Local substitutes only. All subprocesses run without deployment variables.
set -euo pipefail
cd "$(dirname "$0")/.."
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
python_bin="$(command -v "${PYTHON:-python}")"
run_python() {
    env -i PATH="$PATH" HOME="$tmp" LANG=en_US.UTF-8 TZ=Asia/Shanghai CLI=true \
        DYLD_FALLBACK_LIBRARY_PATH="${DYLD_FALLBACK_LIBRARY_PATH:-/opt/homebrew/lib:/usr/local/lib:/usr/lib}" \
        LOG_LEVEL=WARNING PYTHONDONTWRITEBYTECODE=1 "$python_bin" "$@"
}
suite() {
    echo "=== $1"
    (cd "$1" && run_python -m unittest discover -s "$2") 2>&1 | tee "$tmp/out"
    grep -Eq '^Ran [1-9][0-9]* tests?' "$tmp/out"
}
# Install the tutorial application into a disposable copy, directly from the published snippets.
run_python - "$tmp" <<'PYDEMO'
import json, re, shutil, sys
from pathlib import Path
src=Path("deploy/voice-gateway/gateway")
dest=Path(sys.argv[1])/"sample"
shutil.copytree(src,dest/"gateway",ignore=shutil.ignore_patterns("__pycache__"))
blocks=re.findall(r"```(python|json)\n(.*?)\n```",Path("docs/v2-plugins.md").read_text(),re.S)
(_,plugin),(_,manifest),(_,test)=blocks
app=dest/"gateway/apps/riddle"
app.mkdir()
(app/"__init__.py").write_text(plugin)
catalog=app.parent/"installed.json"
catalog.write_text(json.dumps([*json.loads(catalog.read_text()),json.loads(manifest)]))
(dest/"test_riddle.py").write_text(test)
PYDEMO
suite "$tmp/sample" .
suite deploy/voice-gateway tests
suite deploy/hermes .
suite deploy/hermes/xiaozhi-provider .
suite deploy/hermes/profile/mcp .
# Exercise the restricted profile's actual tool registrations with a fake transport.
(cd deploy/hermes/profile/mcp && run_python - <<'PY'
import os
from pathlib import Path
from unittest.mock import patch
os.environ.update(XIAOQI_POLICY=str(Path("../policy.example.json").resolve()), HASS_URL="http://ha.invalid", HASS_TOKEN="demo")
from home_rules import server
with patch("urllib.request.urlopen") as io:
    assert server.ha_call_service("lock.demo","unlock")["status"]=="denied"
    assert not server.home_rule_confirm()["ok"]
    assert not server.home_rule_save("scene","demo",[])["ok"]
    assert not server.home_rule_delete("demo")["ok"]
    assert server.ha_get_state("light.de")["status"]=="denied"
    io.assert_not_called()
    io.return_value.__enter__.return_value.read.return_value=b"[]"
    assert server.ha_call_service("light.demo","turn_on")["status"]=="accepted"
    io.assert_called_once()
PY
)
# Keep model and extension symlinks out of the source checkout.
bridge=examples/xiaozhi
cp -R "$bridge"/{xiaozhi,tests,config.py,main.py} "$tmp/"
if [[ ! -f "$tmp/xiaozhi/models/silero_vad.onnx" ]]; then
    model="${SILERO_MODEL:-$(run_python -c 'from importlib.util import find_spec; from pathlib import Path; print(Path(find_spec("silero_vad").origin).parent/"data/silero_vad.onnx")')}"
    test -f "$model"
    ln -s "$model" "$tmp/xiaozhi/models/silero_vad.onnx"
fi
if [[ -f "$bridge/target/debug/libopen_xiaoai_server.dylib" ]]; then
    ln -s "$PWD/$bridge/target/debug/libopen_xiaoai_server.dylib" "$tmp/open_xiaoai_server.so"
fi
suite "$tmp" tests
(cd examples/voice-terminal && run_python -m pytest -q)
(cd deploy/voice-gateway && run_python -m gateway.demo && run_python tests/bench_turn.py)
