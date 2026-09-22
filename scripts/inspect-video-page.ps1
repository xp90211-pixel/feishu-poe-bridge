# Queue one fixed read-only Omni inspection. Read its receipt with extension_dev result.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$InspectionId,
    [Parameter(Mandatory = $true)][string]$Instance,
    [Parameter(Mandatory = $true)][string]$BootId,
    [Parameter(Mandatory = $true)][string]$ExtensionId,
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-f]{64}$')][string]$SourceSha256,
    [Parameter(Mandatory = $true)][string]$RegressionRunId,
    [Parameter(Mandatory = $true)][ValidateRange(1,2147483647)][int]$TabId,
    [ValidateSet('blank','parameters')][string]$Phase = 'blank',
    [string]$DocumentId
)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$pythonPath = Join-Path $projectRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) { throw 'PROJECT_PYTHON_REQUIRED' }
$bridgeArguments = @('-X','utf8','-m','bridge.poe_video_page_probe','--root',$projectRoot,
    '--inspection-id',$InspectionId,'--instance',$Instance,'--boot-id',$BootId,'--extension-id',$ExtensionId,
    '--source-sha256',$SourceSha256,'--regression-run-id',$RegressionRunId,'--tab-id',"$TabId",'--phase',$Phase)
if ($DocumentId) { $bridgeArguments += @('--document-id',$DocumentId) }
Push-Location -LiteralPath $projectRoot
try {
    & $pythonPath @bridgeArguments
    if ($LASTEXITCODE -ne 0) { throw 'POE_VIDEO_PAGE_PROBE_STOPPED_CHECK_ORIGINAL_COMMAND' }
} finally { Pop-Location }
