#!/bin/bash
set -eu
work=${CLASH_GUARD_WORK:-"$HOME/.local/share/clash-guard"}; state=${CLASH_GUARD_STATE:-"$HOME/.local/share/clash-guard-state"}; reg="$HOME/Applications/Clash守护定时.app/Contents/MacOS/registrar"; job="gui/$(id -u)/com.clashguard.agent"
case ${1:-status} in
status|状态) "$reg" status; "$work/guard-core" status;;
start|启动) launchctl kickstart "$job";;
maintain|维护) touch "$state/force-maintain"; launchctl kickstart "$job";;
once|单次) exec "$work/guard-worker" "$("$work/guard-core" subscription)" "$work/guard-core";;
enable|启用) "$reg" register;; disable|停用) "$reg" unregister;;
*) exec "$work/guard-core" "$@";; esac
