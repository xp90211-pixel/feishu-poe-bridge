[CmdletBinding()]
param([ValidateSet('Run','Background','Stop','Status','InstallAutostart','AutostartStatus','DisableAutostart')][string]$Mode = 'Run',
      [string]$Profile = 'Default')
$ErrorActionPreference = 'Stop'
$DailyRoot = Split-Path -Parent $PSScriptRoot
$DailyPython = Join-Path $DailyRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $DailyPython)) { throw 'Create the project .venv with Python 3.12 first; see INSTALL.md.' }
Push-Location $DailyRoot
try {
    if ($Mode -eq 'InstallAutostart') { & $DailyPython -X utf8 -m bridge.daily_entry autostart install --profile $Profile }
    elseif ($Mode -eq 'AutostartStatus') { & $DailyPython -X utf8 -m bridge.daily_entry autostart status }
    elseif ($Mode -eq 'DisableAutostart') { & $DailyPython -X utf8 -m bridge.daily_entry autostart disable }
    elseif ($Mode -eq 'Background') { & $DailyPython -X utf8 -m bridge.daily_entry background }
    elseif ($Mode -eq 'Stop') { & $DailyPython -X utf8 -m bridge.daily_entry stop }
    elseif ($Mode -eq 'Status') { & $DailyPython -X utf8 -m bridge.daily_entry status }
    else { & $DailyPython -X utf8 -m bridge.daily_entry run }
    if ($LASTEXITCODE -ne 0) { throw 'Daily service stopped or remains unconfirmed; inspect the fixed diagnostic code.' }
} finally { Pop-Location }
