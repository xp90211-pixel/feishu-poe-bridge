# Read one frozen local video case. Never initialize, register, connect or send.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$SpecPath
)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$pythonPath = Join-Path $projectRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) { throw 'PROJECT_PYTHON_REQUIRED' }
$bridgeArguments = @('-X', 'utf8', '-m', 'bridge.poe_video_sample_preflight',
    '--root', $projectRoot, '--spec', $SpecPath)
Push-Location -LiteralPath $projectRoot
try {
    & $pythonPath @bridgeArguments
    if ($LASTEXITCODE -ne 0) { throw 'POE_VIDEO_FIRST_SAMPLE_PREFLIGHT_STOPPED' }
} finally { Pop-Location }
