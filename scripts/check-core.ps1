# Standard local verification entry point (PowerShell 7).
[CmdletBinding()]
param([switch]$Plan, [switch]$Full, [ValidateSet('All','Contracts','Backend','Frontend','Mobile','FormalSpecs','Rust','Solid','Android','ManagedBrowser','Enterprise')][string]$Scope='All', [string]$TestPath='')
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$Python = $env:LOCAL_CHECK_PYTHON
if (!$Python) {
    foreach ($candidate in @('venv/Scripts/python.exe', 'venv/bin/python')) {
        $path = Join-Path $root $candidate
        if (Test-Path -LiteralPath $path -PathType Leaf) { $Python = $path; break }
    }
}
if (!$Python -and $env:VIRTUAL_ENV) { $Python = Join-Path $env:VIRTUAL_ENV 'Scripts/python.exe' }
if (!$Python) { $Python = 'python' }
$Scratch = Join-Path (Join-Path $root '.runtime/owned') ('local-check-' + [guid]::NewGuid().ToString('N'))
$TaskRoot=$Scratch
$Scratch=Join-Path $TaskRoot 'tmp'
$scratchCreated=$false
function Assert-AoiTalkCheckDirectory {
    $base = [IO.Path]::GetFullPath((Join-Path $root '.runtime/owned'))
    $full = [IO.Path]::GetFullPath($TaskRoot)
    if ([IO.Path]::GetDirectoryName($full) -ne $base -or
        [IO.Path]::GetFileName($full) -cnotmatch '^local-check-[0-9a-f]{32}$' -or
        [IO.Path]::GetFullPath($Scratch) -ne (Join-Path $full 'tmp')) {
        throw "Unexpected check directory: $TaskRoot"
    }
    foreach ($path in @($root,(Join-Path $root '.runtime'),$base,$full,$Scratch)) {
        $entry=Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
        if ($entry -and (!$entry.PSIsContainer -or ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint))) {
            throw "Unexpected verification path: $path"
        }
    }
}
$oldEnv = @{}
foreach ($key in @('TEMP','TMP','TMPDIR','PYTHONDONTWRITEBYTECODE','PATH','COVERAGE_FILE','PYTEST_DEBUG_TEMPROOT','AOITALK_TEST_TMP','AOITALK_BROWSER_QA_ROOT','PYO3_PYTHON','AOITALK_NATIVE_PROFILE','PLAYWRIGHT_BROWSERS_PATH')) {
    $oldEnv[$key] = [Environment]::GetEnvironmentVariable($key,'Process')
}
function Write-LocalCheckEvent([string]$State,[string]$Directory,[string]$Program,[string[]]$Arguments) {
    if (!$env:LOCAL_CHECK_EVENT_FILE) { return }
    if ($State -eq 'start') {
        [Console]::Out.WriteLine('[LOCAL_CHECK_STEP_START]')
        [Console]::Error.WriteLine('[LOCAL_CHECK_STEP_START]')
    }
    $name=[IO.Path]::GetFileName($Program)
    $argsText=($Arguments | Select-Object -First 7) -join ' '
    if ($Arguments.Count -gt 7) { $argsText+=" ... ($($Arguments.Count) args)" }
    $label="[$Directory] $name $argsText"
    if ($label.Length -gt 250) { $label=$label.Substring(0,247)+'...' }
    $event=@{state=$State;label=$label;utc=[DateTime]::UtcNow.ToString('o')} | ConvertTo-Json -Compress
    [IO.File]::AppendAllText($env:LOCAL_CHECK_EVENT_FILE,$event+[Environment]::NewLine,[Text.UTF8Encoding]::new($false))
}

