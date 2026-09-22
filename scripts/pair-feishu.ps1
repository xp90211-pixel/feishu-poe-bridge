[CmdletBinding()]
param([string]$AppId)
$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$ProjectPython = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
if (Test-Path -LiteralPath (Join-Path $ProjectRoot '.local\access.json')) {
    Write-Host 'Already paired. Start the gateway with: .\scripts\start-feishu.ps1'
    Write-Host 'Do not pair again or delete the existing access file.'
    return
}
if (-not (Test-Path -LiteralPath $ProjectPython)) { throw 'Run scripts/bootstrap.ps1 first.' }
$PairingArguments = @('-X', 'utf8', '-m', 'bridge.pairing')
if ($AppId) { $PairingArguments += @('--app-id', $AppId) }
Push-Location $ProjectRoot
try {
    & $ProjectPython @PairingArguments
    if ($LASTEXITCODE -ne 0) { throw 'Pairing stopped. Check the fixed diagnostic code above; no secret is required in chat.' }
} finally { Pop-Location }
