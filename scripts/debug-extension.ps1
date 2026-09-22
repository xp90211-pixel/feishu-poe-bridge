# Local regression and the project's existing Native debug commands.
[CmdletBinding()]
param(
    [ValidateSet('check', 'preflight', 'probe', 'reload', 'connect-text', 'connect-png', 'connect-txt', 'connect-pdf')][string]$Mode = 'check',
    [ValidateSet('text', 'txt', 'pdf', 'png', 'txt-refresh', 'pdf-refresh', 'png-refresh', 'video')][string]$Workload,
    [string]$InstanceId,
    [int]$TabId,
    [string]$Url,
    [string]$BotId,
    [string]$TaskId,
    [string]$CaseId,
    [string]$CaseSha256,
    [switch]$Full,
    [ValidateRange(1, 120)][int]$WaitSeconds = 90
)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$pythonPath = Join-Path $projectRoot '.venv/Scripts/python.exe'
$debugArgs = @('--mode', $Mode, '--wait', [string]$WaitSeconds)
if ($PSBoundParameters.ContainsKey('Workload')) { $debugArgs += @('--workload', $Workload) }
if ($InstanceId) { $debugArgs += @('--instance', $InstanceId) }
if ($PSBoundParameters.ContainsKey('TabId')) { $debugArgs += @('--tab-id', [string]$TabId) }
if ($PSBoundParameters.ContainsKey('Url')) { $debugArgs += @('--url', $Url) }
if ($PSBoundParameters.ContainsKey('BotId')) { $debugArgs += @('--bot-id', $BotId) }
if ($PSBoundParameters.ContainsKey('TaskId')) { $debugArgs += @('--task-id', $TaskId) }
if ($PSBoundParameters.ContainsKey('CaseId')) { $debugArgs += @('--case-id', $CaseId) }
if ($PSBoundParameters.ContainsKey('CaseSha256')) { $debugArgs += @('--case-sha256', $CaseSha256) }
if ($Full) { $debugArgs += '--full' }
Push-Location -LiteralPath $projectRoot
try {
    & $pythonPath -X utf8 -m bridge.extension_debug @debugArgs
    if ($LASTEXITCODE -ne 0) {
        if ($Mode -eq 'preflight') { throw "Automatic workflow preflight did not pass ($LASTEXITCODE). Read the JSON result above; no runtime state was changed. Do not fall back to a popup click." }
        throw "Extension debug cycle failed ($LASTEXITCODE). Read the result above and any existing command receipts before another live operation."
    }
} finally {
    Pop-Location
}
