[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$BootstrapProjectRoot = Split-Path -Parent $PSScriptRoot
$BootstrapPython = Join-Path $BootstrapProjectRoot '.venv\Scripts\python.exe'

Push-Location -LiteralPath $BootstrapProjectRoot
try {
    if (-not (Test-Path -LiteralPath $BootstrapPython -PathType Leaf)) {
        $BootstrapLauncher = Get-Command py -CommandType Application -ErrorAction SilentlyContinue
        $BootstrapLauncherArgs = @('-3')
        if ($null -eq $BootstrapLauncher) {
            $BootstrapLauncher = Get-Command python -CommandType Application -ErrorAction SilentlyContinue
            $BootstrapLauncherArgs = @()
        }
        if ($null -eq $BootstrapLauncher) {
            throw 'PYTHON_LAUNCHER_NOT_FOUND: Install Python 3.11+ or restore the project virtual environment.'
        }
        & $BootstrapLauncher.Source @BootstrapLauncherArgs -X utf8 -c "import sys; assert sys.version_info >= (3,11), 'Python 3.11+ required'"
        if ($LASTEXITCODE -ne 0) { throw 'Python version check failed.' }
        & $BootstrapLauncher.Source @BootstrapLauncherArgs -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw 'venv creation failed.' }
    }
    & $BootstrapPython -X utf8 -c "import sys; assert sys.version_info >= (3,11), 'Python 3.11+ required'"
    if ($LASTEXITCODE -ne 0) { throw 'Project Python version check failed.' }
    & $BootstrapPython -X utf8 -m bridge doctor
    if ($LASTEXITCODE -ne 0) { throw 'Doctor failed.' }
    & $BootstrapPython -X utf8 -W error::ResourceWarning -m unittest discover -s tests -v
    if ($LASTEXITCODE -ne 0) { throw 'Core tests failed.' }
    & $BootstrapPython -X utf8 -m bridge demo
    if ($LASTEXITCODE -ne 0) { throw 'Mock demo failed.' }
    Write-Host 'Mock-only bootstrap finished. No Poe request and no Feishu login were performed.'
}
finally {
    Pop-Location
}
