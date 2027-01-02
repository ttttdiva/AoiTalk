param(
    [int]$Port = 8784
)
$ErrorActionPreference = 'Stop'
try { $Host.UI.RawUI.WindowTitle = 'AoiTalk Plugin - Claude (HTTP MCP)' } catch {}
$Plugin = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$Repo = [IO.Path]::GetFullPath((Join-Path $Plugin '..\..'))
$Python = Join-Path $Plugin 'venv\Scripts\python.exe'
$SecretDir = Join-Path $Plugin '.local\claude-http\secrets'
$LogDir = Join-Path $Repo 'logs\aoitalk_plugin'
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw 'Plugin venv missing; run scripts\setup.ps1.' }
if (-not (Test-Path -LiteralPath (Join-Path $SecretDir 'token.secret') -PathType Leaf)) { throw 'Claude HTTP secrets missing; run scripts\install_claude_http_task.ps1.' }
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$env:AOITALK_PLUGIN_ROOT = $Plugin
$env:AOITALK_REPOSITORY_ROOT = $Repo
Remove-Item Env:HOME_MCP_PROFILE -ErrorAction SilentlyContinue
# Run from the package root so -m imports this checkout's source, not an older installed copy.
Set-Location -LiteralPath $Plugin
& $Python -m aoitalk_plugin.http_server --secret-dir $SecretDir --port $Port 2>> (Join-Path $LogDir 'claude-http.log')
exit $LASTEXITCODE
