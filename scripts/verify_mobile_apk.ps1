param(
    [Parameter(Mandatory = $true)]
    [string]$ApkPath,
    [string]$ExpectedVersion = "",
    [string]$ExpectedVersionCode = "",
    [string]$VerificationPython = "",
    [switch]$RequireUnsigned,
    [switch]$RequireX86_64
)

$ErrorActionPreference = "Stop"

$resolvedApk = (Resolve-Path -LiteralPath $ApkPath).Path
$sdkRoots = @(
    $env:ANDROID_SDK_ROOT,
    $env:ANDROID_HOME,
    $(if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA "Android\Sdk" })
) | Where-Object { $_ } | Select-Object -Unique

$analyzerName = if ($env:OS -eq 'Windows_NT') { 'apkanalyzer.bat' } else { 'apkanalyzer' }
$apkAnalyzer = $null
foreach ($sdkRoot in $sdkRoots) {
    $dir = Join-Path $sdkRoot 'cmdline-tools'
    $latest = Join-Path $dir "latest/bin/$analyzerName"
    if (Test-Path -LiteralPath $latest -PathType Leaf) { $apkAnalyzer = $latest; break }
    if (Test-Path -LiteralPath $dir -PathType Container) {
        $apkAnalyzer = Get-ChildItem -LiteralPath $dir -Recurse -File -Filter $analyzerName |
            Sort-Object FullName -Descending | Select-Object -First 1 -ExpandProperty FullName
        if ($apkAnalyzer) { break }
    }
}
if (!$apkAnalyzer) { throw "Android SDK $analyzerName not found." }
$releaseInfo = Get-Content -LiteralPath (Join-Path $PSScriptRoot '../apps/mobile/release.json') -Encoding UTF8 -Raw | ConvertFrom-Json
if ($releaseInfo.applicationId -cne 'com.aoitalk.mobile' -or
    ($ExpectedVersion -and $releaseInfo.versionName -cne $ExpectedVersion) -or
    ($ExpectedVersionCode -and [string]$releaseInfo.versionCode -cne $ExpectedVersionCode)) {
    throw 'Expected APK identity differs from the pinned Compose release.'
}

function Read-ApkInfo([string[]]$Arguments) {
    $result = @(& $apkAnalyzer @Arguments $resolvedApk)
    if ($LASTEXITCODE -ne 0 -or !$result) { throw "apkanalyzer $($Arguments -join ' ') failed (exit=$LASTEXITCODE)." }
    return ($result -join [Environment]::NewLine).Trim()
}

