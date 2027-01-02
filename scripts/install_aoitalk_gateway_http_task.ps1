[CmdletBinding()]
param(
    [ValidateSet('worker','gemini')][string]$Service = 'worker',
    [string]$GatewayRoot,
    [string]$StateRoot,
    [string]$PublicOrigin,
    [ValidateRange(0,65535)][int]$Port
)
$ErrorActionPreference = 'Stop'
if (-not $Port) { $Port = if ($Service -eq 'worker') { 8768 } else { 8767 } }
if ($Service -eq 'worker' -and $Port -ne 8768) { throw 'The Worker broker route requires port 8768.' }
$Root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$Launcher = Join-Path $PSScriptRoot 'start_aoitalk_gateway_http.ps1'
$TaskName = "41_AoiTalk - $Service Gateway HTTP"
if (Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue) { throw "Port $Port is occupied; stop the existing owner before cutover." }
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) { throw 'Task already exists; inspect it before replacing it.' }
$Arguments = @('-NoProfile','-NonInteractive','-WindowStyle','Normal','-ExecutionPolicy','Bypass','-File',('"{0}"' -f $Launcher),'-Service',$Service,'-Port',"$Port")
if ($GatewayRoot) { $Arguments += @('-GatewayRoot', ('"{0}"' -f $GatewayRoot)) }
if ($StateRoot) { $Arguments += @('-StateRoot', ('"{0}"' -f $StateRoot)) }
if ($PublicOrigin) { $Arguments += @('-PublicOrigin', ('"{0}"' -f $PublicOrigin)) }
$Exe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$Action = New-ScheduledTaskAction -Execute $Exe -Argument ($Arguments -join ' ') -WorkingDirectory $Root
$User = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
$Principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings | Out-Null
Start-ScheduledTask -TaskName $TaskName
