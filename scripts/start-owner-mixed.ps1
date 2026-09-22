param([switch]$EnableCards)

$ErrorActionPreference = 'Stop'
$TaskRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$BridgePython = Join-Path $TaskRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $BridgePython -PathType Leaf)) { throw 'PROJECT_PYTHON_REQUIRED' }
Push-Location -LiteralPath $TaskRoot
try {
    $CardArguments = @()
    if ($EnableCards) { $CardArguments += '--enable-cards' }
    & $BridgePython -X utf8 -m bridge mixed-owner-status @CardArguments
    if ($LASTEXITCODE -ne 0) { throw 'MIXED_OWNER_NOT_PREPARED_NO_SECRET_NEEDED' }
} finally { Pop-Location }
$Access = Get-Content -LiteralPath (Join-Path $TaskRoot '.local/access.json') -Raw | ConvertFrom-Json
if (@($Access).Count -ne 1) { throw 'ONE_PAIRED_OWNER_REQUIRED' }
Write-Host 'Starting sequential owner text and one registered synthetic attachment case. The validated attachment_file_profile is shown above. Existing shared Poe quota applies. Stop the other extension executor before switching channels.'
if ($EnableCards) { Write-Host 'Settings cards enabled on this same gateway. Attachment drafts, active attachment tasks and the current attachment topic block card settings; use /new after resolving attachments.' }
Write-Host 'Press Ctrl+C to stop. Secret input stays in this local process.'
$PriorAppId = [Environment]::GetEnvironmentVariable('FEISHU_APP_ID', 'Process')
$PriorSecret = [Environment]::GetEnvironmentVariable('FEISHU_APP_SECRET', 'Process')
$SecretInput = Read-Host 'Feishu App Secret (hidden; never saved)' -AsSecureString
$SecretPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($SecretInput)
try {
    $env:FEISHU_APP_ID = $Access[0].app_id
    $env:FEISHU_APP_SECRET = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($SecretPointer)
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($SecretPointer)
    $SecretInput.Dispose()
}
Push-Location -LiteralPath $TaskRoot
try {
    & $BridgePython -X utf8 -m bridge feishu-owner-mixed @CardArguments
    if ($LASTEXITCODE -ne 0) { throw 'MIXED_OWNER_STOPPED_CHECK_FIXED_CODE' }
} finally {
    [Environment]::SetEnvironmentVariable('FEISHU_APP_ID', $PriorAppId, 'Process')
    [Environment]::SetEnvironmentVariable('FEISHU_APP_SECRET', $PriorSecret, 'Process')
    $PriorSecret = $null
    Pop-Location
}
