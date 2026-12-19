#!/bin/bash
# 构建 SMAppService 宿主 App 并注册后台项。仅面向 macOS。
#
# 这个 .app 不是守护进程本体：它不常驻、不显示图标（LSUIElement），只在
# 注册/注销时被调起。真正干活的是 background-launchers 里的入口脚本 + worker。
# 但后台项的「户口」挂在这个 app bundle 上，删掉它登录项就失效了。
#
# 安装入口：/usr/bin/python3 -B install.py
set -euo pipefail
cd "$(dirname "$0")"

APP="$HOME/Applications/Clash守护定时.app"
CONTENTS="$APP/Contents"
PLIST="$CONTENTS/Library/LaunchAgents/com.clashguard.agent.plist"
TEMPLATE="templates/com.clashguard.agent.plist.example"
LAUNCHER="$HOME/.local/share/background-launchers/Clash守护定时"

SUBSCRIPTION=$(/usr/bin/python3 -B clash_guard_profile.py --subscription)
STAGED=$(mktemp -d)
trap 'rm -rf "$STAGED"' EXIT

/usr/bin/python3 - "$TEMPLATE" "$STAGED/agent.plist" "$HOME" "$SUBSCRIPTION" <<'PYPLIST'
import plistlib, sys
from pathlib import Path
source, target, home, watch = sys.argv[1:]
data = plistlib.loads(Path(source).read_bytes())
data["WatchPaths"] = [watch]
data["ProgramArguments"][0] = data["ProgramArguments"][0].replace("__HOME__", home)
for key in ("StandardOutPath", "StandardErrorPath"):
    data[key] = data[key].replace("__HOME__", home)
Path(target).write_bytes(plistlib.dumps(data))
PYPLIST

mkdir -p "$(dirname "$LAUNCHER")" "$HOME/.local/share/clash-guard-state"
# launchd 实际执行的入口（plist 的 ProgramArguments 指向这里）
cat > "$STAGED/launcher" <<'EOF'
#!/bin/bash
exec /usr/bin/python3 -B "$HOME/.local/share/clash-guard/clash-guard-worker.py" "$@"
EOF
install -m 755 "$STAGED/launcher" "$LAUNCHER"

REG="$CONTENTS/MacOS/registrar"
if [[ -x "$REG" && -f "$PLIST" ]] && codesign --verify "$APP" &&
   /usr/bin/python3 -c 'import plistlib, sys; a, b = (plistlib.load(open(p, "rb")) for p in sys.argv[1:]); sys.exit(a != b)' "$PLIST" "$STAGED/agent.plist"; then
  STATUS=$("$REG" status)
  if [[ "$STATUS" == *'enabled(1)'* ]]; then
    echo "后台项已启用"
    exit 0
  fi
  if [[ "$STATUS" == *'requiresApproval(2)'* ]]; then
    echo "请在「系统设置 → 通用 → 登录项与扩展」中启用 Clash 守护定时" >&2
    exit 1
  fi
else
  command -v swiftc >/dev/null 2>&1 || {
    echo "缺少 swiftc，请先安装 Xcode Command Line Tools: xcode-select --install" >&2
    exit 1
  }
  echo "编译 registrar ..."
  swiftc clash-guard-registrar.swift -o "$STAGED/registrar"
  if [[ -x "$REG" ]] && "$REG" status 2>/dev/null | grep -Fq 'enabled(1)'; then
    "$REG" unregister
  fi
  mkdir -p "$CONTENTS/MacOS" "$CONTENTS/Library/LaunchAgents"
  install -m 755 "$STAGED/registrar" "$REG"
  cp "$STAGED/agent.plist" "$PLIST"
  echo "生成 Info.plist ..."
  /usr/bin/python3 - "$CONTENTS/Info.plist" <<'PY'
import plistlib, sys
from pathlib import Path
info = {
    "CFBundleDisplayName": "Clash守护定时",
    "CFBundleExecutable": "registrar",
    "CFBundleIdentifier": "com.clashguard.agent",
    "CFBundleName": "Clash守护定时",
    "CFBundlePackageType": "APPL",
    "CFBundleShortVersionString": "1.0",
    "CFBundleVersion": "1",
    "LSMinimumSystemVersion": "13.0",
    "LSUIElement": True,
}
Path(sys.argv[1]).write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_XML, sort_keys=False))
PY

  codesign -f -s - --identifier com.clashguard.agent "$APP"
  codesign --verify --verbose=2 "$APP"
fi

"$REG" register
STATUS=$("$REG" status)
if [[ "$STATUS" != *'enabled(1)'* ]]; then
  echo "$STATUS。请在「系统设置 → 通用 → 登录项与扩展」中检查 Clash 守护定时" >&2
  exit 1
fi
