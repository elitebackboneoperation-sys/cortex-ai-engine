# setup-laptop.ps1 - jalankan di laptop (PowerShell sebagai Administrator)
# Fungsi: set DNS ke Pi-hole STB, flush, cek koneksi, ingatkan uBlock/Brave.

$ErrorActionPreference = "Continue"

# 1. Set DNS ke Pi-hole (LAN). Untuk Tailscale, ganti 192.168.1.130 -> 100.92.127.27
$dnsPrimary = "192.168.1.130"
$dnsSecondary = "1.1.1.1"

$iface = Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object { $_.IPAddress -like "192.168.*" -or $_.IPAddress -like "100.*" } |
    Select-Object -First 1 -ExpandProperty InterfaceAlias

if (-not $iface) { Write-Host "Tidak menemukan interface. Set manual."; exit 1 }
Write-Host "Interface:" $iface
Set-DnsClientServerAddress -InterfaceAlias $iface -ServerAddresses @($dnsPrimary, $dnsSecondary)
ipconfig /flushdns | Out-Null
Write-Host "DNS set ke $dnsPrimary (sekunder $dnsSecondary) dan cache di-flush."

# 2. Cek koneksi
function Test-Url($u) {
    try {
        $r = Invoke-WebRequest -Uri $u -UseBasicParsing -TimeoutSec 8
        Write-Host ("OK   " + $u + " -> " + $r.StatusCode)
    } catch {
        Write-Host ("GAGAL " + $u + " -> " + $_.Exception.Message)
    }
}
Test-Url "http://192.168.1.130:8091"
Test-Url "http://100.108.104.80:8100/api/health"

# 3. Uji DNS block
Write-Host ""
Write-Host "Uji DNS block (harus 0.0.0.0):"
nslookup telemetry.microsoft.com $dnsPrimary | Select-String "Address"

# 4. Pengingat
Write-Host ""
Write-Host "PENGINGAT: Iklan YouTube tidak bisa diblokir Pi-hole."
Write-Host "Pasang uBlock Origin (Chrome/Edge/Firefox) atau gunakan Brave Browser."
Write-Host "Chrome Web Store: https://ublockorigin.com/"
