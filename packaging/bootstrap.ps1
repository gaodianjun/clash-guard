# Native x64 package. No network and no language-runtime installation.
param([switch]$CheckRuntimes)
$ErrorActionPreference='Stop'
try {
  if (![Environment]::Is64BitOperatingSystem) { throw 'This installer requires 64-bit Windows.' }
  $exe=Join-Path $PSScriptRoot 'bin\guard-core.exe'
  & $exe selftest (Join-Path $PSScriptRoot 'templates\profile-enhancement.template.js') | Out-Null
  if ($LASTEXITCODE -or $CheckRuntimes) { exit $LASTEXITCODE }
  & $exe install $PSScriptRoot
  exit $LASTEXITCODE
} catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }
