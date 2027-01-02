# Reuse the dedicated QA AVD without exporting or recreating its login.
[CmdletBinding()]
param(
    [string]$Avd = 'AoiTalkQa345_20261106',
    [ValidateRange(5554,5584)][int]$EmulatorPort = 5564,
    [ValidateRange(1,65535)][int]$ApiPort = 3000,
    [string]$ApkPath = '',
    [switch]$SkipInstall,
    [switch]$Headless,
    [ValidateSet('angle_indirect','host','swiftshader_indirect')][string]$GpuMode = 'angle_indirect',
    [ValidateRange(10,600)][int]$BootTimeoutSeconds = 180
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if ($EmulatorPort % 2 -ne 0) { throw 'EmulatorPort must be even.' }
$root = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$adb = (Get-Command adb -ErrorAction Stop).Source
$emulator = (Get-Command emulator -ErrorAction Stop).Source
$package = 'com.aoitalk.mobile'

function Invoke-Adb([string[]]$Arguments) {
    $result = @(& $adb @Arguments 2>&1)
    if ($LASTEXITCODE -ne 0) { throw "ADB operation failed: $($Arguments[0])" }
    return $result
}
function Find-QaSerial {
    $matchesAvd = @()
    foreach ($line in (Invoke-Adb -Arguments @('devices'))) {
        if ($line -match '^(emulator-\d+)\s+device\b') {
            $candidate = $Matches[1]
            $response = @(& $adb -s $candidate emu avd name 2>$null)
            if ($LASTEXITCODE -eq 0 -and @($response | ForEach-Object { "$_".Trim() }) -contains $Avd) {
                $matchesAvd += $candidate
            }
        }
    }
    if ($matchesAvd.Count -gt 1) { throw 'Multiple instances of the requested QA AVD are online.' }
    if ($matchesAvd.Count -eq 1) { return $matchesAvd[0] }
    return $null
}

$avds = @(& $emulator -list-avds)
if ($LASTEXITCODE -ne 0 -or $Avd -notin $avds) { throw "QA AVD not found: $Avd" }
# Use the lightweight identity challenge rather than generating the entire
# OpenAPI document while a large synchronization or build is in progress.
$endpoint = "http://127.0.0.1:$ApiPort"
$namespace = [uri]::EscapeDataString($endpoint)
$proof = $null
$readyDeadline = (Get-Date).AddSeconds(45)
do {
    $nonce = [guid]::NewGuid().ToString('N')
    try {
        $candidate = Invoke-RestMethod -Uri "$endpoint/api/mobile/server-identity/challenge?nonce=$nonce&target_namespace=$namespace" -Headers @{'X-AoiTalk-SDK-Gateway'='identity-probe-v1';Accept='application/json'} -TimeoutSec 10
        if ($candidate.protocol_version -eq 2 -and $candidate.algorithm -eq 'Ed25519' -and
            $candidate.nonce -eq $nonce -and $candidate.target_namespace -eq $endpoint -and
            $candidate.server_id -match '^[0-9a-f]{64}$' -and $candidate.signature) {
            $proof = $candidate
            break
        }
    } catch {
        # A busy or restarting local API can transiently time out.
    }
    Start-Sleep -Seconds 2
} while ((Get-Date) -lt $readyDeadline)
if (-not $proof) {
    throw 'The selected local server did not return the expected AoiTalk identity challenge.'
}
# This readiness check never replaces the mobile client's cryptographic verification.
$release = Get-Content -LiteralPath (Join-Path $root 'apps/mobile/release.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if ($release.applicationId -cne $package) { throw 'Unexpected applicationId for data-preserving QA.' }
$version = $release.versionName
if (-not $SkipInstall) {
    if (-not $ApkPath) {
        $ApkPath = Join-Path $root "artifacts/releases/mobile/v$version/aoitalk-mobile.apk"
    }
    $ApkPath = (Resolve-Path -LiteralPath $ApkPath).Path
    $verifiedHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $ApkPath).Hash
    $python = if ($env:LOCAL_CHECK_PYTHON) { $env:LOCAL_CHECK_PYTHON } else { Join-Path $root 'venv/Scripts/python.exe' }
    & $python -B (Join-Path $root 'scripts/mobile_release_manifest.py') verify-apk --project-root $root --apk-path $ApkPath
    if ($LASTEXITCODE -ne 0) { throw 'APK identity, updater or signature check failed.' }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [IO.Compression.ZipFile]::OpenRead($ApkPath)
    try {
        $libs = @($archive.Entries.FullName | Where-Object { $_ -cmatch '^lib/[^/]+/[^/]+\.so$' })
        foreach ($lib in $libs) {
            if (("lib/x86_64/" + $lib.Split('/')[-1]) -cnotin $libs) {
                throw 'APK native dependencies are incomplete for the x86_64 emulator.'
            }
        }
    } finally { $archive.Dispose() }
}
$serial = Find-QaSerial
if (-not $serial) {
    $targetSerial = "emulator-$EmulatorPort"
    if (@(Invoke-Adb -Arguments @('devices') | Where-Object { $_ -match "^$targetSerial\s" }).Count) {
        throw 'The requested emulator port is occupied or offline. No existing device was modified.'
    }
    $running = @(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
        $_.Name -match '^(emulator|qemu-system-x86_64)\.exe$' -and
        $_.CommandLine -match "(?i)(?:-avd\s+|@)[`"]?$([regex]::Escape($Avd))(?:[`"]|\s|$)"
    })
    if ($running.Count) {
        throw 'The requested AVD is already starting or offline; do not start a duplicate instance.'
    }
    # ANGLE on the host GPU by default: SwiftShader software rendering cannot
    # draw the 3D companion models (112 stays blank), and plain host mode
    # breaks WebGL context creation on the old android-34 AVD. Pass
    # -GpuMode swiftshader_indirect only on machines without a GPU.
    # Do not load stale snapshots, wipe the AVD, or copy its credential store.
    # Normal AVD userdata persists across shutdown and cold boot.
    $launch = @('-avd', $Avd, '-port', "$EmulatorPort", '-no-snapshot-load', '-no-snapshot-save', '-no-audio', '-gpu', $GpuMode)
    if ($Headless) { $launch += '-no-window' }
    Start-Process -FilePath $emulator -ArgumentList $launch -WindowStyle Hidden | Out-Null
    $deadline = (Get-Date).AddSeconds($BootTimeoutSeconds)
    do {
        Start-Sleep -Seconds 2
        $serial = Find-QaSerial
    } while (-not $serial -and (Get-Date) -lt $deadline)
    if (-not $serial) { throw 'QA AVD did not become available.' }
}
$deadline = (Get-Date).AddSeconds($BootTimeoutSeconds)
do {
    $boot = @(& $adb -s $serial shell getprop sys.boot_completed 2>$null) -join ''
    if ($boot.Trim() -eq '1') { break }
    Start-Sleep -Seconds 2
} while ((Get-Date) -lt $deadline)
if ($boot.Trim() -ne '1') { throw 'QA AVD did not finish booting.' }
$abi = (Invoke-Adb -Arguments @('-s',$serial,'shell','getprop','ro.product.cpu.abi')) -join ''
if ($abi.Trim() -ne 'x86_64') { throw 'Unexpected QA AVD ABI.' }
# Re-establish the route after every host/ADB/emulator restart. This is not an
# authentication bypass; the app still verifies the pinned server identity.
Invoke-Adb -Arguments @('-s',$serial,'reverse',"tcp:$ApiPort","tcp:$ApiPort") | Out-Null
if (-not $SkipInstall) {
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $ApkPath).Hash -cne $verifiedHash) {
        throw 'The verified APK changed before installation.'
    }
    Invoke-Adb -Arguments @('-s',$serial,'install','-r',$ApkPath) | Out-Null
}
Invoke-Adb -Arguments @('-s',$serial,'shell','am','start','-W','-n',"$package/.MainActivity") | Out-Null
$info = @(Invoke-Adb -Arguments @('-s',$serial,'shell','dumpsys','package',$package))
$versionLine = @($info | Where-Object { $_ -match '^\s*versionName=' } | Select-Object -First 1)
$installedVersion = ("$versionLine" -replace '^\s*versionName=','').Trim()
$codeLine = @($info | Where-Object { $_ -match '^\s*versionCode=' } | Select-Object -First 1)
if ($installedVersion -cne $version -or "$codeLine" -notmatch ('^\s*versionCode=' + [regex]::Escape([string]$release.versionCode) + '(\s|$)')) {
    throw 'The installed package does not match the requested Compose release.'
}
[pscustomobject]@{
    avd = $Avd
    serial = $serial
    endpoint = $endpoint
    installedVersion = $installedVersion
    login = 'Unverified. Confirm the authenticated UI and retained data before approving the release.'
    physicalDeviceModified = $false
} | ConvertTo-Json -Compress
