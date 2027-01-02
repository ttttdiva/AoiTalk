<#
.SYNOPSIS
AoiTalk の電源エージェントを有効化し、ログオン時の常駐を登録する。

.DESCRIPTION
自宅 LAN のモバイルアプリから、AoiTalk 本体が停止中でも状態確認・起動・停止を
できるようにする。PC で一度だけ実行する。

- data\power_control\ に設定とペアリング鍵を用意する（鍵は表示しない）。
- タスク「41_AoiTalk - Power Agent」を現在のユーザーのログオン時に登録して開始する。
- 管理者で実行したときは、同じサブネットからの受信だけを許可する
  Windows ファイアウォール規則を追加する。

モバイルは AoiTalk の稼働中に「PCサーバーの起動・停止」画面を開くと、鍵と接続先を
自動で登録する。

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\Register-AoiTalkPowerAgent.ps1

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\Register-AoiTalkPowerAgent.ps1 -Unregister
#>
[CmdletBinding()]
param(
    [string]$LanHost = '',
    [ValidateRange(1, 65535)][int]$Port = 6197,
    [switch]$Unregister,
    [switch]$SkipFirewall,
    [switch]$NoStart
)

$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$taskName = '41_AoiTalk - Power Agent'
$ruleName = 'AoiTalk Power Agent (LAN)'
$python = Join-Path $root 'venv\Scripts\python.exe'
$pythonw = Join-Path $root 'venv\Scripts\pythonw.exe'
$agent = Join-Path $root 'scripts\aoitalk_power_agent.py'
foreach ($required in @($python, $pythonw, $agent)) {
    if (-not (Test-Path -LiteralPath $required -PathType Leaf)) { throw "見つかりません: $required" }
}

$principal = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
$isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

function Stop-RegisteredAgent {
    if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
        # タスクが所有するエージェントだけを止める。AoiTalk 本体は別プロセス。
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    }
}

if ($Unregister) {
    Stop-RegisteredAgent
    if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    }
    & $python $agent --disable
    if ($LASTEXITCODE -ne 0) { throw '電源エージェントを無効化できませんでした。' }
    if (Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue) {
        if ($isAdmin) { Remove-NetFirewallRule -DisplayName $ruleName }
        else { Write-Warning "ファイアウォール規則「$ruleName」は管理者で削除してください。" }
    }
    Write-Host '電源エージェントの登録を解除しました。'
    return
}

$configure = @($agent, '--configure', '--port', [string]$Port)
if ($LanHost) { $configure += @('--lan-host', $LanHost) }
& $python @configure
if ($LASTEXITCODE -ne 0) { throw '電源エージェントを有効化できませんでした。' }

Stop-RegisteredAgent
$user = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute $pythonw -Argument ('"{0}"' -f $agent) -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Host "ログオン時の常駐を登録しました: $taskName"

if (-not $SkipFirewall) {
    $existing = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
    if ($isAdmin) {
        if ($existing) { Remove-NetFirewallRule -DisplayName $ruleName }
        New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Action Allow -Protocol TCP `
            -LocalPort $Port -RemoteAddress LocalSubnet -Profile Private, Domain | Out-Null
        Write-Host "同じサブネットからの受信を許可しました: TCP $Port"
    }
    elseif (-not $existing) {
        Write-Warning 'スマホから届かせるには、管理者の PowerShell で次を一度実行してください。'
        Write-Host "New-NetFirewallRule -DisplayName '$ruleName' -Direction Inbound -Action Allow -Protocol TCP -LocalPort $Port -RemoteAddress LocalSubnet -Profile Private,Domain"
    }
}

if (-not $NoStart) {
    Start-ScheduledTask -TaskName $taskName
    Start-Sleep -Seconds 2
    & $python $agent --check
}
