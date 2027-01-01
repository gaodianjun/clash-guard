# Windows PowerShell 5.1; wait for filesystem events, never poll the subscription.
[CmdletBinding()]
param([switch]$SelfTest)
$ErrorActionPreference = 'Stop'
function Get-SubscriptionDigest([string]$Path) {
    try {
        $stream = [IO.File]::Open($Path, 'Open', 'Read', ([IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete))
    } catch [IO.FileNotFoundException] { return $null }
    try {
        $sha = [Security.Cryptography.SHA256]::Create()
        try { return [BitConverter]::ToString($sha.ComputeHash($stream)) } finally { $sha.Dispose() }
    } finally { $stream.Dispose() }
}
function Watch-Subscription([string]$Path, [scriptblock]$Trigger, [int]$Limit = 0) {
    $folder = [IO.Path]::GetDirectoryName($Path)
    $name = [IO.Path]::GetFileName($Path)
    $watch = New-Object IO.FileSystemWatcher($folder)
    $watch.NotifyFilter = [IO.NotifyFilters]'FileName, LastWrite, Size'
    $subs = @(); $last = $null; $calls = 0
    try {
        foreach ($type in 'Changed','Created','Deleted','Renamed','Error') {
            $id = 'ClashGuard.' + $type
            Register-ObjectEvent $watch $type -SourceIdentifier $id | Out-Null
            $subs += $id
        }
        $watch.EnableRaisingEvents = $true
        $dirty = $true # reconcile even if changed while logged off
        while ($true) {
            if (!$dirty) {
                $e = Wait-Event
                if ($e.SourceIdentifier -eq 'ClashGuard.Error') { throw 'Subscription watcher lost notifications; restart and reconcile.' }
                $dirty = $e.SourceEventArgs.Name -eq $name -or $e.SourceEventArgs.OldName -eq $name
                Remove-Event -EventIdentifier $e.EventIdentifier
                if (!$dirty) { continue }
            }
            Start-Sleep -Milliseconds 1500 # only after a relevant event
            $hash = Get-SubscriptionDigest $Path
            if ($hash -and $hash -ne $last) {
                & $Trigger
                $last = $hash; $calls++
                if ($Limit -and $calls -ge $Limit) { return }
            }
            $dirty = $false
            # Notifications queued during hashing or task dispatch are preserved.
        }
    } finally {
        $watch.EnableRaisingEvents = $false
        foreach ($id in $subs) { Unregister-Event -SourceIdentifier $id; Remove-Event -SourceIdentifier $id -ErrorAction SilentlyContinue }
        $watch.Dispose()
    }
}
try {
    if ($SelfTest) {
        $tmp = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString('N'))
        [IO.Directory]::CreateDirectory($tmp) | Out-Null
        $path = Join-Path $tmp 'sample'; [IO.File]::WriteAllText($path,'first'); $script:observed = 0
        try { Watch-Subscription $path { $script:observed++; if ($script:observed -eq 1) { [IO.File]::WriteAllText($path,'next') } } 2 }
        finally { if ([IO.File]::Exists($path)) { [IO.File]::Delete($path) }; [IO.Directory]::Delete($tmp) }
        if ($script:observed -ne 2) { throw 'Watcher self-test failed.' }; exit 0
    }
    $runtime = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'clash-guard-runtime.json') -Encoding UTF8 -Raw | ConvertFrom-Json
    Watch-Subscription $runtime.subscription {
        & "$env:SystemRoot\System32\schtasks.exe" /Run /TN ClashGuard | Out-Null
        if ($LASTEXITCODE) { throw 'Cannot dispatch maintenance task.' }
    }
} catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }
