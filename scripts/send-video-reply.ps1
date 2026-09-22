# Deliver one reviewed original completion reply; never start the video gateway.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-f]{32}$')][string]$IntakeId,
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-f]{64}$')][string]$PlanSha256,
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-f]{32}$')][string]$TaskId,
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-f]{64}$')][string]$ExpectedSnapshotSha256,
    [switch]$PromptSecret
)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$pythonPath = Join-Path $projectRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) { throw 'PROJECT_PYTHON_REQUIRED' }
$bridgeArguments = @('-X', 'utf8', '-m', 'bridge.poe_video_reply_command', '--root', $projectRoot,
    '--intake-id', $IntakeId, '--plan-sha256', $PlanSha256, '--task-id', $TaskId,
    '--expected-snapshot-sha256', $ExpectedSnapshotSha256)
if ($PromptSecret) { $bridgeArguments += '--prompt-secret' }
Push-Location -LiteralPath $projectRoot
try {
    & $pythonPath @bridgeArguments
    if ($LASTEXITCODE -ne 0) { throw 'POE_VIDEO_ORIGINAL_REPLY_STOPPED: Inspect the same task; do not resend.' }
} finally { Pop-Location }
