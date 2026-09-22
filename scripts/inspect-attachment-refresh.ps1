# Local history review only. This command never starts Chrome or rebinds a document.
[CmdletBinding()]
param([Parameter(Mandatory = $true)][string]$TaskId)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$pythonPath = Join-Path $projectRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) { throw 'PROJECT_PYTHON_REQUIRED' }
Push-Location -LiteralPath $projectRoot
try {
    & $pythonPath -X utf8 -m bridge.attachment_refresh_review --root $projectRoot --task-id $TaskId
    if ($LASTEXITCODE -ne 0) { throw 'ATTACHMENT_REFRESH_LOCAL_REVIEW_STOPPED' }
} finally { Pop-Location }
