#!/bin/bash
# Finder entry point. Everything runs as the logged-in user.
set -eu
cd "$(dirname "$0")/payload"
fail() { echo "安装未完成：$*" >&2; exit 1; }
[[ $(id -u) != 0 ]] || fail '请用当前登录用户安装，不要使用 sudo。'
[[ $(sw_vers -productVersion | cut -d. -f1) -ge 13 ]] || fail '需要 macOS 13 或更高版本。'
verge=${CLASH_VERGE_DIR:-"$HOME/Library/Application Support/io.github.clash-verge-rev.clash-verge-rev"}
[[ -f "$verge/profiles.yaml" ]] || fail '请先打开 Clash Verge Rev，下载远程订阅并绑定空的 Script 扩展，再双击安装。'
/usr/bin/ruby -ryaml -rjson -e 'exit 0' || fail '需要可用的系统 Ruby（含 YAML 和 JSON）。'
root="$HOME/.local/share/clash-guard-runtimes"
mkdir -p "$root"
tmp=$(mktemp -d "$root/.install.XXXXXXXX")
trap 'rm -r "$tmp"' EXIT
case $(uname -m) in
  arm64) pa=aarch64; na=arm64; ph=d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8; nh=3c50870c74752340f1413be9b5005f1b1d71dbbe8e1a890a9425568614a75b5b;;
  x86_64) pa=x86_64; na=x64; ph=f42a1c210e73a27dcbecb5bafc0ef6733b5d9f2606c73fc714ecef3e3428cfc0; nh=c31d8e8e0312aa534472f9bbc08745cc00df11ec32038a29a52c34a486478741;;
  *) fail '不支持此处理器';;
esac
fetch() {
  echo "正在获取 $1（校验通过后才解包）…"
  /usr/bin/curl --proto '=https' --proto-redir '=https' -fLsS --retry 2 --connect-timeout 15 --max-time 300 "$2" -o "$tmp/$1.tgz"
  (cd "$tmp" && printf '%s  %s.tgz\n' "$3" "$1" | /usr/bin/shasum -a 256 -c -)
  mkdir "$tmp/$1"
  /usr/bin/tar -xzf "$tmp/$1.tgz" -C "$tmp/$1" --strip-components 1
  [[ ! -e "$root/$1" ]] || fail "运行时目录已存在但不可用：$root/$1；未覆盖。"
  mv "$tmp/$1" "$root/$1"
}
export CLASH_GUARD_PYTHON="$root/python/bin/python3"
if [[ ! -x "$CLASH_GUARD_PYTHON" ]]; then
  # Reuse a persistent user/package-manager Python before requiring a network download.
  for py in /opt/homebrew/bin/python3 /usr/local/bin/python3 "$HOME/.local/bin/python3"; do
    if [[ -x "$py" ]] && "$py" -I -c 'import sys, venv; sys.exit(sys.version_info < (3,10))'; then
      echo '复用已安装的 Python，创建守护专用运行环境…'
      "$py" -I -m venv --without-pip "$root/python"
      break
    fi
  done
fi
if [[ ! -x "$CLASH_GUARD_PYTHON" ]]; then
  fetch python "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.13.18%2B20261215-$pa-apple-darwin-install_only_stripped.tar.gz" "$ph"
fi
if ! "$CLASH_GUARD_PYTHON" -B -c 'import clash_guard_compat as c; raise SystemExit(not c.node_exe())'; then
  fetch node "https://nodejs.org/dist/v22.24.0/node-v22.24.0-darwin-$na.tar.gz" "$nh"
fi
"$CLASH_GUARD_PYTHON" -B install.py
