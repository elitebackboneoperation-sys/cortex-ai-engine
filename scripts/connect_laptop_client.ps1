# Setup klien laptop -> Mini PC via Tailscale
# Jalankan di PowerShell (Administrator untuk hosts file).

$ErrorActionPreference = "Continue"
$miniPcIp = "100.108.104.80"
$hostAlias = "minipc"
$hostsPath = "$env:SystemRoot\System32\drivers\etc\hosts"
$keyPath = "C:\Users\Hype\.ssh\hype_to_mini"

# 0. Cek admin
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
Write-Host "Running as Administrator: $isAdmin"

# 1. Hosts entry + flushdns
$pattern = "^\s*$([regex]::Escape($miniPcIp))\s+$hostAlias\s*$"
$existing = $false
if (Test-Path $hostsPath) {
    $lines = Get-Content $hostsPath
    foreach ($l in $lines) {
        if ($l -match $pattern) { $existing = $true; break }
    }
}
if (-not $existing) {
    if ($isAdmin) {
        Add-Content -Path $hostsPath -Value "$miniPcIp`t$hostAlias"
        Write-Host "Hosts: entri '$miniPcIp $hostAlias' ditambahkan."
        try { ipconfig /flushdns | Out-Null; Write-Host "DNS cache di-flush." } catch { Write-Host "Gagal flushdns: $($_.Exception.Message)" }
    } else {
        Write-Host "PERINGATAN: bukan Administrator; tidak bisa ubah hosts. Jalankan sebagai Administrator."
    }
} else {
    Write-Host "Hosts: entri '$miniPcIp $hostAlias' sudah ada."
}

# 2. NO_PROXY (proses + user)
$noProxy = "100.64.0.0/10,localhost,127.0.0.1,::1,minipc"
$env:NO_PROXY = $noProxy
$env:no_proxy = $noProxy
[Environment]::SetEnvironmentVariable("NO_PROXY", $noProxy, "User")
[Environment]::SetEnvironmentVariable("no_proxy", $noProxy, "User")
Write-Host "NO_PROXY diatur: $noProxy"

# 3. Map network drive via IP (tidak bergantung DNS)
$cred = Get-Credential -Message "Masukkan kredensial Mini PC (Lenovo_10FL)"
if (Get-PSDrive -Name Z -ErrorAction SilentlyContinue) { Remove-PSDrive -Name Z -Force -ErrorAction SilentlyContinue }
if (Get-PSDrive -Name Y -ErrorAction SilentlyContinue) { Remove-PSDrive -Name Y -Force -ErrorAction SilentlyContinue }
try {
    New-PSDrive -Name Z -PSProvider FileSystem -Root "\$miniPcIp\CortexAIEngine" -Credential $cred -Persist -Scope Global -ErrorAction Stop | Out-Null
    Write-Host "Drive Z: terpasang ke \$miniPcIp\CortexAIEngine"
} catch {
    Write-Host "Gagal map Z: $($_.Exception.Message)"
}
try {
    New-PSDrive -Name Y -PSProvider FileSystem -Root "\$miniPcIp\BuffyBridge" -Credential $cred -Persist -Scope Global -ErrorAction Stop | Out-Null
    Write-Host "Drive Y: terpasang ke \$miniPcIp\BuffyBridge"
} catch {
    Write-Host "Gagal map Y: $($_.Exception.Message)"
}

# 3b. SSH tunnel Ollama (cek dulu agar tidak duplikat)
$tunnelActive = $false
try {
    $conn = Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue
    if ($conn) { $tunnelActive = $true }
} catch { }
if (-not $tunnelActive) {
    $tunnel = Start-Process -FilePath "ssh" -ArgumentList "-N","-L","11434:127.0.0.1:11434","-i",$keyPath,"Lenovo_10FL@$miniPcIp" -PassThru -WindowStyle Hidden
    Start-Sleep -Seconds 2
    Write-Host "SSH tunnel Ollama dimulai (PID $($tunnel.Id))"
} else {
    Write-Host "SSH tunnel Ollama sudah aktif di port 11434; tidak membuat duplikat."
}

# 4. Verifikasi
Write-Host "`n=== VERIFIKASI ==="
# a) resolusi host
try {
    $resolved = [System.Net.Dns]::GetHostAddresses($hostAlias) | Select-Object -ExpandProperty IPAddressToString
    if ($resolved -contains $miniPcIp) { Write-Host "a) Resolusi '$hostAlias' -> $miniPcIp : OK" } else { Write-Host "a) Resolusi '$hostAlias' -> $($resolved -join ',') : MISMATCH" }
} catch { Write-Host "a) Resolusi '$hostAlias' : GAGAL - $($_.Exception.Message)" }

# b) drives
foreach ($d in @("Z","Y")) {
    if (Get-PSDrive -Name $d -ErrorAction SilentlyContinue) { Write-Host "b) Drive ${d}: terbaca : OK" } else { Write-Host "b) Drive ${d}: TIDAK terbaca : GAGAL" }
}

# c) dashboard
try {
    $r = Invoke-WebRequest -Uri "http://$hostAlias`:8790/api/status" -UseBasicParsing -TimeoutSec 8
    if ($r.StatusCode -in 200,401) { Write-Host "c) Dashboard 8790 : OK ($($r.StatusCode))" } else { Write-Host "c) Dashboard 8790 : $($r.StatusCode)" }
} catch {
    $code = $_.Exception.Response.StatusCode.value__
    if ($code -in 200,401) { Write-Host "c) Dashboard 8790 : OK ($code)" } else { Write-Host "c) Dashboard 8790 : GAGAL - $($_.Exception.Message)" }
}

# d) ingest
try {
    $r = Invoke-WebRequest -Uri "http://$hostAlias`:8787" -UseBasicParsing -TimeoutSec 8
    Write-Host "d) Ingest 8787 : reachable ($($r.StatusCode))"
} catch {
    $code = $_.Exception.Response.StatusCode.value__
    if ($code) { Write-Host "d) Ingest 8787 : reachable ($code)" } else { Write-Host "d) Ingest 8787 : GAGAL - $($_.Exception.Message)" }
}

# e) ollama tunnel
try {
    $r = Invoke-WebRequest -Uri "http://localhost:11434/api/tags" -UseBasicParsing -TimeoutSec 8
    if ($r.StatusCode -eq 200) { Write-Host "e) Ollama tunnel 11434 : OK (200)" } else { Write-Host "e) Ollama tunnel 11434 : $($r.StatusCode)" }
} catch {
    $code = $_.Exception.Response.StatusCode.value__
    if ($code -eq 200) { Write-Host "e) Ollama tunnel 11434 : OK (200)" } else { Write-Host "e) Ollama tunnel 11434 : GAGAL - $($_.Exception.Message)" }
}

Write-Host "`n=== SELESAI ==="
