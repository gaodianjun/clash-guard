#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/payload"
[[ $(id -u) != 0 ]] || { echo '请用当前登录用户安装。' >&2; exit 1; }
[[ $(sw_vers -productVersion | cut -d. -f1) -ge 13 ]] || { echo '需要 macOS 13 或更高版本。' >&2; exit 1; }
echo '[步骤] 校验包内原生程序'
bin/guard-core selftest templates/profile-enhancement.template.js
[[ ${1:-} != --check-runtimes ]] || exit 0
echo '[步骤] 检查订阅、备份并注册后台任务'
exec bin/guard-core install "$PWD"
