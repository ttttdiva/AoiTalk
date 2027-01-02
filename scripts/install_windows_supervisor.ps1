[CmdletBinding()]
param(
    [ValidateSet('Plan','Install','Rollback')][string]$Action = 'Plan'
)
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$state = Join-Path $env:LOCALAPPDATA 'AoiTalk\supervisor'
$configPath = Join-Path $state 'settings.json'
$backup = Join-Path $state 'legacy-tasks'
$python = Join-Path $root 'venv\Scripts\python.exe'
$supervisor = Join-Path $PSScriptRoot 'windows_supervisor.py'
$taskNames = [ordered]@{
    'Backend' = 'AoiTalk'
    'Gemini' = '41_AoiTalk - gemini Gateway HTTP'
    'Worker' = '41_AoiTalk - worker Gateway HTTP'
    'SearXNG' = '41_AoiTalk - SearXNG'
    'Plugin' = 'AoiTalk Plugin'
}
$taskPath = '\'
$fallbackName = 'AoiTalk - Service Supervisor'
function Get-OwnTask([string]$name) {
    $task = Get-ScheduledTask -TaskPath $taskPath -TaskName $name
    if (@($task.Actions).Count -ne 1 -or
        [string]$task.Principal.LogonType -ne 'Interactive' -or
        [string]$task.Principal.RunLevel -ne 'Limited' -or
        [IO.Path]::GetFullPath([string]$task.Actions[0].WorkingDirectory) -ine $root) {
        throw "Unexpected task owner/action: $name"
    }
    $task
}
function Get-Arg([string]$line,[string]$flag,[string]$default='') {
    $match = [regex]::Match($line, '(?i)(?:^|\s)' + [regex]::Escape($flag) + '\s+(?:"([^"]+)"|(\S+))')
    if (-not $match.Success) { return $default }
    if ($match.Groups[1].Success) { return $match.Groups[1].Value }
    return $match.Groups[2].Value
}
function Restore-Tasks {
    # Only restore definitions that differ from the saved originals.
    foreach ($name in $taskNames.Values) {
        $xml = [IO.File]::ReadAllText((Join-Path $backup ($name+'.xml')))
        $current = Export-ScheduledTask -TaskPath $taskPath -TaskName $name
        if (([xml]$current).OuterXml -ceq ([xml]$xml).OuterXml) { continue }
        # Disabled legacy companion tasks retain their complete definitions.
        # Restoring the Enabled setting avoids replacing protected task ACLs.
        $before = [xml]$xml
        $actual = [xml]$current
        if ($actual.Task.Actions.OuterXml -ceq $before.Task.Actions.OuterXml -and
            $actual.Task.Principals.OuterXml -ceq $before.Task.Principals.OuterXml) {
            if ($before.Task.Settings.Enabled -eq 'false') {
                Disable-ScheduledTask -TaskPath $taskPath -TaskName $name | Out-Null
            } else {
                Enable-ScheduledTask -TaskPath $taskPath -TaskName $name | Out-Null
            }
        } else {
            Register-ScheduledTask -TaskPath $taskPath -TaskName $name -Xml $xml -Force | Out-Null
        }
    }
}
if ($Action -eq 'Rollback') {
    if (-not (Test-Path -LiteralPath $backup -PathType Container)) { throw 'No migration backup' }
    $fallback = Get-ScheduledTask -TaskPath $taskPath -TaskName $fallbackName -ErrorAction SilentlyContinue
    if ($fallback) {
        if ($fallback.Actions[0].Arguments -notlike '*windows_supervisor.py*' -or $fallback.State -eq 'Running') {
            throw 'Stop the owned unified supervisor before rollback.'
        }
        Unregister-ScheduledTask -TaskPath $taskPath -TaskName $fallbackName -Confirm:$false
    }
    if ((Get-ScheduledTask -TaskName 'AoiTalk' -TaskPath $taskPath).State -eq 'Running') {
        throw 'Stop the unified supervisor before restoring the legacy task actions.'
    }
    Remove-Item -LiteralPath $configPath -ErrorAction SilentlyContinue
    Restore-Tasks
    Write-Output 'Legacy task definitions restored. No task was started.'
    return
}
if (Test-Path -LiteralPath $configPath) {
    & $python $supervisor --check-config
    if ($LASTEXITCODE -ne 0) { throw 'Existing supervisor config invalid' }
    $installed = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
    $activeName = if ($installed.task_name) { [string]$installed.task_name } else { 'AoiTalk' }
    if ((Get-ScheduledTask -TaskPath $taskPath -TaskName $activeName).Actions[0].Arguments -notlike '*windows_supervisor.py*') {
        throw 'Configuration exists but task does not target supervisor'
    }
    foreach ($key in $taskNames.Keys) {
        if ($key -ne 'Backend' -and (Get-ScheduledTask -TaskPath $taskPath -TaskName $taskNames[$key]).Settings.Enabled) {
            throw "Legacy task still enabled: $key"
        }
    }
    Write-Output 'Already migrated.'
    return
}
$tasks = @{}
foreach ($key in $taskNames.Keys) { $tasks[$key] = Get-OwnTask $taskNames[$key] }
$expected = @{
    Backend = 'startup_gate.py'
    Gemini = 'scripts\start_aoitalk_gateway_http.ps1'
    Worker = 'scripts\start_aoitalk_gateway_http.ps1'
    SearXNG = 'scripts\start_searxng.ps1'
    Plugin = 'run_plugin.bat'
}
foreach ($key in $taskNames.Keys) {
    $arg = [string]$tasks[$key].Actions[0].Arguments
    if ($arg.IndexOf($expected[$key],[StringComparison]::OrdinalIgnoreCase) -lt 0) {
        throw "Unexpected legacy entrypoint: $key"
    }
}
$gemini = [string]$tasks.Gemini.Actions[0].Arguments
$worker = [string]$tasks.Worker.Actions[0].Arguments
if ((Get-Arg $gemini '-Service') -ne 'gemini' -or (Get-Arg $worker '-Service') -ne 'worker') {
    throw 'Gateway task service mismatch'
}
$gatewayRoot = Get-Arg $gemini '-GatewayRoot'
if (-not $gatewayRoot -or (Get-Arg $worker '-GatewayRoot') -ine $gatewayRoot) { throw 'Gateway root mismatch' }
$config = [ordered]@{
    schema = 1
    root = $root
    gateway_root = $gatewayRoot
    gemini_state_root = Get-Arg $gemini '-StateRoot'
    public_origin = Get-Arg $gemini '-PublicOrigin'
    gemini_port = [int](Get-Arg $gemini '-Port' '8767')
    worker_port = [int](Get-Arg $worker '-Port' '8768')
    backend_port = 3000
    frontend_port = 3002
    searxng_port = 8888
}
if (-not $config.gemini_state_root -or -not $config.public_origin) { throw 'Gemini state root or origin missing' }
if ($Action -eq 'Plan') {
    $config | ConvertTo-Json
    Write-Output 'Plan: AoiTalk task will own one interactive console; Gemini/Worker/SearXNG/Plugin logon tasks will be disabled. Power Agent and Agent Job Monitor are unchanged.'
    return
}
if ($tasks.Backend.State -eq 'Running') { throw 'Stop the old AoiTalk task gracefully before migration.' }
[IO.Directory]::CreateDirectory($backup) | Out-Null
foreach ($name in $taskNames.Values) {
    $backupPath = Join-Path $backup ($name+'.xml')
    if (Test-Path -LiteralPath $backupPath) {
        $before = [xml]([IO.File]::ReadAllText($backupPath))
        $actual = [xml](Export-ScheduledTask -TaskPath $taskPath -TaskName $name)
        if ($before.Task.Actions.OuterXml -cne $actual.Task.Actions.OuterXml -or
            $before.Task.Principals.OuterXml -cne $actual.Task.Principals.OuterXml) {
            throw "Previous migration backup does not match action/owner: $name"
        }
    } else {
        [IO.File]::WriteAllText($backupPath, (Export-ScheduledTask -TaskPath $taskPath -TaskName $name), [Text.Encoding]::Unicode)
    }
}
$temp = Join-Path $state 'settings.pending.json'
[IO.File]::WriteAllText($temp, ($config | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
try {
    & $python $supervisor --config $temp --check-config
    if ($LASTEXITCODE -ne 0) { throw 'Configuration validation failed' }
    # Disable the old autonomous startup routes before exposing the new one.
    foreach ($key in $taskNames.Keys) {
        if ($key -ne 'Backend') { Disable-ScheduledTask -TaskPath $taskPath -TaskName $taskNames[$key] | Out-Null }
    }
    $newAction = New-ScheduledTaskAction -Execute $python -Argument ('-u "{0}"' -f $supervisor) -WorkingDirectory $root
    $activeName = 'AoiTalk'
    $settings = $tasks.Backend.Settings
    $settings.ExecutionTimeLimit = 'PT0S'
    $settings.RestartCount = 3
    $settings.RestartInterval = 'PT1M'
    try {
        Set-ScheduledTask -TaskPath $taskPath -TaskName $activeName -Action $newAction -Settings $settings | Out-Null
    } catch {
        # The legacy task may be admin-owned. Do not elevate or alter its ACL.
        # Its existing repository-managed startup gate delegates to a normal
        # same-user, demand-start task, leaving only one persistent console.
        if ($_.Exception.Message -notmatch 'Access is denied|アクセスが拒否|0x80070005' -and
            $_.FullyQualifiedErrorId -notmatch '80070005') { throw }
        Write-Warning 'Legacy AoiTalk task is protected; using its existing logon entrypoint to request a user-owned supervisor task.'
        $activeName = $fallbackName
        if (Get-ScheduledTask -TaskPath $taskPath -TaskName $activeName -ErrorAction SilentlyContinue) {
            throw 'Fallback task already exists; refusing to replace it.'
        }
        $principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
        $fallbackSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
        Register-ScheduledTask -TaskPath $taskPath -TaskName $activeName -Action $newAction -Principal $principal -Settings $fallbackSettings -Description 'One interactive AoiTalk service supervisor. Requested by the existing logon gate.' | Out-Null
    }
    $config.task_name = $activeName
    [IO.File]::WriteAllText($temp, ($config | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
    $new = Get-ScheduledTask -TaskPath $taskPath -TaskName $activeName
    if ([string]$new.Actions[0].Execute -ine $python -or [string]$new.Actions[0].Arguments -cne ('-u "{0}"' -f $supervisor) -or
        $new.Settings.ExecutionTimeLimit -ne 'PT0S' -or -not $new.Settings.Enabled) { throw 'New task verification failed' }
    Move-Item -LiteralPath $temp -Destination $configPath
} catch {
    Remove-Item -LiteralPath $configPath -ErrorAction SilentlyContinue
    Restore-Tasks
    throw
} finally {
    Remove-Item -LiteralPath $temp -ErrorAction SilentlyContinue
}
Write-Output "Migrated task definitions. Rollback XML: $backup. Existing processes have not been stopped."
