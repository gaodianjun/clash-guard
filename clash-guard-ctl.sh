#!/bin/bash
# Clash 守护定时 · 查看 / 启停 / 排障
# 中文用法: Clash守护 状态 | 日志 | 启动 | 单次 | 维护 | 清理 | 演练 | 自检 | 启用 | 停用
# 兼容用法: clash-guard status | log | start | once | maintain | prune | dryrun | verify | enable | disable
set -u
LABEL="com.clashguard.agent"
APP="$HOME/Applications/Clash守护定时.app"
REG="$APP/Contents/MacOS/registrar"
G="$HOME/.local/share/clash-guard-state"
W="${HOME}/.local/share/clash-guard"
PY=/usr/bin/python3
if [[ -x "$HOME/.local/share/clash-guard-runtimes/offline-1-$(uname -m)/python/bin/python3" ]]; then
  PY="$HOME/.local/share/clash-guard-runtimes/offline-1-$(uname -m)/python/bin/python3"
elif [[ -x "$HOME/.local/share/clash-guard-runtimes/python/bin/python3" ]]; then
  PY="$HOME/.local/share/clash-guard-runtimes/python/bin/python3"
fi
DOMAIN="gui/$(id -u)/$LABEL"

case "${1:-status}" in
  status|状态)
    echo "===== 系统级后台项 (launchd) ====="
    launchctl print "$DOMAIN" 2>&1 | grep -E '^[[:space:]]*(state|program|pid|last exit|path|active count|run interval)[[:space:]]*=' | head -12
    echo
    echo "===== SMAppService 注册状态 ====="
    if [ -x "$REG" ]; then "$REG" status; else echo "registrar 不存在"; fi
    echo
    echo "===== 守护状态 ====="
    echo "订阅变化触发，每日 12:30 检查；距上次成功满 7 天才完整重测，检查后退出"
    "$PY" "$W/clash-guard-worker.py" --status 2>&1
    echo
    echo "===== 最近 8 条日志 ====="
    tail -n 8 "$G/guard.log" 2>/dev/null || echo "(暂无日志)"
    ;;
  log|日志)
    tail -n "${2:-50}" "$G/guard.log" 2>/dev/null || echo "(暂无日志)"
    ;;
  start|启动)
    echo "立即唤起一次守护进程："
    # 不用 -k：若正在跑维护事务（最长 90 分钟），强杀会中断事务
    launchctl kickstart "$DOMAIN" 2>&1
    ;;
  once|单次)
    "$PY" "$W/clash-guard-worker.py" --once
    ;;
  maintain|维护)
    # 无常驻进程：写指令后用 launchd 显式唤起一次，等价于"事件触发"
    if ! "$PY" "$W/clash-guard-worker.py" --status | grep -q '"clash_alive": true'; then
      echo "Clash 内核未运行，拒绝执行"
      exit 1
    fi
    mkdir -p "$G"
    touch "$G/force-maintain"
    launchctl kickstart "$DOMAIN" 2>&1
    echo "已请求立即维护（含一次秒级热重载），守护已被唤起"
    echo "用 '$0 日志 80' 查看进度"
    ;;
  pool|历史池)
    "$PY" -B "$W/node-identity.py" status
    ;;
  pool-remove|移除历史)
    "$PY" -B "$W/node-identity.py" remove "${2:?请提供历史节点指纹或精确名称}"
    ;;
  pool-allow|解除排除)
    "$PY" -B "$W/node-identity.py" allow "${2:?请提供排除指纹}"
    ;;
  prune|清理)
    "$PY" "$W/prune-dead-nodes.py" --force
    ;;
  dryrun|演练)
    "$PY" "$W/prune-dead-nodes.py" --force --dry-run
    ;;
  verify|自检)
    "$PY" "$W/verify-enhancement-script.py"
    ;;
  enable|启用)
    "$REG" register
    ;;
  disable|停用)
    "$REG" unregister
    ;;
  *)
    echo "用法: ${0##*/} 状态|日志 [行数]|启动|单次|维护|历史池|移除历史 <指纹>|解除排除 <指纹>|清理|演练|自检|启用|停用"
    echo "兼容: status|log|start|once|maintain|pool|pool-remove <id>|pool-allow <id>|prune|dryrun|verify|enable|disable"
    ;;
esac
