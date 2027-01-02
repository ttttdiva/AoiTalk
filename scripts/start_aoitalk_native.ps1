[CmdletBinding()]
param(
    [switch]$UnifiedConsole,
    [switch]$VerifyOnly,
    [switch]$PublicSettings,
    [ValidateRange(1, 65535)][int]$BackendPort = 3000,
    [ValidateRange(1, 65535)][int]$FrontendPort = 3002
)
$ErrorActionPreference = 'Stop'

function Assert-PhysicalBootFile([string]$Path) {
    $cursor = [IO.Path]::GetFullPath($Path)
    if (-not [IO.File]::Exists($cursor)) { throw "起動に必要なファイルがありません。$cursor" }
    while ($cursor) {
        if ([IO.File]::GetAttributes($cursor) -band [IO.FileAttributes]::ReparsePoint) {
            throw '起動ファイルのパスにリンクを使用できません。'
        }
        $cursor = [IO.Path]::GetDirectoryName($cursor)
    }
}

if (-not $VerifyOnly -and -not $PublicSettings -and (-not $UnifiedConsole -or $env:AOITALK_UNIFIED_CONSOLE -ne '1')) {
    throw 'Windows Supervisor の Backend 子プロセスから起動してください。'
}
$source = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$root = $source
if ($source -cmatch '\\\.local\\runtime\\[a-f0-9]{40}$') {
    $root = [IO.Path]::GetFullPath((Join-Path $source '..\..\..'))
} elseif (-not $PublicSettings) {
    # The resident supervisor always calls this path. Forward to the selected
    # commit before loading any application or build helper.
    $store = Join-Path $root 'cache\native-runtime'
    $pointer = Join-Path $store 'current.json'
    Assert-PhysicalBootFile $pointer
    $generation = (Get-Content -LiteralPath $pointer -Raw -Encoding UTF8 | ConvertFrom-Json).current
    if ($generation -cnotmatch '^[a-f0-9]{64}$') { throw '実行世代が不正です。' }
    $manifest = Join-Path $store "generations\$generation\manifest.json"
    Assert-PhysicalBootFile $manifest
    if ((Get-FileHash -LiteralPath $manifest -Algorithm SHA256).Hash -ne $generation) {
        throw '実行世代のマニフェストが一致しません。'
    }
    $revision = (Get-Content -LiteralPath $manifest -Raw -Encoding UTF8 | ConvertFrom-Json).revision
    if ($revision -cnotmatch '^[a-f0-9]{40}$') { throw '起動ソースのコミットが不正です。' }
    $entry = Join-Path $root ".local\runtime\$revision\scripts\start_aoitalk_native.ps1"
    Assert-PhysicalBootFile $entry
    & $entry @PSBoundParameters
    exit $LASTEXITCODE
}
$gateway = Join-Path (Split-Path -Parent $root) '85_CaddyGateway'
$brandingScript = Join-Path $gateway 'scripts\AoiTalk-Branding.ps1'
$gatewayConfig = Join-Path $gateway 'config\services.json'
$bootstrap = Join-Path $PSScriptRoot 'start_native.py'
$python = Join-Path $root 'venv\Scripts\python.exe'
if ($VerifyOnly -and $env:LOCAL_CHECK_PYTHON) {
    # This mirrors check.ps1 for a disposable checkout with no duplicate venv.
    $python = $env:LOCAL_CHECK_PYTHON
}
foreach ($file in @($brandingScript, $gatewayConfig, $bootstrap)) {
    Assert-PhysicalBootFile $file
}

