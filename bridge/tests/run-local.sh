#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
work=$(mktemp -d /tmp/alice-bridge.XXXXXXXX)
trap 'rm -rf "$work"' EXIT
cp -R napcat-plugin "$work/"
cp tests/smoke.mjs "$work/"
python3 - "$work" <<'PY'
import sys
from pathlib import Path
folder=Path(sys.argv[1])
p=folder/"napcat-plugin/index.mjs"
p.write_text(p.read_text().replace("/app/napcat/logs/.alice-call/control.sock",str(folder/"control.sock")))
p=folder/"napcat-plugin/controller.mjs"
p.write_text(p.read_text().replace("platform = process.platform, arch = process.arch","platform = 'linux', arch = 'x64'"))
PY
node --test --test-name-pattern="(explicit local bootstrap|Accept separates|no auto-answer|diagnostics mode|native group notifications|group join requires|expired, replayed|group Quit ACK|group invitation|native health|restart resets|concurrent.*invite|incoming call during)" tests/*.test.mjs
cd "$work"
KOISHI_RTC_QQ_BRIDGE_TOKEN_FILE="$PWD/fake-token" node smoke.mjs
