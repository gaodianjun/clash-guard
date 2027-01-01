#!/bin/bash
# The mounted image contains every non-system runtime. Never fetch on this path.
set -euo pipefail
echo '[步骤] 检查 macOS 和订阅设置'
cd "$(dirname "$0")/payload"
fail() { echo "安装未完成：$*" >&2; exit 1; }
[[ $(id -u) != 0 ]] || fail '请用当前登录用户安装，不要使用 sudo。'
[[ $(sw_vers -productVersion | cut -d. -f1) -ge 13 ]] || fail '需要 macOS 13 或更高版本。'
arch=$(uname -m)
case "$arch" in arm64|x86_64) ;; *) fail '不支持此处理器。';; esac
verge=${CLASH_VERGE_DIR:-"$HOME/Library/Application Support/io.github.clash-verge-rev.clash-verge-rev"}
if [[ ${1:-} != --check-runtimes ]]; then
  [[ -f "$verge/profiles.yaml" ]] || fail '请先在 Clash Verge Rev 下载并选中订阅，再运行安装。'
fi
echo '[步骤] 准备安装包内的软件'
/usr/bin/ruby -ryaml -rjson -e 'exit 0' || fail '需要系统自带的 Ruby（含 YAML 和 JSON）。'
root="$HOME/.local/share/clash-guard-runtimes"; dest="$root/offline-1-$arch"
umask 077
mkdir -p "$root"
check() { "$1/python/bin/python3" -I -B -c 'import ssl, ctypes, sqlite3, plistlib' && "$1/node/bin/node" -e 'process.exit(0)'; }
if [[ ! -d "$dest" ]]; then
  echo '正在校验并解开安装包内的软件…'
  (cd runtimes && /usr/bin/shasum -a 256 -c "$arch.sha256") || fail '包内文件缺失或损坏，请重新取得完整安装包。'
  tmp=$(mktemp -d "$root/.install.XXXXXXXX"); trap 'rm -r "$tmp"' EXIT
  mkdir -p "$tmp/runtime/python" "$tmp/runtime/node"
  /usr/bin/tar -xzf "runtimes/python-$arch.tgz" -C "$tmp/runtime/python" --strip-components 1
  /usr/bin/tar -xzf "runtimes/node-$arch.tgz" -C "$tmp/runtime/node" --strip-components 1
  check "$tmp/runtime" || fail '包内软件无法在这台 Mac 上运行；未替换原有程序。'
  # rename(2) cannot nest a second concurrent install in the first one's directory.
  /usr/bin/ruby -e 'File.rename(ARGV[0], ARGV[1])' "$tmp/runtime" "$dest"
fi
check "$dest" || fail "专用运行环境不可用：$dest；未覆盖原文件。"
export CLASH_GUARD_PYTHON="$dest/python/bin/python3" NODE="$dest/node/bin/node" RUBY=/usr/bin/ruby
[[ ${1:-} != --check-runtimes ]] || exit 0
"$CLASH_GUARD_PYTHON" -B install.py
