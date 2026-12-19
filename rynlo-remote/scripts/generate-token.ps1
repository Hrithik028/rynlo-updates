<#
.SYNOPSIS
    Generates a cryptographically strong RYNLO_REMOTE_TOKEN and writes it into rynlo-remote/.env.
#>
[CmdletBinding()]
param(
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $PSScriptRoot
$EnvFile = Join-Path $RootDir ".env"
$ExampleFile = Join-Path $RootDir ".env.example"

if (-not (Test-Path $EnvFile)) {
    Copy-Item $ExampleFile $EnvFile
}

$bytes = New-Object byte[] 32
[System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
$token = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')

$content = Get-Content $EnvFile -Raw
if ($content -match "(?m)^RYNLO_REMOTE_TOKEN=(.+)$") {
    $current = $Matches[1].Trim()
    if (-not $Force -and $current -and $current -ne "CHANGE_ME") {
        Write-Host "RYNLO_REMOTE_TOKEN is already set in .env. Pass -Force to rotate it." -ForegroundColor Yellow
        exit 0
    }
    $content = [regex]::Replace($content, "(?m)^RYNLO_REMOTE_TOKEN=.*$", "RYNLO_REMOTE_TOKEN=$token")
} else {
    $content = "RYNLO_REMOTE_TOKEN=$token`r`n" + $content
}

Set-Content -Path $EnvFile -Value $content -Encoding UTF8
Write-Host ""
Write-Host "Generated new RYNLO_REMOTE_TOKEN in .env:" -ForegroundColor Green
Write-Host "  $token" -ForegroundColor Cyan
Write-Host "Keep this token private. Enter it on your phone to unlock the dashboard." -ForegroundColor Gray
