# Start only one frozen first-sample case after all original prerequisites.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$SpecPath,
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-f-]{36}$')][string]$RegressionRun,
    [switch]$PromptSecret
)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$pythonPath = Join-Path $projectRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) { throw 'PROJECT_PYTHON_REQUIRED' }
$bridgeArguments = @('-X', 'utf8', '-m', 'bridge.poe_video_sample_command', '--root', $projectRoot,
    '--spec', $SpecPath, '--regression-run', $RegressionRun)
if ($PromptSecret) { $bridgeArguments += '--prompt-secret' }
Push-Location -LiteralPath $projectRoot
try {
    & $pythonPath @bridgeArguments
    if ($LASTEXITCODE -ne 0) { throw 'POE_VIDEO_SAMPLE_STOPPED: Inspect the original case; do not run it again.' }
} finally { Pop-Location }
