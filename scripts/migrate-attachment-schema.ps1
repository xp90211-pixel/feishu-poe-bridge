param(
    [ValidateSet('plan', 'apply')][string]$Action = 'plan',
    [string]$PlanId = '',
    [switch]$ConfirmSchema7Migration
)
$ErrorActionPreference = 'Stop'
$TaskRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$BridgePython = Join-Path $TaskRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $BridgePython -PathType Leaf)) { throw 'PROJECT_PYTHON_REQUIRED' }
if ($Action -eq 'apply' -and (-not $ConfirmSchema7Migration -or $PlanId -cnotmatch '^[0-9a-f]{64}$')) {
    throw 'ATTACHMENT_MIGRATION_PLAN_AND_EXPLICIT_CONFIRMATION_REQUIRED'
}
Push-Location -LiteralPath $TaskRoot
try {
    if ($Action -eq 'plan') {
        & $BridgePython -X utf8 -m bridge attachment-migration plan
    } else {
        & $BridgePython -X utf8 -m bridge attachment-migration apply --plan-id $PlanId --confirm-schema7-migration
    }
    $CommandExit = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $CommandExit
