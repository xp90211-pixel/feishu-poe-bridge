$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$AccessPath = Join-Path $ProjectRoot '.local\access.json'
if (Test-Path -LiteralPath $AccessPath) { throw 'Access configuration already exists. Review/edit it locally; this script will not overwrite it.' }
Write-Host 'Configure one verified same-tenant test user. No service will be started.'
Write-Host 'Obtain these identifiers from this app in the Feishu developer console or its authenticated test event.'
$AppId = Read-Host 'Feishu App ID'
$TenantKey = Read-Host 'Verified tenant_key'
$OpenId = Read-Host 'Your open_id within this app'
foreach ($Value in @($AppId, $TenantKey, $OpenId)) {
    if ($Value -cnotmatch '^[A-Za-z0-9_-]{1,128}$') { throw 'Invalid identifier. No file was written.' }
}
$Access = @(@{ app_id=$AppId; tenant_key=$TenantKey; user_id=$OpenId })
$Json = ConvertTo-Json -InputObject $Access -Depth 3
[IO.Directory]::CreateDirectory((Split-Path -Parent $AccessPath)) | Out-Null
[IO.File]::WriteAllText($AccessPath, $Json, [Text.UTF8Encoding]::new($false))
Write-Host 'Local access configuration saved. App Secret was not requested or stored.'
