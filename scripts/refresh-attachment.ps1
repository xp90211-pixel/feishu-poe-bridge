# An already refreshed, idle, completed single TXT/PDF only. No browser navigation or sending.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$TaskId,
    [Parameter(Mandatory=$true)][string]$InstanceId,
    [Parameter(Mandatory=$true)][string]$ReviewSha256,
    [Parameter(Mandatory=$true)][string]$CheckReport,
    [ValidateRange(1,80)][int]$Wait = 80
)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$pythonPath = Join-Path $projectRoot '.venv/Scripts/python.exe'
Push-Location -LiteralPath $projectRoot
try {
    & $pythonPath -X utf8 -m bridge.attachment_refresh_cycle --task-id $TaskId --instance-id $InstanceId --review-sha256 $ReviewSha256 --check-report $CheckReport --wait $Wait
    if ($LASTEXITCODE -ne 0) { throw 'Refresh binding was not confirmed. Inspect the recorded intent and command; do not repeat or reset it.' }
} finally {
    Pop-Location
}