function Step([string]$Directory, [string]$Program, [string[]]$Arguments) {
    $cwd = Join-Path $root $Directory
    Write-Host "[$Directory] $Program $($Arguments -join ' ')"
    if ($Plan) { return }
    Write-LocalCheckEvent 'start' $Directory $Program $Arguments
    if (!(Test-Path -LiteralPath $cwd -PathType Container)) { throw "Check directory missing: $cwd" }
    Push-Location -LiteralPath $cwd
    try {
        & $Program @Arguments
        if ($LASTEXITCODE -ne 0) { throw "$Program failed (exit $LASTEXITCODE) in $cwd" }
        Write-LocalCheckEvent 'pass' $Directory $Program $Arguments
    } catch {
        Write-LocalCheckEvent 'fail' $Directory $Program $Arguments
        throw
    } finally { Pop-Location }
}
function Npm([string]$Directory,[string[]]$Arguments) { Step $Directory 'npm.cmd' $Arguments }
function Pytest([string]$Directory,[string[]]$Arguments) {
    Step $Directory $Python (@('-B','-m','pytest','-q','-p','no:cacheprovider') + $Arguments)
}
function NodeTests([string]$Directory,[string]$Pattern) {
    $dir = Join-Path $root $Directory
    $paths = @(Get-ChildItem -LiteralPath $dir -File -Filter $Pattern | Sort-Object Name | ForEach-Object { $_.FullName })
    if (!$paths.Count) { throw "No tests match $Directory/$Pattern" }
    Step '.' 'node' (@('--test') + $paths)
}
try {
    if (!$Plan) {
        Assert-AoiTalkCheckDirectory
        if (Test-Path -LiteralPath $TaskRoot) { throw 'Check directory already exists.' }
        New-Item -ItemType Directory -Path $Scratch -Force | Out-Null
        $scratchCreated=$true
        $env:TEMP=$Scratch; $env:TMP=$Scratch; $env:TMPDIR=$Scratch
        $env:PYTEST_DEBUG_TEMPROOT=$Scratch
        # initdb creates additional levels. Keep its owned cluster above
        # pytest's long per-test directory names on Windows.
        $env:AOITALK_TEST_TMP=$Scratch
        if ($Scope -in @('Rust','ManagedBrowser')) {
            $env:PYO3_PYTHON=$Python
            $env:AOITALK_NATIVE_PROFILE='debug'
        }
        $env:PYTHONDONTWRITEBYTECODE='1'
        $env:COVERAGE_FILE=Join-Path $Scratch '.coverage'
        if ([IO.Path]::IsPathRooted($Python)) {
            if (!(Test-Path -LiteralPath $Python -PathType Leaf)) { throw "Validation Python missing: $Python" }
            $env:PATH="$(Split-Path -Parent $Python);$env:PATH"
        }
    }
if ($Full -or $Scope -in @('All','Contracts','Backend','FormalSpecs')) {
    Step '.' 'pwsh' @('-NoProfile','-File','scripts/check-lean.ps1')
}
if ($Full) {
    Step '.' 'pwsh' @('-NoProfile','-File','scripts/run_canonical_verification.ps1')
} else {
    if ($Scope -eq 'All') {
        if (!$Plan) { throw 'Select -Scope Contracts, Backend, Frontend, Mobile, FormalSpecs, Rust, Solid, Android, ManagedBrowser or Enterprise; -Full is the existing manual canonical verification.' }
        Write-Host 'Choose -Scope Contracts / Backend / Frontend / Mobile / FormalSpecs / Rust / Solid / Android / ManagedBrowser / Enterprise; -Full invokes the existing manual canonical verification.'
    }
    if ($Scope -in @('All','Contracts')) {
        Step '.' $Python @('-B','scripts/validate_mobile_product_contract.py')
    }
    if ($Scope -in @('All','Rust')) {
        Step '.' $Python @('-B','scripts/check_migration_contract.py')
        foreach ($test in @('test_migration_contract.py','test_verify_workspace_data.py','test_rehearse_workspace_restore.py','test_restore_legacy_attachments.py','test_verify_workspace_attachments.py','test_build_native_runtime.py')) {
            Step '.' $Python @('-B','-m','unittest','discover','-s','tests','-p',$test)
        }
        Step '.' 'cargo' @('fmt','--all','--check')
        Step '.' 'cargo' @('clippy','--workspace','--all-targets','--locked','--','-D','warnings')
        Step '.' 'cargo' @('test','--workspace','--locked')
        Step '.' 'cargo' @('build','--workspace','--locked')
        Step '.' $Python @('-B','python/tests/test_native.py')
        Step '.' $Python @('-B','scripts/pytest_owned_basetemp.py','--basetemp',(Join-Path $Scratch 'pytest'),'--','-o','pythonpath=.','python/tests/test_workspace_http.py','-q','-p','no:cacheprovider')
    }
    if ($Scope -in @('All','Solid')) {
        foreach ($stepName in @('lint','typecheck','test','build')) {
            Step 'apps/web' 'pnpm' @('run',$stepName)
        }
    }
    if ($Scope -in @('All','Android')) {
        $wrapper = $IsWindows ? '.\gradlew.bat' : './gradlew'
        Step 'apps/mobile' $wrapper @('--no-daemon','--max-workers=3','-Pkotlin.compiler.execution.strategy=in-process',"-Djava.io.tmpdir=$Scratch",':app:lintDebug',':app:testDebugUnitTest',':app:assembleDebug')
    }
    if ($Scope -in @('All','ManagedBrowser')) {
        $env:AOITALK_BROWSER_QA_ROOT=$Scratch
        $browserCache=Join-Path $root 'cache/managed-browser'
        if (!$env:PLAYWRIGHT_BROWSERS_PATH -and (Test-Path -LiteralPath $browserCache -PathType Container)) {
            if ((Get-Item -LiteralPath $browserCache).Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw 'Managed browser cache must be a physical directory.'
            }
            $env:PLAYWRIGHT_BROWSERS_PATH=$browserCache
        }
        Step '.' 'node' @('--test','apps/browser/test/worker.test.mjs')
        Step '.' 'cargo' @('test','--locked','-p','aoitalk-server','--lib','browser::tests','--','--include-ignored')
        Step '.' 'cargo' @('build','--locked','-p','aoitalk-py')
        Step '.' $Python @('-B','scripts/pytest_owned_basetemp.py','--basetemp',(Join-Path $Scratch 'pytest'),'--','-o','pythonpath=.','tests/managed_browser','-q','-p','no:cacheprovider')
    }
    if ($Scope -in @('All','Backend')) {
        $target=if($TestPath){$TestPath}else{'tests'}
        Step '.' $Python @('-B','scripts/pytest_owned_basetemp.py','--basetemp',(Join-Path $Scratch 'pytest'),'--',$target,'-q','-p','no:cacheprovider')
    }
    if ($Scope -in @('All','Frontend')) {
        Npm 'frontend' @('run','lint')
        Npm 'frontend' @('exec','--','tsc','--noEmit')
        $args2=@('test'); if($TestPath){$args2+=@('--',$TestPath)}
        Npm 'frontend' $args2
        Npm 'frontend' @('run','build')
    }
    if ($Scope -in @('All','Mobile')) {
        Npm 'mobile' @('run','lint')
        Npm 'mobile' @('run','typecheck')
        $args2=@('test'); if($TestPath){$args2+=@('--',$TestPath)}
        Npm 'mobile' $args2
    }
}
# 会社版に入れてよいファイル・公開面の照合。未分類のファイルと禁止語で落ちる。
# ほかの検査を先に済ませてから実行する。
if ($Full -or $Scope -in @('All','Contracts','Backend','Enterprise')) {
    $consoleEncoding=[Console]::OutputEncoding
    try {
        # edition.py は UTF-8 で出力する。
        [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
        Step '.' $Python @('-B','scripts/edition.py','audit')
    } finally { [Console]::OutputEncoding=$consoleEncoding }
}
    if ($Plan) { Write-Host 'PLAN ONLY (no verification performed).' }
    else { Write-Host 'Local verification commands completed for selected scope. Inspect test skip counts; unexecuted platform/device checks are not certified.' }
} finally {
    foreach ($key in $oldEnv.Keys) { [Environment]::SetEnvironmentVariable($key,$oldEnv[$key],'Process') }
    if ($scratchCreated) {
        # JNA can be mapped by a terminating Gradle worker for a short time
        # after the wrapper exits. Let it release the file without killing JVMs.
        $deadline=[DateTime]::UtcNow.AddSeconds(20)
        do {
            Assert-AoiTalkCheckDirectory
            try {
                if (Test-Path -LiteralPath $Scratch) {
                    Remove-Item -LiteralPath $Scratch -Recurse -Force -ErrorAction Stop
                }
                if (Test-Path -LiteralPath $TaskRoot) {
                    [IO.Directory]::Delete($TaskRoot, $false)
                }
                break
            } catch {
                if (!$IsWindows -or [DateTime]::UtcNow -ge $deadline -or
                    ($_.Exception -isnot [IO.IOException] -and
                     $_.Exception -isnot [UnauthorizedAccessException])) { throw }
                Start-Sleep -Milliseconds 300
            }
        } while ($true)
    }
}
