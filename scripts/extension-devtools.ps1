# Thin wrapper around the official CLI; no browser transport or policy changes.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [string]$Command,
    [string[]]$ToolArgs = @(),
    [switch]$Headless
)

$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$packageRoot = Join-Path $projectRoot '.local/chrome-devtools-mcp-1.9.0/node_modules/chrome-devtools-mcp'
$cliPath = Join-Path $packageRoot 'build/src/bin/chrome-devtools.js'
if (-not (Test-Path -LiteralPath $cliPath -PathType Leaf)) {
    throw 'Install chrome-devtools-mcp@1.9.0 locally as documented in docs/EXTENSION_DEBUG_AUTOMATION.md.'
}
$package = Get-Content -LiteralPath (Join-Path $packageRoot 'package.json') -Raw | ConvertFrom-Json
if ($package.version -ne '1.9.0') {
    throw "Unexpected chrome-devtools-mcp version: $($package.version)"
}
$nodePath = (Get-Command node.exe -ErrorAction Stop).Source
if ($Command -eq 'attach-preflight') {
    if ($ToolArgs.Count -gt 0 -or $Headless.IsPresent) {
        throw 'attach-preflight is read-only and does not accept browser options.'
    }
    & $nodePath (Join-Path $PSScriptRoot 'check-extension-attach.mjs')
    if ($LASTEXITCODE -ne 0) {
        throw 'The pinned package could not be recognized by the offline attach diagnostic.'
    }
    return
}
$sha = [System.Security.Cryptography.SHA256]::Create()
try {
    $digest = $sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($projectRoot.ToLowerInvariant()))
    $sessionId = ([System.BitConverter]::ToString($digest)).Replace('-', '').ToLowerInvariant().Substring(0, 24)
} finally {
    $sha.Dispose()
}
$cliArgs = @($Command, "--sessionId=$sessionId")
if ($Command -notin @('start', 'status', 'stop')) {
    # The upstream CLI otherwise auto-starts with its own defaults.
    $pidPath = Join-Path ([System.IO.Path]::GetTempPath()) "chrome-devtools-mcp-$sessionId/daemon.pid"
    $daemonRunning = $false
    if (Test-Path -LiteralPath $pidPath -PathType Leaf) {
        $daemonId = 0
        if ([int]::TryParse((Get-Content -LiteralPath $pidPath -Raw).Trim(), [ref]$daemonId)) {
            $daemonRunning = $null -ne (Get-Process -Id $daemonId -ErrorAction SilentlyContinue)
        }
    }
    if (-not $daemonRunning) {
        throw 'Run scripts/extension-devtools.ps1 start once before tool commands to use the project configuration.'
    }
}
if ($Command -eq 'start') {
    if ($ToolArgs.Count -gt 0) {
        throw 'Start uses the fixed project debugging configuration; do not pass extra start flags.'
    }
    # Preserve explicit false values lost by the upstream 1.9.0 CLI serializer.
    & $nodePath (Join-Path $PSScriptRoot 'start-extension-devtools.mjs') $sessionId $Headless.IsPresent.ToString().ToLowerInvariant()
    if ($LASTEXITCODE -ne 0) {
        throw "chrome-devtools start exited with code $LASTEXITCODE"
    }
    return
} else {
    if ($Headless.IsPresent) {
        throw '-Headless is only supported with start.'
    }
    $cliArgs += $ToolArgs
}
& $nodePath $cliPath @cliArgs
if ($LASTEXITCODE -ne 0) {
    throw "chrome-devtools $Command exited with code $LASTEXITCODE"
}
