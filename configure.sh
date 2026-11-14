#!/bin/bash
# 把仓库里的占位符绑定成本机当前订阅 profile。不联网，不改动 Clash Verge 配置。
# 仅面向 macOS（sed -i '' 为 BSD 语法）。
set -euo pipefail
cd "$(dirname "$0")"

PROFILES="$HOME/Library/Application Support/io.github.clash-verge-rev.clash-verge-rev/profiles.yaml"
if [[ ! -f "$PROFILES" ]]; then
  echo "找不到 profiles.yaml，请先安装并配置 Clash Verge Rev" >&2
  exit 1
fi

PROFILE_UID=$(awk '/^current:/{print $2; exit}' "$PROFILES")
if [[ -z "$PROFILE_UID" ]]; then
  echo "profiles.yaml 中没有 current 条目" >&2
  exit 1
fi

for f in ./*.py ./*.rb ./*.sh templates/*.plist.example; do
  [[ -f "$f" ]] || continue
  [[ "$f" == "./configure.sh" ]] && continue
  sed -i '' "s|YOUR_PROFILE_UID|$PROFILE_UID|g; s|__HOME__|$HOME|g" "$f"
done

if [[ ! -f clash-guard-required-config.json ]]; then
  cp config.example.json clash-guard-required-config.json
  echo "已生成 clash-guard-required-config.json（请勿提交）"
fi

echo "已绑定当前订阅 profile: $PROFILE_UID"
echo "占位域名请按自己的订阅在 clash-guard-required-config.json 中替换。"
