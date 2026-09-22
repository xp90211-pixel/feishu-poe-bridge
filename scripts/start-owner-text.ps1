[CmdletBinding()]
param([switch]$Check)

$ErrorActionPreference = 'Stop'
$OwnerTextProjectRoot = Split-Path -Parent $PSScriptRoot

if ($Check) {
    $OwnerTextPython = Join-Path $OwnerTextProjectRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $OwnerTextPython -PathType Leaf)) {
        throw 'PROJECT_PYTHON_NOT_FOUND: Run the documented local setup first.'
    }
    Push-Location -LiteralPath $OwnerTextProjectRoot
    try {
        & $OwnerTextPython -X utf8 -m bridge schema7-text-status
        if ($LASTEXITCODE -ne 0) {
            throw 'SCHEMA7_TEXT_STARTUP_NOT_READY: See the fixed diagnostic code. No secret was requested.'
        }
    }
    finally { Pop-Location }
    return
}

# Named mode is explicit; preserve the original startup and hidden-input flow.
& (Join-Path $PSScriptRoot 'start-feishu.ps1') -Executor browser_text -Schema7
