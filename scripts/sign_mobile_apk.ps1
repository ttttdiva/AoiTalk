#requires -Version 7.4
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$UnsignedApk,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-fA-F]{64}$')][string]$UnsignedSha256,
    [Parameter(Mandatory)][string]$ApkPath
)
$ErrorActionPreference = 'Stop'
if (!$IsWindows) { throw 'This signing identity is protected by Windows CurrentUser DPAPI.' }
$python = $env:AOITALK_RELEASE_PYTHON
if (!$python -or ![IO.Path]::IsPathFullyQualified($python) -or !(Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'A configured release Python is required.'
}
if ((Get-Location).ProviderPath -ne (Split-Path $PSScriptRoot -Parent)) {
    throw 'Run the signer from the verified release checkout.'
}
& $python -B (Join-Path $PSScriptRoot 'sign_mobile_apk.py') --unsigned $UnsignedApk --sha256 $UnsignedSha256 --output $ApkPath
if ($LASTEXITCODE) { throw 'Mobile signing failed.' }
