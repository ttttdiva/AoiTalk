param(
    [string]$TaskName = 'AoiTalk Plugin - Claude',
    [int]$Port = 8784,
    [switch]$Unregister
)
$ErrorActionPreference = 'Stop'
$Plugin = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$Repo = [IO.Path]::GetFullPath((Join-Path $Plugin '..\..'))
$Python = Join-Path $Plugin 'venv\Scripts\python.exe'
$Init = Join-Path $PSScriptRoot 'init_claude_http_secrets.py'
$Launcher = Join-Path $PSScriptRoot 'start_claude_http.ps1'
$StateRoot = Join-Path $Plugin '.local\claude-http'
$PowerShell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$User = [Security.Principal.WindowsIdentity]::GetCurrent().Name

function Get-OwnedListenerPid {
    $listener = Get-NetTCPConnection -State Listen -LocalAddress '127.0.0.1' -LocalPort $Port -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $listener) { return $null }
    $process = Get-CimInstance Win32_Process -Filter "ProcessId = $($listener.OwningProcess)"
    $line = [string]$process.CommandLine
    if ($process.Name -ne 'python.exe' -or $line.IndexOf('aoitalk_plugin.http_server', [StringComparison]::OrdinalIgnoreCase) -lt 0 -or
        $line.IndexOf($StateRoot, [StringComparison]::OrdinalIgnoreCase) -lt 0) {
        throw "Port $Port is owned by an unexpected process; nothing changed."
    }
    return [int]$listener.OwningProcess
}

$Existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($Existing -and ([string]$Existing.Actions[0].Arguments).IndexOf($Launcher, [StringComparison]::OrdinalIgnoreCase) -lt 0) {
    throw 'Existing task name belongs to another entry; refusing overwrite.'
}
$OldPid = Get-OwnedListenerPid
if ($Existing -and $Existing.State -eq 'Running') { Stop-ScheduledTask -TaskName $TaskName }
if ($OldPid) { Stop-Process -Id $OldPid -Force; Start-Sleep -Milliseconds 500 }
if ($Unregister) {
    if ($Existing) { Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false }
    Write-Output 'Unregistered.'
    return
}

foreach ($p in @($Python, $Init, $Launcher, $PowerShell)) {
    if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { throw "Prerequisite missing: $p" }
}
& $Python $Init --state-root $StateRoot
if ($LASTEXITCODE -ne 0) { throw 'Credential initialization failed.' }

$Arguments = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" -Port {1}' -f $Launcher, $Port
$Action = New-ScheduledTaskAction -Execute $PowerShell -Argument $Arguments -WorkingDirectory $Repo
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
$Trigger.Delay = 'PT30S'
$Principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings `
    -Description 'AoiTalk Plugin over authenticated HTTP for Claude custom connectors (127.0.0.1 only).' -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
for ($i = 0; $i -lt 120; $i++) {
    if (Get-OwnedListenerPid) { Write-Output "Listening on 127.0.0.1:$Port"; return }
    Start-Sleep -Milliseconds 500
}
throw 'Task did not start; see logs\aoitalk_plugin\claude-http.log.'
