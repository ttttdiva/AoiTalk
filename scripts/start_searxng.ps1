$ErrorActionPreference = 'Stop'
if ($env:AOITALK_UNIFIED_CONSOLE -ne '1') { try { $Host.UI.RawUI.WindowTitle = '41_AoiTalk - SearXNG' } catch {} }
Write-Host "[$(Get-Date -Format o)] Starting AoiTalk SearXNG service"

# Keep the provisioned SearXNG service reachable for this Windows logon.
$wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
$arguments = @('--distribution', 'Ubuntu-22.04', '--cd', $PSScriptRoot,
    '--exec', '/bin/sh', './start_searxng_wsl.sh')
& $wsl @arguments
$exitCode = $LASTEXITCODE
Write-Host "[$(Get-Date -Format o)] AoiTalk SearXNG supervisor exited with code $exitCode"
exit $exitCode