# 85 owns the presentation values and port bindings. Its .next-only build
# validator is not run for a native generation. Verify the real DLL and UI
# against these values before handing control to main.py.
. $brandingScript
$branding = Get-AoiTalkBrandingConfiguration -ConfigPath $gatewayConfig
$document = Get-Content -LiteralPath $gatewayConfig -Raw -Encoding UTF8 | ConvertFrom-Json
$service = @($document.services | Where-Object { $_.id -ceq 'at' })
if ($service.Count -ne 1 -or $branding.BasePath -cne '/at' -or
    $branding.NextPort -ne $FrontendPort -or
    $service[0].connection.apiUpstream -notin @("127.0.0.1:$BackendPort", "localhost:$BackendPort")) {
    throw '85 の API・Web 接続先が Supervisor の登録と一致しません。'
}

# A new process receives both public naming conventions. A direct verify-only
# run must not alter the operator's environment or start a second app.
$info = [Diagnostics.ProcessStartInfo]::new()
$info.FileName = $python
$info.WorkingDirectory = $root
$info.UseShellExecute = $false
$info.CreateNoWindow = $true
$info.RedirectStandardInput = $true
$info.Arguments = '-I -B -u "{0}" --backend-port {1} --frontend-port {2}' -f $bootstrap, $BackendPort, $FrontendPort
if ($VerifyOnly) { $info.Arguments += ' --verify-only' }

$public = @{
    AOITALK_BROWSER_TITLE            = $branding.Title
    AOITALK_BROWSER_ICON             = $branding.Icon
    AOITALK_BROWSER_BRANDING_ORIGINS = $branding.BrandingOrigins
    AOITALK_PUBLIC_BASE_PATH         = $branding.BasePath
    AOITALK_NEXT_PORT                = [string]$branding.NextPort
    NEXT_PUBLIC_BROWSER_TITLE        = $branding.Title
    NEXT_PUBLIC_BROWSER_ICON         = $branding.Icon
    NEXT_PUBLIC_BROWSER_BRANDING_ORIGINS = $branding.BrandingOrigins
    NEXT_PUBLIC_BASE_PATH            = $branding.BasePath
    NEXT_PORT                        = [string]$branding.NextPort
}
if ($PublicSettings) {
    # The restart operator obtains only these allowlisted presentation values.
    # No service environment, authentication inputs or production state.
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    [Console]::Out.WriteLine(($public | ConvertTo-Json -Compress))
    exit 0
}
Assert-PhysicalBootFile $python
foreach ($pair in $public.GetEnumerator()) {
    $info.EnvironmentVariables[$pair.Key] = [string]$pair.Value
}

# The resident supervisor may predate the current Gateway configuration.
# These flags belong to the backend child only, never the public build settings.
$info.EnvironmentVariables['AOITALK_WAN_DIRECT_ENABLED'] = '0'
$info.EnvironmentVariables['AOITALK_ATLAS_DIRECT_ENABLED'] = '0'
$at = $service[0]
if ($at.connection.enabled -is [bool] -and $at.connection.enabled -and
    $at.wanDirect.enabled -is [bool] -and $at.wanDirect.enabled -and
    $at.wanDirect.origin -ceq 'https://at.direct.nk-h01.f5.si' -and
    $at.wanDirect.audience -ceq 'at') {
    $info.EnvironmentVariables['AOITALK_WAN_DIRECT_ENABLED'] = '1'
    $atlas = @($document.services | Where-Object { $_.id -ceq 'mediaatlas' })
    if ($atlas.Count -eq 1 -and $atlas[0].webReader.directEnabled -is [bool] -and
        $atlas[0].webReader.directEnabled -and
        $atlas[0].webReader.directOrigin -ceq 'https://atlas.direct.nk-h01.f5.si') {
        $info.EnvironmentVariables['AOITALK_ATLAS_DIRECT_ENABLED'] = '1'
    }
}

# Standard out and error flow directly to the existing Supervisor pipe.
# Wait only for the launcher; background services may have independent owners.
$process = [Diagnostics.Process]::new()
$process.StartInfo = $info
try {
    if (-not $process.Start()) { throw '起動前検証を開始できませんでした。' }
    $process.StandardInput.Close()
    $process.WaitForExit()
    $exitCode = $process.ExitCode
} finally {
    $process.Dispose()
}
exit $exitCode
