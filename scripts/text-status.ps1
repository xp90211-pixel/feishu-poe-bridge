[CmdletBinding()]
param()
$ErrorActionPreference='Stop'
$BridgeTextRoot=Split-Path -Parent $PSScriptRoot
Push-Location $BridgeTextRoot
try {
    & (Join-Path $BridgeTextRoot '.venv\Scripts\python.exe') -m bridge text-status
    if ($LASTEXITCODE -ne 0) { throw 'Text status failed. Check the fixed diagnostic code.' }
} finally { Pop-Location }
