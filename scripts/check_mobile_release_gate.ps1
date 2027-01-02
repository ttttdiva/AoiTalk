param(
    [string]$Base = "",
    [string]$Target = "HEAD",
    [switch]$ReleaseDisabled
)

$ErrorActionPreference = "Stop"

# Git emits UTF-8 JSON; Windows PowerShell otherwise decodes its output using the legacy console code page.
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

if (-not $Base) {
    $upstream = & git rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>$null
    if ($LASTEXITCODE -eq 0 -and $upstream -and $upstream -ne '@{u}') {
        $Base = $upstream.Trim()
    } else {
        & git show-ref --verify --quiet refs/remotes/origin/main
        if ($LASTEXITCODE -eq 0) {
            $Base = "origin/main"
        } else {
            & git show-ref --verify --quiet refs/remotes/origin/master
            if ($LASTEXITCODE -eq 0) {
                $Base = "origin/master"
            } else {
                $Base = "HEAD~1"
            }
        }
    }
}

# Resolve both revisions before computing the diff. A misspelled ref cannot
# turn a failed git diff into an empty, successful release gate.
foreach ($ref in @($Base, $Target)) {
    & git rev-parse --verify --end-of-options "$ref^{commit}" 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Invalid release revision: $ref" }
}
$files = @(& git -c core.quotepath=false diff --no-renames --name-only "$Base..$Target" --)
if ($LASTEXITCODE -ne 0) { throw 'Unable to compare Mobile release revisions.' }
$mobile = @($files | Where-Object { $_ -match '^(?:(?:apps/mobile|crates/(android|core)|mobile|shared|resources/(chat-background|seethrough-rig/runtime))/|resources/seethrough-rig/release\.json$|scripts/stage_mobile_runtime\.py$)' })
$required = $mobile.Count -gt 0 -and -not $ReleaseDisabled

function Read-MobileConfig([string]$Ref, [switch]$Historical) {
    $path = 'apps/mobile/release.json'
    $paths = @(& git ls-tree --name-only $Ref -- $path)
    if ($LASTEXITCODE -ne 0) { throw "Cannot inspect Mobile source at $Ref" }
    if (!$paths.Count -and $Historical) { $path = 'mobile/app.json' }
    $raw = @(& git show ("{0}:{1}" -f $Ref,$path) 2>$null)
    if ($LASTEXITCODE -ne 0 -or !$raw) { throw "Missing $path at $Ref" }
    $config = ($raw -join [Environment]::NewLine) | ConvertFrom-Json
    if ($path -eq 'mobile/app.json') {
        $name = $config.expo.version
        $code = $config.expo.android.versionCode
        $package = $config.expo.android.package
    } else {
        $name = $config.versionName
        $code = $config.versionCode
        $package = $config.applicationId
        if ($config.certificateSha256 -cne 'b14c3548d6da827fbb5e506ad25632f4d0933cae5ec0ad1080a8d195933ab135') { throw "Invalid Mobile signing certificate at $Ref" }
    }
    if ($package -cne 'com.aoitalk.mobile' -or $name -isnot [string] -or $name -cnotmatch '^(?:0|[1-9][0-9]{0,9})(?:\.(?:0|[1-9][0-9]{0,9})){2}\z' -or
        ($code -isnot [int] -and $code -isnot [long]) -or $code -lt 1 -or $code -gt 2100000000) {
        throw "Invalid Mobile version or applicationId at $Ref"
    }
    return [pscustomobject]@{ Name = [version]$name; Code = [int]$code }
}

$versionBumpValid = $true
$versionBumpError = ""
if ($required) {
    try {
        $before = Read-MobileConfig $Base -Historical
        $after = Read-MobileConfig $Target
        if ($after.Name -le $before.Name) { throw "versionName must increase ($($before.Name) -> $($after.Name))." }
        if ($after.Code -le $before.Code) { throw "versionCode must increase ($($before.Code) -> $($after.Code))." }
    } catch {
        $versionBumpValid = $false
        $versionBumpError = $_.Exception.Message
    }
}

"BASE=$Base"
"TARGET=$Target"
"MOBILE_CHANGED=$($mobile.Count -gt 0)"
"RELEASE_REQUIRED=$required"
if ($mobile.Count) {
    "MOBILE_FILES:"
    $mobile | ForEach-Object { "- $_" }
}
if ($required) {
    "REQUIRED_ACTIONS:"
    "- Kotlin compile, release lint and local unit tests"
    "- version/versionCode bump"
    "- APK build"
    "- GitHub Release upload"
    "- latest.json update"
    "VERSION_BUMP_VALID=$versionBumpValid"
    if (-not $versionBumpValid) {
        "VERSION_BUMP_ERROR=$versionBumpError"
        exit 1
    }
}
