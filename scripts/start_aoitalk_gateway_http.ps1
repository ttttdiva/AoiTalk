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
$title = "41_AoiTalk - $Service Gateway HTTP (port $Port)"
if ($env:AOITALK_UNIFIED_CONSOLE -ne "1") { try { $Host.UI.RawUI.WindowTitle = $title } catch {} }
Write-Host "[$(Get-Date -Format o)] Starting $title"
if ($Service -eq 'worker' -and $Port -ne 8768) { throw 'The Worker broker route requires port 8768.' }
$Root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
if (-not $GatewayRoot) { $GatewayRoot = [IO.Path]::GetFullPath((Join-Path $Root '..\80_HomeMCPGateway')) }
$Python = Join-Path $GatewayRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw 'Gateway Python not found; specify -GatewayRoot.' }
$env:PYTHONPATH = "$Root;$GatewayRoot"
Set-Location -LiteralPath $Root
if ($Service -eq 'worker') {

    $Module = 'src.jobs.executors.gateway_worker_http'
    $ServerArgs = @('--port', "$Port")
} else {
    if (-not $StateRoot) { $StateRoot = Join-Path $GatewayRoot '.local\gemini-mcp' }
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required for the AoiTalk Edge broker.' }
    $env:HOME_MCP_EDGE_BROKER_DIR = Join-Path $env:LOCALAPPDATA 'AoiTalk\browser-broker'
    $env:HOME_MCP_EDGE_BROKER_PIPE_NAMESPACE = 'AoiTalk.BrowserBroker'

    $Module = 'src.jobs.executors.gateway_gemini_http'
    $ServerArgs = @('--state-root', $StateRoot, '--port', "$Port")
    if ($PublicOrigin) { $ServerArgs += @('--public-origin', $PublicOrigin) }
}
$LogRoot = Join-Path $Root 'logs\gateway-http'
New-Item -ItemType Directory -Path $LogRoot -Force | Out-Null
$Log = Join-Path $LogRoot "$Service-server.log"
$ErrorLog = Join-Path $LogRoot "$Service-server.stderr.log"
Add-Content -LiteralPath $Log -Value "$(Get-Date -Format o) Starting $Service HTTP listener"
# The interactive task has an identifiable console; retain the separate log files.
Write-Host "stdout log: $Log"
Write-Host "stderr log: $ErrorLog"
# Preserve AoiTalk's own port, OAuth state, and Edge broker environment.
# The shared Gateway selector validates the Rust executable by SHA-256.
$Executable = $Python
$LaunchArgs = @('-u', '-m', $Module) + $ServerArgs
if ($Service -eq 'gemini') {
    $Selector = Join-Path $GatewayRoot 'scripts\native_runtime.py'
    $Native = & $Python -B $Selector status
    if ($LASTEXITCODE -ne 0 -or @($Native).Count -ne 1) { throw 'Cannot determine validated Gateway runtime.' }
    if ($Native -ne 'python') {
        if (-not [IO.Path]::IsPathRooted($Native) -or -not (Test-Path -LiteralPath $Native -PathType Leaf)) { throw 'Invalid native Gateway runtime.' }
        $Executable = $Native
        $LaunchArgs = @('gemini', '--aoitalk-job-tools') + $ServerArgs
    }
}
$ErrorActionPreference = 'Continue'
& $Executable @LaunchArgs 1>> $Log 2>> $ErrorLog
$ExitCode = $LASTEXITCODE
$ErrorActionPreference = 'Stop'
Add-Content -LiteralPath $Log -Value "$(Get-Date -Format o) $Service HTTP listener exited with code $ExitCode"
Write-Host "[$(Get-Date -Format o)] $title exited with code $ExitCode"
if ($ExitCode -ne 0) { throw "Gateway HTTP server exited with code $ExitCode; see local logs." }
