#!/bin/bash
# Native distribution registration. Run as the interactive user after staging core.
set -euo pipefail
cd "$(dirname "$0")"
sub=${1:?subscription required}; work=${CLASH_GUARD_WORK:-"$HOME/.local/share/clash-guard"}; state=${CLASH_GUARD_STATE:-"$HOME/.local/share/clash-guard-state"}
app="$HOME/Applications/Clash守护定时.app"; launcher="$HOME/.local/share/background-launchers/Clash守护定时"; reg="$app/Contents/MacOS/registrar"; agent="$app/Contents/Library/LaunchAgents/com.clashguard.agent.plist"
stage=$(mktemp -d); trap 'rm -r "$stage"' EXIT
mkdir -p "$(dirname "$launcher")" "$state" "$work"
cp templates/com.clashguard.agent.plist.example "$stage/agent.plist"
/usr/bin/plutil -replace WatchPaths -xml '<array/>' "$stage/agent.plist"
/usr/bin/plutil -insert WatchPaths.0 -string "$sub" "$stage/agent.plist"
/usr/bin/plutil -replace ProgramArguments -xml '<array/>' "$stage/agent.plist"
/usr/bin/plutil -insert ProgramArguments.0 -string "$launcher" "$stage/agent.plist"
/usr/bin/plutil -replace StandardOutPath -string "$state/guard.out.log" "$stage/agent.plist"
/usr/bin/plutil -replace StandardErrorPath -string "$state/guard.err.log" "$stage/agent.plist"
printf '#!/bin/bash\nexec %q %q %q\n' "$work/guard-worker" "$sub" "$work/guard-core" > "$stage/launcher"
install -m 755 "$stage/launcher" "$launcher.new"; mv -f "$launcher.new" "$launcher"
# Install a separate, discoverable uninstaller before the already-registered fast path.
un="$HOME/Applications/卸载 Clash Guard.app"; mkdir -p "$HOME/Applications"
if [[ -e "$un" || -L "$un" ]]; then
  [[ ! -L "$un" && $(/usr/bin/plutil -extract CFBundleIdentifier raw -o - "$un/Contents/Info.plist") == com.clashguard.uninstaller ]] || { echo '卸载应用名称已被占用，未覆盖。' >&2; exit 1; }
fi
/usr/bin/ditto '卸载 Clash Guard.app' "$stage/卸载 Clash Guard.app"
/usr/bin/codesign --verify --deep --strict "$stage/卸载 Clash Guard.app"
if [[ -d "$un" ]]; then mv "$un" "$stage/previous.app"; fi
if ! mv "$stage/卸载 Clash Guard.app" "$un"; then [[ ! -d "$stage/previous.app" ]] || mv "$stage/previous.app" "$un"; exit 1; fi
if [[ -x "$reg" && -f "$agent" ]] && cmp -s "$stage/agent.plist" "$agent" && codesign --verify "$app"; then
  status=$("$reg" status); case "$status" in *'enabled(1)'*) exit 0;; *'requiresApproval(2)'*) echo "$status" >&2; exit 1;; esac
else
  if [[ -x "$reg" && $("$reg" status) == *'enabled(1)'* ]]; then "$reg" unregister; fi
  mkdir -p "$(dirname "$agent")" "$(dirname "$reg")"
  install -m 755 bin/registrar "$reg"; cp "$stage/agent.plist" "$agent"
  /usr/bin/plutil -create xml1 "$stage/Info.plist"
  for kv in 'CFBundleIdentifier=com.clashguard.agent' 'CFBundleExecutable=registrar' 'CFBundleName=Clash守护定时' 'CFBundleDisplayName=Clash守护定时' 'CFBundlePackageType=APPL' 'CFBundleVersion=2' 'CFBundleShortVersionString=2.0' 'LSMinimumSystemVersion=13.0'; do /usr/bin/plutil -insert "${kv%%=*}" -string "${kv#*=}" "$stage/Info.plist"; done
  /usr/bin/plutil -insert LSUIElement -bool YES "$stage/Info.plist"; cp "$stage/Info.plist" "$app/Contents/Info.plist"
  codesign --force --sign - --identifier com.clashguard.agent "$app"; codesign --verify "$app"
fi
"$reg" register; status=$("$reg" status); [[ $status == *'enabled(1)'* ]] || { echo "$status" >&2; exit 1; }
