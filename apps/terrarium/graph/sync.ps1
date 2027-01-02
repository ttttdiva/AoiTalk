# Rebuild just the embedded KohakuTerrarium Graph, from an existing upstream clone.
param([Parameter(Mandatory)][string]$Checkout)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$root = (Resolve-Path "$PSScriptRoot/../../..").Path
if ((Get-Location).Path -ne $root) { throw 'AoiTalk のルートで実行してください' }
$revision = '3f1dbd8b2c41e06f49e066b08fbd28359fa78f71'
if ((git -C $Checkout rev-parse 'v3.0.5^{commit}') -ne $revision) { throw 'KT のタグが一致しません' }
$dest = Join-Path $root 'shared/kohaku'
foreach ($directory in @($dest, "$root/temp")) {
    $at = [IO.DirectoryInfo]$directory
    while ($at -and $at.FullName -ne $root) {
        if ($at.Exists -and $at.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw $at.FullName }
        $at = $at.Parent
    }
}
$scratch = Join-Path $root "temp/kt-graph-$([guid]::NewGuid().ToString('N'))"
$old = $env:TEMP, $env:TMP, $env:TMPDIR
New-Item -ItemType Directory -Path $scratch | Out-Null
try {
    $env:TEMP = $env:TMP = $env:TMPDIR = $scratch
    git -C $Checkout archive --format=tar --output="$scratch/kt.tar" $revision LICENSE LICENSE-figures.md src/kohakuterrarium src/kohakuterrarium-frontend
    tar -xf "$scratch/kt.tar" -C $scratch
    $web = "$scratch/src/kohakuterrarium-frontend"
    Copy-Item "$PSScriptRoot/*.js", "$PSScriptRoot/*.mjs", "$PSScriptRoot/*.vue", "$PSScriptRoot/*.css" -Destination $web
    $chat = "$root/apps/web/src/features/chat"
    Copy-Item "$chat/providerLogoPaths.ts", "$chat/providerBrands.ts", "$chat/provider-logos/aoitalk.svg", "$chat/provider-logos/sglang.png" -Destination $web
    Push-Location $web
    try {
        npm ci --ignore-scripts --no-audit --no-fund
        node build.mjs
        $bundle = Get-Content dist/graph.js -Raw -Encoding utf8
        if (-not $bundle.Contains('deleteOutput') -or $bundle.Contains('/runtime/graph') -or $bundle.Contains('/sessions/topology/')) {
            throw 'KT の接続層と Graph の取り込みを確認してください'
        }
        New-Item -ItemType Directory -Force -Path $dest | Out-Null
        foreach ($file in 'graph.js','graph.css') {
            $notice = '/*! KohakuTerrarium 3.0.5 | Graph modified by AoiTalk | see LICENSE.txt, apps/terrarium/graph/CHANGE.md */'
            $data = Get-Content "dist/$file" -Raw -Encoding utf8
            [IO.File]::WriteAllText("$dest/$file", $notice + [Environment]::NewLine + $data.TrimEnd() + [Environment]::NewLine)
        }
        Get-Content "$scratch/LICENSE",dist/notices.txt -Encoding utf8 | ForEach-Object { $_.TrimEnd() } |
            Set-Content "$dest/LICENSE.txt" -Encoding utf8
        Get-Content providerLogoPaths.ts -TotalCount 7 -Encoding utf8 | Add-Content "$dest/LICENSE.txt" -Encoding utf8
    } finally {
        Pop-Location
    }
} finally {
    $env:TEMP, $env:TMP, $env:TMPDIR = $old
    if ((Resolve-Path -LiteralPath $scratch).Path -eq $scratch -and
        (Split-Path $scratch -Parent) -eq (Join-Path $root 'temp') -and
        !((Get-Item -LiteralPath $scratch).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        Remove-Item -LiteralPath $scratch -Recurse -Force
    }
}
