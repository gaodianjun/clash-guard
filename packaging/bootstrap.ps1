# ASCII for Windows PowerShell 5.1. Run under the interactive user, not SYSTEM.
$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
Set-Location -LiteralPath $PSScriptRoot
function Refresh-Path {
  $env:Path = [Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User') + ';' + $env:Path
}
function Install-Dependency($id) {
  if (-not (Get-Command winget.exe -ErrorAction SilentlyContinue)) { throw 'Install Microsoft App Installer (winget) first, then retry.' }
  & winget.exe install --id $id --exact --source winget --accept-package-agreements --accept-source-agreements
  if ($LASTEXITCODE -ne 0) { throw "winget could not install $id (exit $LASTEXITCODE)." }
  Refresh-Path
}
function Find-Python {
  $paths = @((Get-Command py.exe -ErrorAction SilentlyContinue).Source,(Get-Command python.exe -ErrorAction SilentlyContinue).Source,(Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'))
  foreach ($p in $paths) {
    if (-not $p -or $p -like '*\Microsoft\WindowsApps\python.exe' -or -not (Test-Path -LiteralPath $p)) { continue }
    $arguments = @('-c','import sys; print(sys.executable); sys.exit(sys.version_info < (3,10))')
    if ($p -like '*\py.exe') { $arguments = @('-3') + $arguments }
    $exe = & $p @arguments
    if ($LASTEXITCODE -eq 0 -and $exe -and (Test-Path -LiteralPath $exe)) { return $exe }
  }
}
try {
  $verge = if ($env:CLASH_VERGE_DIR) { $env:CLASH_VERGE_DIR } else { Join-Path $env:APPDATA 'io.github.clash-verge-rev.clash-verge-rev' }
  if (-not (Test-Path -LiteralPath (Join-Path $verge 'profiles.yaml'))) { throw 'Open Clash Verge Rev, download the active remote subscription and bind an empty Script extension, then retry.' }
  $py = Find-Python
  if (-not $py) { Install-Dependency 'Python.Python.3.12'; $py = Find-Python }
  if (-not $py) { throw 'Python 3.10+ not available. Reopen setup after installing Python.' }
  & $py -B -c 'import clash_guard_compat as c; raise SystemExit(not c.ruby_exe())'
  if ($LASTEXITCODE -ne 0) { Install-Dependency 'RubyInstallerTeam.Ruby.3.3' }
  & $py -B -c 'import clash_guard_compat as c; raise SystemExit(not c.node_exe())'
  if ($LASTEXITCODE -ne 0) { Install-Dependency 'OpenJS.NodeJS.LTS' }
  & $py -B install.py
  exit $LASTEXITCODE
} catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }
