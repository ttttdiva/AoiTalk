# リポジトリ直下から PowerShell 7 で実行する。
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$root = (Resolve-Path "$PSScriptRoot/../..").Path
if ((Get-Location).Path -ne $root) { throw "リポジトリ直下で実行してください。" }
$venv = Join-Path $PSScriptRoot 'venv'
foreach ($dir in @('apps', 'apps/terrarium', 'apps/terrarium/venv', 'temp')) {
    $entry = Get-Item -LiteralPath $dir -Force -ErrorAction SilentlyContinue
    if ($entry -and ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "リンク先にインストールできません。 $dir"
    }
}
$scratch = Join-Path $root "temp/kt-setup-$([guid]::NewGuid().ToString('N'))"
$old = $env:TEMP, $env:TMP, $env:TMPDIR
try {
    New-Item -ItemType Directory -Path $scratch -Force | Out-Null
    $env:TEMP = $env:TMP = $env:TMPDIR = $scratch
    if (!(Test-Path "$venv/Scripts/python.exe")) { uv venv --python 3.13 $venv }
    & "$venv/Scripts/python.exe" -I -c "import sys; sys.exit(sys.version_info[:2] != (3, 13))"
    uv pip sync --python "$venv/Scripts/python.exe" --require-hashes "$PSScriptRoot/requirements.lock"
    uv pip check --python "$venv/Scripts/python.exe"
} finally {
    $env:TEMP, $env:TMP, $env:TMPDIR = $old
    if ((Resolve-Path -LiteralPath $scratch).Path -eq $scratch) {
        Remove-Item -LiteralPath $scratch -Recurse -Force
    }
}
