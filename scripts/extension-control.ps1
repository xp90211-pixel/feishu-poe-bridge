# Project Native Messaging commands. Does not launch or attach to Chrome.
[CmdletBinding()]
param([Parameter(ValueFromRemainingArguments = $true)][string[]]$ControlArgs)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$pythonPath = Join-Path $projectRoot '.venv/Scripts/python.exe'
Push-Location -LiteralPath $projectRoot
try {
    & $pythonPath -X utf8 -m bridge.extension_dev @ControlArgs
    if ($LASTEXITCODE -ne 0) { throw "Extension control exited with code $LASTEXITCODE; inspect the returned command_id before any further command." }
} finally {
    Pop-Location
}
