[CmdletBinding(SupportsShouldProcess=$true, ConfirmImpact='Low')]
param([ValidateSet('Chrome','Edge')][string]$Browser = 'Chrome')
$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Vendor = if ($Browser -eq 'Chrome') { 'Google\Chrome' } else { 'Microsoft\Edge' }
$RegistryKey = "HKCU:\Software\$Vendor\NativeMessagingHosts\com.feishu_poe.bridge"
$Expected = Join-Path $ProjectRoot ".local\native-host\$Browser\host.json"
if (Test-Path -LiteralPath $RegistryKey) {
    $Current = (Get-Item -LiteralPath $RegistryKey).GetValue('')
    if ($Current -ne $Expected) { throw 'Registration belongs to another location. Refusing to remove.' }
    if ($PSCmdlet.ShouldProcess($RegistryKey, 'Remove only this project native-host registration')) {
        Remove-Item -LiteralPath $RegistryKey
        Write-Host 'Removed only this project registry entry. Local files retained.'
    }
} else { Write-Host 'No registration found; no changes made.' }
