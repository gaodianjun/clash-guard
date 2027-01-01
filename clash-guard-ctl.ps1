# Clash 守护定时 · 查看 / 启停 / 排障（Windows 版）
# 中文用法: 状态 | 日志 [行数] | 启动 | 单次 | 维护 | 清理 | 演练 | 自检 | 历史池 | 移除历史 <指纹> | 解除排除 <指纹> | 启用 | 停用
# 兼容用法: status | log | start | once | maintain | prune | dryrun | verify | pool | pool-remove <id> | pool-allow <id> | enable | disable
# 示例: powershell -ExecutionPolicy Bypass -File clash-guard-ctl.ps1 状态
param(
  [Parameter(Position = 0)][string]$Action = "status",
  [Parameter(Position = 1)][string]$Value
)

$ErrorActionPreference = "Stop"
try {
  [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
  $OutputEncoding = [System.Text.Encoding]::UTF8
} catch {}
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"

$TaskName = "ClashGuard"
$Work = if ($env:CLASH_GUARD_WORK) { $env:CLASH_GUARD_WORK } else { Join-Path $HOME ".local/share/clash-guard" }
$State = if ($env:CLASH_GUARD_STATE) { $env:CLASH_GUARD_STATE } else { Join-Path $HOME ".local/share/clash-guard-state" }
$script:PyExe = $null

function Get-Python {
  $runtime = Join-Path $Work "clash-guard-runtime.json"
  if (Test-Path $runtime) {
    try {
      $info = Get-Content -Raw -Encoding UTF8 $runtime | ConvertFrom-Json
      if ($info.python -and (Test-Path $info.python)) { return $info.python }
    } catch {}
  }
  $cmd = Get-Command python -ErrorAction SilentlyContinue
  if ($cmd) { return $cmd.Source }
  $cmd = Get-Command py -ErrorAction SilentlyContinue
  if ($cmd) { return $cmd.Source }
  throw "找不到 python，请确认已安装 Python 3 并加入 PATH"
}

function Invoke-Py {
  if (-not $script:PyExe) { $script:PyExe = Get-Python }
  & $script:PyExe @args
}

function Show-Status {
  Write-Output "===== Windows 计划任务 ($TaskName) ====="
  try {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
  } catch { $task = $null }
  if ($task) {
    $info = Get-ScheduledTaskInfo -TaskName $TaskName
    Write-Output ("任务状态: " + $task.State)
    Write-Output ("上次运行: " + $info.LastRunTime + " | 结果: " + $info.LastTaskResult)
    Write-Output ("下次运行: " + $info.NextRunTime)
  } else {
    Write-Output "计划任务未注册（请重新运行 install.py）"
  }
  Write-Output ""
  Write-Output "===== 守护状态 ====="
  $watch = Get-ScheduledTask -TaskName 'ClashGuardWatch' -ErrorAction SilentlyContinue
  if ($watch) { Write-Output ("订阅监听: " + $watch.State) } else { Write-Output '订阅监听未注册，请重跑安装。' }
  Write-Output "订阅变化触发，每日 12:30 检查；距上次成功满 7 天才做周期完整重测"
  Invoke-Py (Join-Path $Work "clash-guard-worker.py") --status
  Write-Output ""
  Write-Output "===== 最近 8 条日志 ====="
  $log = Join-Path $State "guard.log"
  if (Test-Path $log) {
    Get-Content -Tail 8 -Encoding UTF8 $log
  } else {
    Write-Output "(暂无日志)"
  }
}

function Test-ClashAlive {
  if (-not $script:PyExe) { $script:PyExe = Get-Python }
  $code = "import sys; sys.path.insert(0, r'" + $Work + "'); import clash_guard_api; sys.exit(0 if clash_guard_api.version_ok() else 1)"
  & $script:PyExe -c $code
  return ($LASTEXITCODE -eq 0)
}

$normalized = $Action.ToLower()
switch -Regex ($normalized) {
  "^(status|状态)$" {
    Show-Status
    exit 0
  }
  "^(log|日志)$" {
    $log = Join-Path $State "guard.log"
    if (Test-Path $log) {
      if ($Value) { Get-Content -Tail ([int]$Value) -Encoding UTF8 $log } else { Get-Content -Tail 50 -Encoding UTF8 $log }
    } else {
      Write-Output "(暂无日志)"
    }
    exit 0
  }
  "^(start|启动)$" {
    Write-Output "立即唤起一次守护进程："
    Start-ScheduledTask -TaskName $TaskName
    exit 0
  }
  "^(once|单次)$" {
    Invoke-Py (Join-Path $Work "clash-guard-worker.py") --once
    exit $LASTEXITCODE
  }
  "^(maintain|维护)$" {
    if (-not (Test-ClashAlive)) {
      Write-Output "Clash 内核未运行，拒绝执行"
      exit 1
    }
    New-Item -ItemType Directory -Force -Path $State | Out-Null
    New-Item -ItemType File -Force -Path (Join-Path $State "force-maintain") | Out-Null
    Start-ScheduledTask -TaskName $TaskName
    Write-Output "已请求立即维护（含一次秒级热重载），守护已被唤起"
    Write-Output ("用 'powershell -ExecutionPolicy Bypass -File " + $PSCommandPath + " 日志 80' 查看进度")
    exit 0
  }
  "^(pool|历史池)$" {
    Invoke-Py -B (Join-Path $Work "node-identity.py") status
    exit $LASTEXITCODE
  }
  "^(pool-remove|移除历史)$" {
    if (-not $Value) { Write-Output "请提供历史节点指纹或精确名称"; exit 1 }
    Invoke-Py -B (Join-Path $Work "node-identity.py") remove $Value
    exit $LASTEXITCODE
  }
  "^(pool-allow|解除排除)$" {
    if (-not $Value) { Write-Output "请提供排除指纹"; exit 1 }
    Invoke-Py -B (Join-Path $Work "node-identity.py") allow $Value
    exit $LASTEXITCODE
  }
  "^(prune|清理)$" {
    Invoke-Py (Join-Path $Work "prune-dead-nodes.py") --force
    exit $LASTEXITCODE
  }
  "^(dryrun|演练)$" {
    Invoke-Py (Join-Path $Work "prune-dead-nodes.py") --force --dry-run
    exit $LASTEXITCODE
  }
  "^(verify|自检)$" {
    Invoke-Py (Join-Path $Work "verify-enhancement-script.py")
    exit $LASTEXITCODE
  }
  "^(enable|启用)$" {
    Enable-ScheduledTask -TaskName $TaskName | Out-Null
    Enable-ScheduledTask -TaskName 'ClashGuardWatch' | Out-Null
    Start-ScheduledTask -TaskName 'ClashGuardWatch'
    exit 0
  }
  "^(disable|停用)$" {
    Disable-ScheduledTask -TaskName 'ClashGuardWatch' | Out-Null
    Stop-ScheduledTask -TaskName 'ClashGuardWatch'
    Disable-ScheduledTask -TaskName $TaskName | Out-Null
    exit 0
  }
  default {
    Write-Output "用法: clash-guard-ctl.ps1 状态|日志 [行数]|启动|单次|维护|历史池|移除历史 <指纹>|解除排除 <指纹>|清理|演练|自检|启用|停用"
    Write-Output "兼容: status|log [n]|start|once|maintain|pool|pool-remove <id>|pool-allow <id>|prune|dryrun|verify|enable|disable"
    exit 0
  }
}
