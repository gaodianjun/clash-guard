param([Parameter(Position=0)][string]$Action='status',[Parameter(Position=1)][string]$Value)
$ErrorActionPreference='Stop'
$work=if($env:CLASH_GUARD_WORK){$env:CLASH_GUARD_WORK}else{Join-Path $HOME '.local/share/clash-guard'}
$state=if($env:CLASH_GUARD_STATE){$env:CLASH_GUARD_STATE}else{Join-Path $HOME '.local/share/clash-guard-state'}
switch -Regex ($Action) {
 '^(enable|启用)$' { foreach($n in 'ClashGuard','ClashGuardWatch'){Enable-ScheduledTask -TaskName $n | Out-Null}; Start-ScheduledTask -TaskName ClashGuardWatch; return }
 '^(disable|停用)$' { foreach($n in 'ClashGuardWatch','ClashGuard'){Disable-ScheduledTask -TaskName $n | Out-Null}; Stop-ScheduledTask -TaskName ClashGuardWatch; return }
 '^(start|启动)$' { Start-ScheduledTask -TaskName ClashGuard; return }
 '^(maintain|维护)$' { [IO.File]::WriteAllText((Join-Path $state 'force-maintain'),''); Start-ScheduledTask -TaskName ClashGuard; return }
 '^(status|状态)$' { Get-ScheduledTask -TaskName ClashGuard,ClashGuardWatch | Select-Object TaskName,State }
}
$argv=@($Action);if($Value){$argv+=$Value}; & (Join-Path $work 'guard-core.exe') @argv | Out-Host;exit $LASTEXITCODE
