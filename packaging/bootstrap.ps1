# ASCII: Windows PowerShell 5.1. No network or package manager is used here.
param([switch]$CheckRuntimes)
$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
Set-Location -LiteralPath $PSScriptRoot
function Test-Runtimes($dir) {
  & (Join-Path $dir 'python\python.exe') -I -B -c 'import ssl, ctypes, sqlite3'
  if ($LASTEXITCODE) { throw 'Bundled Python failed its self-test.' }
  & (Join-Path $dir 'ruby\bin\ruby.exe') -ryaml -rjson -e 'exit 0'
  if ($LASTEXITCODE) { throw 'Bundled Ruby failed its YAML/JSON self-test.' }
  & (Join-Path $dir 'node\node.exe') -e 'process.exit(0)'
  if ($LASTEXITCODE) { throw 'Bundled Node failed its self-test.' }
}
try {
  if (-not [Environment]::Is64BitOperatingSystem) { throw 'This installer needs 64-bit Windows (x64).' }
  $verge = if ($env:CLASH_VERGE_DIR) { $env:CLASH_VERGE_DIR } else { Join-Path $env:APPDATA 'io.github.clash-verge-rev.clash-verge-rev' }
  if (-not $CheckRuntimes -and -not (Test-Path -LiteralPath (Join-Path $verge 'profiles.yaml'))) { throw 'Open Clash Verge Rev, select a downloaded remote subscription and bind an empty Script extension first.' }
  if (-not (Get-Command tar.exe -ErrorAction SilentlyContinue)) { throw 'Missing Windows built-in tar.exe. Use Windows 10 version 1803 or newer, or Windows 11. No separate Python installation is required.' }
  $root = Join-Path $HOME '.local\share\clash-guard-runtimes'
  $dest = Join-Path $root 'offline-1-win64'
  if (-not (Test-Path -LiteralPath $dest)) {
    $archives = Join-Path $PSScriptRoot 'runtimes'
    $manifest = Get-Content -LiteralPath (Join-Path $archives 'win64.sha256')
    $names = @('python-win64.tgz','node-win64.zip','ruby-win64.zip')
    if ($manifest.Count -ne $names.Count) { throw 'Incomplete runtime manifest.' }
    $stage = Join-Path $root ([guid]::NewGuid().ToString('N'))
    [void][IO.Directory]::CreateDirectory($stage)
    try {
      foreach ($name in $names) {
        $archive = Join-Path $archives $name
        $sum = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($manifest -notcontains "$sum  $name") { throw "Damaged runtime: $name" }
        $unpack = Join-Path $stage 'unpack'
        [void][IO.Directory]::CreateDirectory($unpack)
        & tar.exe -xf $archive -C $unpack
        if ($LASTEXITCODE) { throw "Cannot unpack $name" }
        $folders = @(Get-ChildItem -LiteralPath $unpack -Force)
        if ($folders.Count -ne 1 -or -not $folders[0].PSIsContainer) { throw "Unexpected archive layout: $name" }
        [IO.Directory]::Move($folders[0].FullName, (Join-Path $stage ($name.Split('-')[0])))
        [IO.Directory]::Delete($unpack)
      }
      Test-Runtimes $stage
      [IO.Directory]::Move($stage, $dest)
    } finally { if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Force -Recurse } }
  }
  Test-Runtimes $dest
  if ($CheckRuntimes) { exit 0 }
  & (Join-Path $dest 'python\python.exe') -B install.py
  exit $LASTEXITCODE
} catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }
