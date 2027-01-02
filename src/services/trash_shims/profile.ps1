# Put before a worker's PowerShell command. rm, del, rd, ri, erase and rmdir are names of Remove-Item.
function Remove-Item {
    [CmdletBinding(DefaultParameterSetName = 'Path', SupportsShouldProcess = $true)]
    param(
        [Parameter(ParameterSetName = 'Path', Mandatory = $true, Position = 0, ValueFromPipeline = $true, ValueFromPipelineByPropertyName = $true)]
        [string[]]$Path,
        [Parameter(ParameterSetName = 'LiteralPath', Mandatory = $true, ValueFromPipelineByPropertyName = $true)]
        [Alias('PSPath', 'LP')]
        [string[]]$LiteralPath,
        [string]$Filter, [string[]]$Include, [string[]]$Exclude, [switch]$Recurse, [switch]$Force, $Credential, [string[]]$Stream
    )
    begin { $aoiTrash = [System.Collections.Generic.List[string]]::new() }
    process {
        $kind = $PSCmdlet.ParameterSetName
        $given = @{}
        foreach ($name in 'Filter', 'Include', 'Exclude') {
            if ($PSBoundParameters.ContainsKey($name)) { $given[$name] = $PSBoundParameters[$name] }
        }
        $files = [System.Collections.Generic.List[string]]::new()
        foreach ($one in $(if ($kind -eq 'Path') { $Path } else { $LiteralPath })) {
            $drive = $null; $provider = $null
            try { [void]$ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($one, [ref]$provider, [ref]$drive) } catch { }
            if ($Stream -or ($provider -and $provider.Name -ne 'FileSystem')) {
                $other = @{} + $PSBoundParameters
                $other[$kind] = $one
                Microsoft.PowerShell.Management\Remove-Item @other
            }
            else { $files.Add($one) }
        }
        if (-not $files.Count) { return }
        $given[$kind] = $files.ToArray()
        if ($Force) { $given['Force'] = $true }
        if ($Include -and $Recurse) { $given['Recurse'] = $true; $found = @(Get-ChildItem @given -ErrorAction SilentlyContinue -ErrorVariable missing) }
        else { $found = @(Get-Item @given -ErrorAction SilentlyContinue -ErrorVariable missing) }
        foreach ($problem in $missing) { $PSCmdlet.WriteError($problem) }
        foreach ($item in $found) {
            if ($item -and $PSCmdlet.ShouldProcess($item.FullName, 'ゴミ箱へ移す')) { $aoiTrash.Add($item.FullName) }
        }
    }
    end {
        if (-not $aoiTrash.Count) { return }
        $code = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($aoiTrash -join "`0")))
        $kept = $global:LASTEXITCODE
        $said = @($code | & $env:AOITALK_PYTHON -I -S $env:AOITALK_TRASH put64 2>&1)
        $failed = $global:LASTEXITCODE
        $global:LASTEXITCODE = $kept
        if ($failed) { $PSCmdlet.WriteError([System.Management.Automation.ErrorRecord]::new(
            [IO.IOException]::new(($said | ForEach-Object { "$_" }) -join "`n"), 'NotMoved', 'WriteError', $null)) }
    }
}
function cmd {
    $at = -1
    for ($i = 0; $i -lt $args.Count; $i++) { if ("$($args[$i])" -match '^/[ck]$') { $at = $i; break } }
    if ($at -lt 0 -or $at -eq $args.Count - 1) { $all = $args }
    else {
        $rest = @($args[($at + 1)..($args.Count - 1)] | ForEach-Object { "$_" })
        $text = if ($rest.Count -eq 1) { $rest[0] } else { ($rest | ForEach-Object { if ($_ -match '\s') { "`"$_`"" } else { $_ } }) -join ' ' }
        # The same as cmd_line in trash.py.
        $text = [regex]::Replace($text, '(?i)(\bif\s+(?:/i\s+)?(?:not\s+)?(?:exist\s+(?:"[^"]*"|\S+)|(?:defined|errorlevel)\s+\S+|(?:"[^"]*"|[^\s="]+)\s*==\s*(?:"[^"]*"|\S+))\s+\(?\s*@?|^\s*@?|[&|(]\s*@?|\b(?:do|else)\s+\(?\s*@?)(?:(del|erase)|(rd|rmdir)(?=[^&|)\r\n]*/s\b))(?=[\s/"])|\^.|"[^"]*\"', {
            param($m) if (-not $m.Groups[1].Success) { $m.Value } else { $m.Groups[1].Value + 'call %AOITALK_DEL% ' + $(if ($m.Groups[2].Success) { 'del' } else { 'rd' }) } })
        $all = @($args[0..$at]) + $text
    }
    if ($MyInvocation.ExpectingInput) { $input | & $env:ComSpec @all } else { & $env:ComSpec @all }
}
Set-Alias cmd.exe cmd
