param(
    [string]$Base = "main",
    [int[]]$Pr = @(),
    [ValidateSet("merge", "squash", "rebase")]
    [string]$Method = "merge",
    [switch]$Execute,
    [switch]$SkipChecks,
    [string[]]$VerifiedHead = @()
)

$ErrorActionPreference = "Stop"

function Invoke-Checked {
    param(
        [string]$Command,
        [string[]]$Arguments
    )

    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed: $Command $($Arguments -join ' ')"
    }
}

function Read-GhJson {
    param([string[]]$Arguments)

    $text = & gh @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed: gh $($Arguments -join ' ')"
    }
    if (-not $text) {
        return @()
    }
    return $text | ConvertFrom-Json
}

function Test-ReleaseRequired {
    param(
        [int]$PrNumber,
        [string]$BaseBranch
    )

    $gate = Join-Path (Get-Location) "scripts/check_mobile_release_gate.ps1"
    if (-not (Test-Path -LiteralPath $gate)) {
        "RELEASE_GATE=missing"
        return $false
    }

    $tmpRef = "refs/codex/pr-$PrNumber"
    try {
        Invoke-Checked git @("fetch", "--quiet", "origin", "pull/$PrNumber/head:$tmpRef", "--force")
        $gateOutput = & powershell -NoProfile -ExecutionPolicy Bypass -File $gate -Base "origin/$BaseBranch" -Target $tmpRef
        if ($LASTEXITCODE -ne 0) {
            throw "Release gate failed for PR #$PrNumber"
        }
        $gateOutput | ForEach-Object { $_ }
        return [bool]($gateOutput | Select-String -SimpleMatch "RELEASE_REQUIRED=True")
    }
    finally {
        & git update-ref -d $tmpRef 2>$null
    }
}

$null = Get-Command gh -ErrorAction Stop
$null = Get-Command git -ErrorAction Stop
Invoke-Checked git @("fetch", "--quiet", "origin", $Base)

if ($Pr.Count -gt 0) {
    $prs = foreach ($number in $Pr) {
        Read-GhJson @(
            "pr", "view", "$number",
            "--json", "number,title,isDraft,headRefName,baseRefName,headRefOid"
        )
    }
} else {
    $prs = Read-GhJson @(
        "pr", "list",
        "--state", "open",
        "--base", $Base,
        "--json", "number,title,isDraft,headRefName,baseRefName,headRefOid"
    )
}

if (-not $prs -or $prs.Count -eq 0) {
    "OPEN_PR_COUNT=0"
    exit 0
}

"OPEN_PR_COUNT=$($prs.Count)"

foreach ($prInfo in $prs) {
    $number = [int]$prInfo.number
    "PR=#$number"
    "TITLE=$($prInfo.title)"
    "HEAD=$($prInfo.headRefName)"
    "BASE=$($prInfo.baseRefName)"
    $headSha = [string]$prInfo.headRefOid
    if ($headSha -notmatch '^[0-9a-f]{40}$') { throw "PR #$number head SHA unavailable" }
    "HEAD_SHA=$headSha"

    if ($prInfo.isDraft) {
        throw "PR #$number is draft"
    }

    $releaseRequired = Test-ReleaseRequired -PrNumber $number -BaseBranch $Base
    if ($releaseRequired) {
        throw "PR #$number requires release handling; do not use fast-path gh merge"
    }

    # Hosted Actions are intentionally disabled. Verify the exact PR head locally.
    # -SkipChecks is retained for CLI compatibility, not to bypass local verification.
    if ($Execute -and $VerifiedHead -notcontains $headSha) {
        throw "PR #$($number): run local verification on head $headSha, then pass -VerifiedHead $headSha."
    }
    if (!$Execute) { "LOCAL_VERIFICATION_HEAD=$headSha" }

    if ($Execute) {
        Invoke-Checked gh @("pr", "merge", "$number", "--$Method", "--delete-branch", "--match-head-commit", $headSha)
        "MERGED=#$number"
    } else {
        "DRY_RUN=gh pr merge $number --$Method --delete-branch --match-head-commit $headSha"
    }
}

if ($Execute) {
    Invoke-Checked git @("fetch", "--quiet", "origin", $Base)
}
