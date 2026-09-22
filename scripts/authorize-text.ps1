[CmdletBinding(DefaultParameterSetName='Hours')]
param(
    [ValidateRange(1,50)][int]$MaxMessages=20,
    [Parameter(ParameterSetName='Hours')][ValidateRange(1,24)][int]$Hours=24,
    [Parameter(Mandatory=$true,ParameterSetName='Minutes')][ValidateRange(5,60)][int]$Minutes,
    [string[]]$CandidateBotIds,
    [switch]$Renew,[switch]$Check
)
$ErrorActionPreference='Stop'
$BridgeTextRoot=Split-Path -Parent $PSScriptRoot
$BridgeTextPython=Join-Path $BridgeTextRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $BridgeTextPython -PathType Leaf)) { throw 'PROJECT_PYTHON_REQUIRED' }
$BridgeTextArguments=@('-m','bridge','authorize-text','--max-messages',"$MaxMessages")
foreach ($BridgeTextCandidate in $CandidateBotIds) { $BridgeTextArguments += @('--candidate-bot',$BridgeTextCandidate) }
if ($PSBoundParameters.ContainsKey('Minutes')) {
    $BridgeTextArguments += @('--minutes',"$Minutes")
    $BridgeTextDuration = "$Minutes minutes"
} else {
    $BridgeTextArguments += @('--hours',"$Hours")
    $BridgeTextDuration = "$Hours hours"
}
if ($Renew) { $BridgeTextArguments += '--renew' }
Push-Location -LiteralPath $BridgeTextRoot
try {
    $BridgeTextPreflightOutput = & $BridgeTextPython @BridgeTextArguments --check
    $BridgeTextPreflightExit = $LASTEXITCODE
    $BridgeTextPreflightOutput | Write-Output
    $BridgeTextPreflight = ($BridgeTextPreflightOutput -join [Environment]::NewLine) | ConvertFrom-Json
    if ($null -ne $BridgeTextPreflight.current) {
        $BridgeTextExpiry = [DateTimeOffset]::FromUnixTimeSeconds([long][Math]::Floor($BridgeTextPreflight.current.expires_at)).ToLocalTime()
        Write-Host ("Existing quota: {0}/{1} used, {2} remaining; expires {3}." -f $BridgeTextPreflight.current.used_messages, $BridgeTextPreflight.current.max_messages, $BridgeTextPreflight.current.remaining_messages, $BridgeTextExpiry.ToString('yyyy-MM-dd HH:mm:ss zzz'))
    }
    if ($BridgeTextPreflightExit -ne 0) { throw 'Authorization preflight stopped. Existing authorization is unchanged; check the code and expiry above.' }
} finally { Pop-Location }
if ($Check) { return }
Write-Host "Owner-only Poe text: GPT-5.4-Nano, at most $MaxMessages accepted messages, valid for $BridgeTextDuration."
if ($CandidateBotIds) { Write-Host ('Additional synthetic text candidates (minimum text verified in owner environment; parameters, attachments and cards unavailable): ' + ($CandidateBotIds -join ', ')) }
Write-Host 'Each submitted question may consume Poe points. This is a message limit, not a monetary or point cap.'
Write-Host 'This action only creates an owner quota. It does not start a gateway or enable another mode. Cancellation and restart do not restore used messages.'
if ($Renew) { Write-Host 'Renewal creates a separate authorization only after the old one is exhausted or expired; old records remain.' }
$BridgeTextConfirmation=Read-Host 'Type ENABLE to authorize this exact owner-only budget; anything else cancels'
if ($BridgeTextConfirmation -cne 'ENABLE') { Write-Host 'Cancelled. No authorization was created.'; return }
Push-Location $BridgeTextRoot
try {
    & $BridgeTextPython @BridgeTextArguments --confirm-owner-text-spend
    if ($LASTEXITCODE -ne 0) { throw 'Authorization stopped. Check the fixed diagnostic code above.' }
} finally { Pop-Location }
