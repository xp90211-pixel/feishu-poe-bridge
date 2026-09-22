[CmdletBinding()]
param(
    [ValidateSet('daily', 'local_mock', 'browser_mock', 'browser_poe', 'browser_text')][string]$Executor = 'daily',
    [switch]$AttachmentDrafts,
    [switch]$Schema7
)
$ErrorActionPreference = 'Stop'
if ($Executor -eq 'daily') {
    if ($AttachmentDrafts -or $Schema7) { throw 'Daily mode uses its own migration and generic attachment batches.' }
    & (Join-Path $PSScriptRoot 'start-daily.ps1')
    return
}
if ($AttachmentDrafts -and $Executor -ne 'browser_text') { throw 'Attachment drafts require browser_text.' }
if ($Schema7 -and ($Executor -ne 'browser_text' -or $AttachmentDrafts)) { throw 'Schema7 requires browser_text without local attachment drafts.' }
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$ProjectPython = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$AccessPath = Join-Path $ProjectRoot '.local\access.json'
if (-not (Test-Path -LiteralPath $ProjectPython)) { throw 'Run scripts/bootstrap.ps1 first.' }
if (-not (Test-Path -LiteralPath $AccessPath)) { throw 'Run .\scripts\pair-feishu.ps1 locally first.' }
$Access = Get-Content -LiteralPath $AccessPath -Raw | ConvertFrom-Json
$AppIds = @($Access | ForEach-Object { $_.app_id } | Select-Object -Unique)
if ($AppIds.Count -ne 1) { throw 'Expected exactly one Feishu app in local access configuration.' }
if ($Executor -eq 'browser_poe') {
    if (-not (Test-Path -LiteralPath (Join-Path $ProjectRoot '.local\poe-test-policy.json'))) { throw 'Approved local Poe test policy is missing.' }
    Write-Host 'Starting the approved owner-only REAL Poe test. Exactly one permitted question; Poe points may be used.'
    Write-Host 'After startup, open a blank GPT-5.4-Nano page and connect the Poe test in the extension popup.'
} elseif ($Executor -eq 'browser_text') {
    if (-not (Test-Path -LiteralPath (Join-Path $ProjectRoot '.local\poe-text-policy.json'))) { throw 'Run scripts/authorize-text.ps1 after reviewing the owner-only text budget.' }
    Push-Location $ProjectRoot
    try {
        if ($Schema7) { & $ProjectPython -m bridge schema7-text-status }
        else { & $ProjectPython -m bridge text-status --require-ready }
        if ($LASTEXITCODE -ne 0) { throw 'Text authorization is invalid or expired. No secret input is required yet.' }
    } finally { Pop-Location }
    Write-Host 'Starting owner-only REAL Poe text conversations. Each accepted message consumes one authorized message; Poe points may be used.'
    Write-Host 'Use a dedicated GPT-5.4-Nano tab and connect Owner text in the extension. /new starts a new topic.'
    if ($AttachmentDrafts) {
        Write-Host 'TXT drafts: downloads only explicitly replied owner files to the local cache. 64 KiB/file, 3 files, 128 KiB/batch, 30 minutes.'
        Write-Host 'No Poe file upload or question spending. /files help explains the draft commands. Feishu resource-read permission is required.'
    }
} else {
    Write-Host 'Starting the Feishu MOCK gateway. It sends replies to the allowlisted Feishu chats. It never sends to Poe.'
}
Write-Host 'Local development mode. Press Ctrl+C to stop. Secret input stays in this local process.'
if ($Executor -eq 'browser_mock') { Write-Host 'Browser MOCK: open the extension popup and click Connect browser MOCK after startup.' }
$PriorAppId = [Environment]::GetEnvironmentVariable('FEISHU_APP_ID', 'Process')
$PriorSecret = [Environment]::GetEnvironmentVariable('FEISHU_APP_SECRET', 'Process')
$SecretInput = Read-Host 'Feishu App Secret (hidden; never saved)' -AsSecureString
$SecretPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($SecretInput)
try {
    $env:FEISHU_APP_ID = $AppIds[0]
    $env:FEISHU_APP_SECRET = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($SecretPointer)
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($SecretPointer)
    $SecretInput.Dispose()
}
Push-Location $ProjectRoot
try {
    $GatewayArguments = @('-m', 'bridge', 'feishu', '--executor', $Executor)
    if ($Schema7) { $GatewayArguments = @('-m', 'bridge', 'feishu-schema7-text') }
    if ($AttachmentDrafts) { $GatewayArguments += '--attachment-drafts' }
    & $ProjectPython @GatewayArguments
    if ($LASTEXITCODE -ne 0) { throw 'Gateway stopped with an error. Use python -m bridge doctor / review list for redacted diagnostics.' }
} finally {
    [Environment]::SetEnvironmentVariable('FEISHU_APP_ID', $PriorAppId, 'Process')
    [Environment]::SetEnvironmentVariable('FEISHU_APP_SECRET', $PriorSecret, 'Process')
    $PriorSecret = $null
    Pop-Location
}