$previous = $env:_JAVA_OPTIONS
try {
    Remove-Item Env:\_JAVA_OPTIONS -ErrorAction SilentlyContinue
    if ($env:TEMP) { $env:_JAVA_OPTIONS = '-Djava.io.tmpdir="' + $env:TEMP.Replace('\','/') + '"' }
    $actualVersion = Read-ApkInfo @('manifest', 'version-name')
    $actualVersionCode = Read-ApkInfo @('manifest', 'version-code')
    $package = Read-ApkInfo @('manifest', 'application-id')
    if ($actualVersion -cne $releaseInfo.versionName -or $actualVersionCode -cne [string]$releaseInfo.versionCode -or
        $package -cne 'com.aoitalk.mobile') { throw 'APK package, versionName or versionCode differs from release.json.' }
    if ((Read-ApkInfo @('manifest', 'min-sdk')) -cne '28' -or (Read-ApkInfo @('manifest', 'debuggable')) -cne 'false') {
        throw 'Release APK must require API 28 and must not be debuggable.'
    }
    [xml]$xml = Read-ApkInfo @('manifest', 'print')
    $ns = [System.Xml.XmlNamespaceManager]::new($xml.NameTable)
    $ns.AddNamespace('android','http://schemas.android.com/apk/res/android')
    if (!$xml.SelectSingleNode('/manifest/uses-permission[@android:name="android.permission.REQUEST_INSTALL_PACKAGES"]', $ns)) {
        throw 'Missing REQUEST_INSTALL_PACKAGES.'
    }
    $receiver = '/manifest/application/receiver[(@android:name="com.aoitalk.mobile.notifications.TaskReminderReceiver" or @android:name=".notifications.TaskReminderReceiver") and @android:exported="false"]'
    if ($xml.SelectNodes($receiver,$ns).Count -ne 1) { throw 'Missing private Task reminder receiver.' }
    $provider = '/manifest/application/provider[@android:name="androidx.core.content.FileProvider" and @android:authorities="com.aoitalk.mobile.updates" and @android:exported="false" and @android:grantUriPermissions="true"]/meta-data[@android:name="android.support.FILE_PROVIDER_PATHS" and @android:resource]'
    if (!$xml.SelectSingleNode($provider, $ns)) { throw 'Missing private update FileProvider or grant metadata.' }
    $classes = Read-ApkInfo @('dex','packages','--defined-only')
    foreach ($required in @('com.aoitalk.mobile.MobileUpdater','com.aoitalk.mobile.MainActivity','androidx.core.content.FileProvider')) {
        if ($classes -cnotmatch ('(?m)(?:^|\s)' + [regex]::Escape($required) + '\s*$')) {
            throw "Required class not defined in release DEX: $required"
        }
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [IO.Compression.ZipFile]::OpenRead($resolvedApk)
    try {
        $libs = @($zip.Entries.FullName | Where-Object { $_ -cmatch '^lib/[^/]+/[^/]+\.so$' })
        if ($libs.Count) {
            $requiredAbi = @('arm64-v8a')
            if ($RequireX86_64) { $requiredAbi += 'x86_64' }
            foreach ($abi in $requiredAbi) {
                $paths = @($libs | Where-Object { $_.StartsWith("lib/$abi/") })
                foreach ($lib in $libs) {
                    if (("lib/$abi/" + $lib.Split('/')[-1]) -cnotin $paths) {
                        throw "Missing Android native library for $abi."
                    }
                }
            }
        }
        if ($RequireUnsigned -and @($zip.Entries.FullName | Where-Object { $_ -match '^META-INF/.*\.(RSA|DSA|EC|SF)$' }).Count) {
            throw 'Unsigned Compose build already has a JAR signature.'
        }
    } finally { $zip.Dispose() }

    if ($RequireUnsigned) {
        # The APK signing block ends immediately before the ZIP central directory.
        $stream = [IO.File]::OpenRead($resolvedApk)
        try {
            $length = [int][Math]::Min([long]65557, $stream.Length)
            $tail = [byte[]]::new($length)
            $stream.Position = $stream.Length - $length
            if ($stream.Read($tail,0,$length) -ne $length) { throw 'Truncated APK.' }
            $index = $length - 22
            while ($index -ge 0 -and ([BitConverter]::ToUInt32($tail,$index) -ne 0x06054b50 -or
                ($index + 22 + [BitConverter]::ToUInt16($tail,$index+20)) -ne $length)) { $index-- }
            if ($index -lt 0) { throw 'Missing APK central directory.' }
            $central = [BitConverter]::ToUInt32($tail,$index+16)
            if ($central -lt 16 -or $central -gt $stream.Length) { throw 'Invalid APK central directory.' }
            $stream.Position = $central - 16
            $magic = [byte[]]::new(16)
            if ($stream.Read($magic,0,16) -ne 16 -or [Text.Encoding]::ASCII.GetString($magic) -ceq 'APK Sig Block 42') {
                throw 'Expected unsigned Gradle output before signing.'
            }
        } finally { $stream.Dispose() }
    }
    if (!$VerificationPython) {
        $VerificationPython = if ($env:AOITALK_RELEASE_PYTHON) {
            $env:AOITALK_RELEASE_PYTHON
        } else {
            Join-Path $PSScriptRoot '../venv/Scripts/python.exe'
        }
    }
    if (![IO.Path]::IsPathRooted($VerificationPython) -or
        !(Test-Path -LiteralPath $VerificationPython -PathType Leaf)) {
        throw 'The pinned verification Python is unavailable.'
    }
    & $VerificationPython -B (Join-Path $PSScriptRoot 'stage_mobile_runtime.py') --verify-apk $resolvedApk
    if ($LASTEXITCODE -ne 0) { throw 'Embedded playback content or Android native library mismatch.' }
    Write-Output 'APK_PRIVATE_REMINDER_RECEIVER=True'
    Write-Output 'APK_PLAYBACK_ASSETS=True'
    Write-Output 'APK_VERIFIED=True'
    Write-Output "APK_PATH=$resolvedApk"
    Write-Output "APK_VERSION=$actualVersion"
    Write-Output "APK_VERSION_CODE=$actualVersionCode"
    Write-Output "APK_PACKAGE=$package"
    Write-Output 'APK_MIN_SDK=28'
    Write-Output 'APK_INSTALLER_MODULE=True'
    Write-Output 'APK_FILE_PROVIDER=True'
    Write-Output 'REQUEST_INSTALL_PACKAGES=True'
} finally {
    if ($null -eq $previous) { Remove-Item Env:\_JAVA_OPTIONS -ErrorAction SilentlyContinue }
    else { $env:_JAVA_OPTIONS = $previous }
}
