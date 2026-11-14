#!/bin/bash
# 构建 SMAppService 宿主 App 并注册后台项。仅面向 macOS。
#
# 这个 .app 不是守护进程本体：它不常驻、不显示图标（LSUIElement），只在
# 注册/注销时被调起。真正干活的是 background-launchers 里的入口脚本 + worker。
# 但后台项的「户口」挂在这个 app bundle 上，删掉它登录项就失效了。
#
# 用法：先 ./configure.sh（可选），再 ./build-registrar-app.sh
set -euo pipefail
cd "$(dirname "$0")"

APP="$HOME/Applications/Clash守护定时.app"
CONTENTS="$APP/Contents"
PLIST="$CONTENTS/Library/LaunchAgents/com.clashguard.agent.plist"
TEMPLATE="templates/com.clashguard.agent.plist.example"
LAUNCHER="$HOME/.local/share/background-launchers/Clash守护定时"

command -v swiftc >/dev/null 2>&1 || {
  echo "缺少 swiftc，请先安装 Xcode Command Line Tools: xcode-select --install" >&2
  exit 1
}
[[ -f "$TEMPLATE" ]] || { echo "缺少 $TEMPLATE" >&2; exit 1; }

PROFILES="$HOME/Library/Application Support/io.github.clash-verge-rev.clash-verge-rev/profiles.yaml"
[[ -f "$PROFILES" ]] || { echo "找不到 $PROFILES" >&2; exit 1; }
PROFILE_UID=$(awk '/^current:/{print $2; exit}' "$PROFILES")
[[ -n "$PROFILE_UID" ]] || { echo "profiles.yaml 中没有 current 条目" >&2; exit 1; }

mkdir -p "$CONTENTS/MacOS" "$CONTENTS/Library/LaunchAgents" \
         "$(dirname "$LAUNCHER")" "$HOME/.local/share/clash-guard-state"

# launchd 实际执行的入口（plist 的 ProgramArguments 指向这里）
cat > "$LAUNCHER" <<EOF
#!/bin/bash
exec "/usr/bin/python3" "$HOME/.local/share/clash-guard/clash-guard-worker.py" "\$@"
EOF
chmod +x "$LAUNCHER"

echo "编译 registrar ..."
swiftc clash-guard-registrar.swift -o "$CONTENTS/MacOS/registrar"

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

echo "生成 LaunchAgent plist（绑定 profile UID: $PROFILE_UID）..."
/usr/bin/python3 - "$TEMPLATE" "$PLIST" "$HOME" "$PROFILE_UID" <<'PY'
import sys
from pathlib import Path
src, dst, home, uid = sys.argv[1:]
text = Path(src).read_text(encoding="utf-8")
text = text.replace("__HOME__", home).replace("YOUR_PROFILE_UID", uid)
Path(dst).write_text(text, encoding="utf-8")
PY

# 关键：CodeResources 会记录 bundle 内 plist 的 hash。改过 plist 必须重签名，
# 否则 codesign -vv 报 sealed resource invalid，SMAppService 可能拒绝注册。
echo "ad-hoc 签名 ..."
codesign -f -s - --identifier com.clashguard.agent "$APP"
codesign -vv "$APP"

REG="$CONTENTS/MacOS/registrar"
if "$REG" status 2>/dev/null | grep -q 'enabled'; then
  echo "后台项已注册，先注销再重新注册 ..."
  "$REG" unregister || true
fi
"$REG" register

echo
echo "完成。核对实际生效的间隔："
echo "  launchctl print gui/\$(id -u)/com.clashguard.agent | grep 'run interval'"
echo "  $HOME/.local/share/clash-guard/clash-guard-ctl.sh 状态"
