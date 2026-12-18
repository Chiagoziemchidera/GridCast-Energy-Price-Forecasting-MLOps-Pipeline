$ErrorActionPreference = "Stop"
$dir = Join-Path $PSScriptRoot "secrets"
New-Item -ItemType Directory -Force $dir | Out-Null
foreach ($item in @(@("pgpassword", "PostgreSQL password"), @("entsoe_token", "ENTSO-E API token"))) {
    $secret = Read-Host $item[1] -AsSecureString
    $value = [System.Net.NetworkCredential]::new("", $secret).Password
    if ([string]::IsNullOrWhiteSpace($value)) { throw "Empty secret" }
    [System.IO.File]::WriteAllText((Join-Path $dir $item[0]), $value, [System.Text.UTF8Encoding]::new($false))
    $value = $null
}
Write-Host "Secret files saved locally. Keep this folder out of Git."
