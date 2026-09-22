[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$DiagnosticProjectRoot = Split-Path -Parent $PSScriptRoot
$DiagnosticPython = Join-Path $DiagnosticProjectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $DiagnosticPython -PathType Leaf)) {
    throw 'PROJECT_PYTHON_NOT_FOUND: Run the documented local setup first.'
}

Push-Location -LiteralPath $DiagnosticProjectRoot
try {
    & $DiagnosticPython -X utf8 -m bridge doctor
    if ($LASTEXITCODE -ne 0) { throw 'LOCAL_DIAGNOSTIC_FAILED' }
}
finally {
    Pop-Location
}
