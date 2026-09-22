# Validate a frozen synthetic spec before creating a grant or gateway.
[CmdletBinding()]
param([Parameter(Mandatory = $true)][string]$SpecPath)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$pythonPath = Join-Path $projectRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) { throw 'PROJECT_PYTHON_REQUIRED' }
Push-Location -LiteralPath $projectRoot
try {
    & $pythonPath -X utf8 -m bridge.case_preflight --spec $SpecPath
    if ($LASTEXITCODE -ne 0) { throw 'CASE_SPEC_CHECK_FAILED_NO_AUTHORIZATION_CREATED' }
} finally { Pop-Location }
