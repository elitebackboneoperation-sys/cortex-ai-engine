# CortexCam - bootstrap Tailscale di Mini PC Windows.
# Jalankan di PowerShell:
#   $env:TS_AUTHKEY = "tskey-auth-..."
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\tailscale-pc-bootstrap.ps1
param(
  [string]$HostName = "cortex-pc"
)

$ErrorActionPreference = "Stop"

if (-not $env:TS_AUTHKEY) {
  Write-Output "TS_AUTHKEY_MISSING"
  exit 2
}

$ts = Get-Command tailscale -ErrorAction SilentlyContinue
if (-not $ts) {
  Write-Output "TAILSCALE_NOT_INSTALLED"
  Write-Output "Pasang Tailscale dari https://tailscale.com/download/windows lalu ulangi."
  exit 3
}

& tailscale up --authkey=$env:TS_AUTHKEY --hostname=$HostName --accept-routes | Out-Null
if ($LASTEXITCODE -ne 0) {
  Write-Output "TAILSCALE_UP_FAILED rc=$LASTEXITCODE"
  exit $LASTEXITCODE
}

$ip = (& tailscale ip -4 2>$null | Select-Object -First 1)
Write-Output "TAILSCALE_OK $ip"

# Aktifkan rute LAN bila diminta.
if ($env:ADVERTISE_ROUTES) {
  & tailscale up --advertise-routes=$env:ADVERTISE_ROUTES | Out-Null
}
exit 0