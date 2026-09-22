# Read one original local video record. No browser, SDK or business execution.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-f]{32}$')][string]$IntakeId,
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-f]{64}$')][string]$PlanSha256,
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-f]{32}$')][string]$TaskId,
    [ValidateSet('completion', 'delivery')][string]$Mode = 'completion',
    [switch]$IncludeSnapshot
)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$pythonPath = Join-Path $projectRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) { throw 'PROJECT_PYTHON_REQUIRED' }
$bridgeArguments = @('-X', 'utf8', '-m', 'bridge.poe_video_review_command', '--root', $projectRoot,
    '--intake-id', $IntakeId, '--plan-sha256', $PlanSha256, '--task-id', $TaskId, '--mode', $Mode)
if ($IncludeSnapshot) { $bridgeArguments += '--include-snapshot' }
Push-Location -LiteralPath $projectRoot
try {
    & $pythonPath @bridgeArguments
    if ($LASTEXITCODE -ne 0) { throw 'POE_VIDEO_ORIGINAL_REVIEW_STOPPED' }
} finally { Pop-Location }
