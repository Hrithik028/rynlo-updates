<#
.SYNOPSIS
    Installs and configures Tailscale on your Windows laptop for Rynlo Remote (default connectivity option).
#>
[CmdletBinding()]
param(
    [int]$Port = 8787
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $PSScriptRoot
$EnvFile = Join-Path $RootDir ".env"
$ExampleFile = Join-Path $RootDir ".env.example"

function Find-Tailscale {
    $cmd = Get-Command tailscale -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $paths = @(
        "C:\Program Files\Tailscale\tailscale.exe",
        "C:\Program Files (x86)\Tailscale\tailscale.exe"
    )
    foreach ($p in $paths) {
        if (Test-Path $p) { return $p }
    }
    return $null
}

$ts = Find-Tailscale
if (-not $ts) {
    Write-Host "Tailscale is not installed. Installing via winget..." -ForegroundColor Cyan
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        winget install --id Tailscale.Tailscale --exact --accept-source-agreements --accept-package-agreements
        $ts = Find-Tailscale
    }
    if (-not $ts) {
        Write-Host "Please install Tailscale manually from https://tailscale.com/download/windows and re-run this script." -ForegroundColor Yellow
        exit 1
    }
}

Write-Host "Checking Tailscale connection..." -ForegroundColor Cyan
$ip = (& $ts ip -4 2>$null | Select-Object -First 1)
if (-not $ip) {
    Write-Host "Tailscale is not logged in yet. Launching 'tailscale up'..." -ForegroundColor Yellow
    & $ts up
    $ip = (& $ts ip -4 2>$null | Select-Object -First 1)
}

if (-not $ip) {
    Write-Host "Could not detect a Tailscale IPv4 address. Open the Tailscale tray icon, sign in, and re-run." -ForegroundColor Red
    exit 1
}

if (-not (Test-Path $EnvFile)) {
    Copy-Item $ExampleFile $EnvFile
}

$content = Get-Content $EnvFile -Raw
if ($content -match "(?m)^BIND_HOST=") {
    $content = [regex]::Replace($content, "(?m)^BIND_HOST=.*$", "BIND_HOST=tailscale")
} else {
    $content += "`r`nBIND_HOST=tailscale`r`n"
}
if ($content -match "(?m)^RYNLO_REMOTE_PORT=") {
    $content = [regex]::Replace($content, "(?m)^RYNLO_REMOTE_PORT=.*$", "RYNLO_REMOTE_PORT=$Port")
}
Set-Content -Path $EnvFile -Value $content -Encoding UTF8

# Ensure an access token exists
& (Join-Path $PSScriptRoot "generate-token.ps1")

Write-Host ""
Write-Host "=== Tailscale Ready ===" -ForegroundColor Green
Write-Host "Laptop Tailscale IP : $ip" -ForegroundColor Cyan
Write-Host "Dashboard URL       : http://${ip}:${Port}" -ForegroundColor Cyan
Write-Host ""
Write-Host "Next steps on your phone:" -ForegroundColor White
Write-Host "  1. Install Tailscale from the App Store (iOS) or Google Play (Android)."
Write-Host "  2. Sign in with the SAME Tailscale account."
Write-Host "  3. Run start.bat on this laptop."
Write-Host "  4. Open http://${ip}:${Port} in your phone's browser and enter your access token."
