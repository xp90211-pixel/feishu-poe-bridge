# Reconcile one original submitted video. Never restart or send a receipt.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-f]{32}$')][string]$IntakeId,
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-f]{64}$')][string]$PlanSha256,
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-f]{32}$')][string]$TaskId,
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-f]{64}$')][string]$ExpectedSnapshotSha256,
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-f-]{36}$')][string]$RegressionRun,
    [Parameter(Mandatory = $true)][ValidateLength(1,1000)][string]$Reason
)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$pythonPath = Join-Path $projectRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) { throw 'PROJECT_PYTHON_REQUIRED' }
$bridgeArguments = @('-X', 'utf8', '-m', 'bridge.poe_video_review_operation', '--root', $projectRoot,
    '--intake-id', $IntakeId, '--plan-sha256', $PlanSha256, '--task-id', $TaskId,
    '--expected-snapshot-sha256', $ExpectedSnapshotSha256, '--regression-run', $RegressionRun, '--reason', $Reason)
Push-Location -LiteralPath $projectRoot
try {
    & $pythonPath @bridgeArguments
    if ($LASTEXITCODE -ne 0) { throw 'POE_VIDEO_ORIGINAL_REVIEW_STOPPED: Inspect the same task; do not regenerate.' }
} finally { Pop-Location }
