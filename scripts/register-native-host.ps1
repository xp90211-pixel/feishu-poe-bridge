[CmdletBinding(SupportsShouldProcess=$true, ConfirmImpact='Low')]
param(
    [Parameter(Mandatory=$true)][ValidatePattern('^[a-p]{32}$')][string]$ExtensionId,
    [ValidateSet('Chrome','Edge')][string]$Browser = 'Chrome',
    [switch]$PrepareOnly
)
$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$ProjectPython = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $ProjectPython)) { throw 'Create the project .venv with Python 3.12 first; see INSTALL.md.' }
Push-Location $ProjectRoot
try {
    $DescriptionJson = & $ProjectPython -m bridge.native_setup --extension-id $ExtensionId --browser $Browser --describe
    if ($LASTEXITCODE -ne 0) { throw 'Native host validation failed.' }
    $Description = $DescriptionJson | ConvertFrom-Json
    $RegistryKey = $Description.registry_key
    $ManifestPath = $Description.manifest_path
    Write-Host "Registry: $RegistryKey"
    Write-Host "Manifest: $ManifestPath"
    Write-Host ("Allowed origin: " + $Description.manifest.allowed_origins[0])
    Write-Host 'Project Native host for diagnostics and explicitly enabled daily service. Undo: scripts/unregister-native-host.ps1'
    if (-not $PrepareOnly -and (Test-Path -LiteralPath $RegistryKey)) {
        throw 'Host already registered. Inspect it; this script will not overwrite it.'
    }
    $Action = if ($PrepareOnly) { 'Prepare project-local Native files (no registry change)' } else { 'Prepare project Native host and register for current user' }
    if ($PSCmdlet.ShouldProcess($ManifestPath, $Action)) {
        & $ProjectPython -m bridge.native_setup --extension-id $ExtensionId --browser $Browser | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Native host preparation failed; registry unchanged.' }
        if (-not $PrepareOnly) {
            New-Item -Path $RegistryKey -Force | Out-Null
            Set-Item -LiteralPath $RegistryKey -Value $ManifestPath
            if ((Get-Item -LiteralPath $RegistryKey).GetValue('') -ne $ManifestPath) {
                throw 'Registry verification failed.'
            }
            Write-Host "Registered current-user $Browser host for exactly this extension."
        }
    }
} finally { Pop-Location }
