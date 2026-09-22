$ErrorActionPreference = 'Stop'
$TaskRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$BridgePython = Join-Path $TaskRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $BridgePython -PathType Leaf)) { throw 'PROJECT_PYTHON_REQUIRED' }
Push-Location -LiteralPath $TaskRoot
try {
    & $BridgePython -X utf8 -m bridge attachment-acceptance-status
    if ($LASTEXITCODE -ne 0) { throw 'ATTACHMENT_ACCEPTANCE_NOT_PREPARED_NO_SECRET_NEEDED' }
} finally { Pop-Location }
$Access = Get-Content -LiteralPath (Join-Path $TaskRoot '.local/access.json') -Raw | ConvertFrom-Json
if (@($Access).Count -ne 1) { throw 'ONE_PAIRED_OWNER_REQUIRED' }
Write-Host 'Starting one registered synthetic attachment question. Existing Poe points may be used. Ordinary text is paused in this mode.'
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
    & $BridgePython -X utf8 -m bridge feishu-attachment-acceptance
    if ($LASTEXITCODE -ne 0) { throw 'ATTACHMENT_ACCEPTANCE_STOPPED_CHECK_FIXED_CODE' }
} finally {
    [Environment]::SetEnvironmentVariable('FEISHU_APP_ID', $PriorAppId, 'Process')
    [Environment]::SetEnvironmentVariable('FEISHU_APP_SECRET', $PriorSecret, 'Process')
    $PriorSecret = $null
    Pop-Location
}
