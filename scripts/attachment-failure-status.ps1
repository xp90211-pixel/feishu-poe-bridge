param(
    [Parameter(Mandatory=$true)]
    [ValidatePattern('^[0-9a-f]{32}$')]
    [string]$TaskId
)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
$Python = if (Test-Path '.venv\Scripts\python.exe') { '.\.venv\Scripts\python.exe' } else { 'python' }
& $Python -X utf8 -m bridge.attachment_failure_diagnostics --task-id $TaskId
if ($LASTEXITCODE -ne 0) { throw 'Attachment diagnostic read failed. See the fixed diagnostic code above.' }
