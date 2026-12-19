<#
.SYNOPSIS
    Installs cloudflared and configures Cloudflare Tunnel for Rynlo Remote
    (no VPN app required on your phone).

.EXAMPLE
    .\scripts\setup-cloudflare-tunnel.ps1 -Quick
    Starts a temporary trycloudflare.com HTTPS tunnel pointing at 127.0.0.1:8787.

.EXAMPLE
    .\scripts\setup-cloudflare-tunnel.ps1 -TunnelToken "<token>"
    Runs a persistent named Cloudflare Tunnel using a Zero Trust dashboard token.
#>
[CmdletBinding()]
param(
    [switch]$Quick,
    [string]$TunnelToken = "",
    [int]$Port = 8787
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $PSScriptRoot
$EnvFile = Join-Path $RootDir ".env"
$ExampleFile = Join-Path $RootDir ".env.example"

function Find-Cloudflared {
    $cmd = Get-Command cloudflared -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $paths = @(
        "C:\Program Files (x86)\cloudflared\cloudflared.exe",
        "C:\Program Files\cloudflared\cloudflared.exe"
    )
    foreach ($p in $paths) {
        if (Test-Path $p) { return $p }
    }
    return $null
}

$cf = Find-Cloudflared
if (-not $cf) {
    Write-Host "cloudflared is not installed. Installing via winget..." -ForegroundColor Cyan
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        winget install --id Cloudflare.cloudflared --exact --accept-source-agreements --accept-package-agreements
        $cf = Find-Cloudflared
    }
    if (-not $cf) {
        Write-Host "Please install cloudflared from https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/ and re-run." -ForegroundColor Yellow
        exit 1
    }
}

if (-not (Test-Path $EnvFile)) {
    Copy-Item $ExampleFile $EnvFile
}

# Lock Rynlo Remote to loopback only when behind Cloudflare Tunnel
$content = Get-Content $EnvFile -Raw
$content = [regex]::Replace($content, "(?m)^BIND_HOST=.*$", "BIND_HOST=127.0.0.1")
$content = [regex]::Replace($content, "(?m)^RYNLO_REMOTE_SECURE_COOKIE=.*$", "RYNLO_REMOTE_SECURE_COOKIE=true")
if ($content -match "(?m)^RYNLO_REMOTE_PORT=") {
    $content = [regex]::Replace($content, "(?m)^RYNLO_REMOTE_PORT=.*$", "RYNLO_REMOTE_PORT=$Port")
}
Set-Content -Path $EnvFile -Value $content -Encoding UTF8

& (Join-Path $PSScriptRoot "generate-token.ps1")

Write-Host ""
Write-Host "Updated .env to BIND_HOST=127.0.0.1 and RYNLO_REMOTE_SECURE_COOKIE=true." -ForegroundColor Green
Write-Host "Make sure start.bat is running in another terminal before opening the dashboard." -ForegroundColor Yellow

if ($TunnelToken) {
    Write-Host "Starting named Cloudflare Tunnel..." -ForegroundColor Cyan
    & $cf tunnel run --token $TunnelToken
    exit 0
}

if ($Quick -or -not $TunnelToken) {
    Write-Host "Starting Cloudflare Quick Tunnel -> http://127.0.0.1:$Port" -ForegroundColor Cyan
    Write-Host "Note: For a permanent hostname + Cloudflare Access SSO, pass -TunnelToken or use cloudflared-config.yml." -ForegroundColor Gray
    & $cf tunnel --url "http://127.0.0.1:$Port"
}
