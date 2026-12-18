<#
.SYNOPSIS
    CortexCam zero-touch deployment - STB Armbian (Edge Node).

.DESCRIPTION
    Memasang edge node CortexCam di STB Armbian lewat SSH:
    cek koneksi, daftar Tailscale (opsional), salin paket, tulis .env,
    jalankan install-stb.sh, pastikan service aktif, lalu kirim 1 event uji.

    Skrip ini TIDAK menyimpan token, password, atau kredensial.
    Token diambil dari -IngestToken atau env CORTEX_INGEST_TOKEN.
    Token dikirim ke STB lewat stdin, tidak lewat argumen perintah.

.EXAMPLE
    .\zero_touch_deploy.ps1 -StbHost 192.168.1.50 -SiteId SITE-001 `
        -IngestToken $env:CORTEX_INGEST_TOKEN `
        -RtspUrl "rtsp://user:pass@192.168.1.60:554/stream1"

.EXAMPLE
    .\zero_touch_deploy.ps1 -StbHost stb-klien-01 -SiteId SITE-002 `
        -RtspUrl rtsp://192.168.1.60:554/stream1 -TsAuthKey tskey-auth-xxxx
#>
[CmdletBinding()]
param(
    [string]$StbHost = 'stb-klien-01',
    [string]$SiteId,
    [string]$IngestToken = $env:CORTEX_INGEST_TOKEN,
    [string]$RtspUrl,
    [string]$SshUser = 'root',
    [string]$TsAuthKey = '',
    [string]$IngestEndpoint = 'http://100.108.104.80:8787/ingest',
    [string]$PackagePath = '',
    [string]$Go2RtcFile = '',
    [string]$SshKey = $env:CORTEX_SSH_KEY,
    [int]$SshPort = 22,
    [switch]$SkipReadiness
)

$ErrorActionPreference = 'Stop'
$script:SshKey = $SshKey
$script:SshPort = $SshPort

function Write-Step { param([string]$Message) Write-Host "[zt] $Message" -ForegroundColor Cyan }
function Fail { param([string]$Message) Write-Host "[zt] GAGAL: $Message" -ForegroundColor Red; exit 1 }

function Quote-Arg {
    param([string]$Value)
    if ($Value -match '[\s"]') { return '"' + ($Value -replace '"', '\"') + '"' }
    return $Value
}

function Invoke-SshScript {
    param([string]$Command, [string]$ScriptText = '')
    $argList = @('-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=accept-new',
                 '-o', 'ConnectTimeout=12', '-p', "$script:SshPort")
    if ($script:SshKey) { $argList += @('-i', $script:SshKey) }
    $argList += @($script:Target, $Command)

    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = 'ssh'
    $psi.Arguments = (($argList | ForEach-Object { Quote-Arg $_ }) -join ' ')
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardInput = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    try { $psi.StandardInputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

    $proc = [System.Diagnostics.Process]::Start($psi)
    if ($ScriptText) {
        $proc.StandardInput.Write(($ScriptText -replace "`r`n", "`n"))
    }
    $proc.StandardInput.Close()
    $errTask = $proc.StandardError.ReadToEndAsync()
    $out = $proc.StandardOutput.ReadToEnd()
    $err = $errTask.Result
    $proc.WaitForExit()
    return [pscustomobject]@{ ExitCode = $proc.ExitCode; Out = $out; Err = $err }
}

function Invoke-Scp {
    param([string]$LocalPath, [string]$RemotePath)
    $argList = @('-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=accept-new',
                 '-o', 'ConnectTimeout=12', '-P', "$script:SshPort")
    if ($script:SshKey) { $argList += @('-i', $script:SshKey) }
    $argList += @($LocalPath, "$($script:Target):$RemotePath")
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = 'scp'
    $psi.Arguments = (($argList | ForEach-Object { Quote-Arg $_ }) -join ' ')
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $proc = [System.Diagnostics.Process]::Start($psi)
    $errTask = $proc.StandardError.ReadToEndAsync()
    $out = $proc.StandardOutput.ReadToEnd()
    $null = $errTask.Result
    $proc.WaitForExit()
    return $proc.ExitCode
}

# --- Validasi parameter ---
if (-not $SiteId) { Fail "SiteId kosong. Contoh: -SiteId SITE-001" }
if (-not $IngestToken) {
    $secure = Read-Host -AsSecureString "Token ingest untuk $SiteId (tidak ditampilkan)"
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { $IngestToken = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    if (-not $IngestToken) { Fail "IngestToken kosong. Isi -IngestToken atau env CORTEX_INGEST_TOKEN." }
}
if (-not $RtspUrl) { Fail "RtspUrl kosong. Contoh: -RtspUrl rtsp://192.168.1.60:554/stream1" }
if ($SiteId -notmatch '^[A-Za-z0-9._-]+$') { Fail "SiteId hanya boleh huruf, angka, titik, garis bawah, strip." }
if ($IngestEndpoint -notlike '*:8787/ingest') { Write-Host "[zt] PERINGATAN: endpoint bukan port 8787/ingest: $IngestEndpoint" -ForegroundColor Yellow }

# --- Lokasi paket ---
$repoRoot = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
if (-not $PackagePath) {
    foreach ($cand in @((Join-Path $repoRoot 'dist\cortexcam-stb-edge.tar.gz'),
                        (Join-Path (Split-Path $repoRoot -Parent) 'dist\cortexcam-stb-edge.tar.gz'))) {
        if (Test-Path -LiteralPath $cand) { $PackagePath = $cand; break }
    }
}
if (-not $PackagePath -or -not (Test-Path -LiteralPath $PackagePath)) {
    Fail "Tarball tidak ada. Buat: bash deploy/stb/build-package.sh, atau pakai -PackagePath."
}
Write-Step "Paket: $PackagePath ($((Get-Item -LiteralPath $PackagePath).Length) byte)"

if (-not $Go2RtcFile) {
    foreach ($cand in @((Join-Path $repoRoot 'dist\go2rtc_linux_arm64.zip'),
                        (Join-Path $repoRoot 'dist\go2rtc_linux_arm.zip'))) {
        if (Test-Path -LiteralPath $cand) { $Go2RtcFile = $cand; break }
    }
}
if ($Go2RtcFile) {
    if (-not (Test-Path -LiteralPath $Go2RtcFile)) { Fail "Arsip go2rtc tidak ada: $Go2RtcFile" }
    Write-Step "go2rtc lokal: $Go2RtcFile"
} else {
    Write-Step "Arsip go2rtc tidak ada di dist\ - STB akan mengunduh go2rtc dari internet"
}

$script:Target = "$SshUser@$StbHost"
$tsHostname   = "$SiteId-stb"
$remotePkg    = '/tmp/cortexcam-stb-edge.tar.gz'
$remoteGo2rtc = ''
if ($Go2RtcFile) { $remoteGo2rtc = "/tmp/" + (Split-Path $Go2RtcFile -Leaf) }
$envFile      = "/tmp/cortexcam-env-$SiteId.new"
$skipFlag     = if ($SkipReadiness) { '1' } else { '0' }

# --- 1. Cek koneksi SSH ---
Write-Step "Cek SSH ke $($script:Target) ..."
$pre = Invoke-SshScript -Command 'uname -m; command -v python3 || echo NO_PYTHON; command -v tar || echo NO_TAR; sudo -n true 2>/dev/null && echo SUDO_OK || echo SUDO_NO'
if ($pre.ExitCode -ne 0) {
    Fail "SSH ke $($script:Target) gagal. Cek IP/hostname, kunci SSH (-SshKey), dan user. Untuk STB baru: ssh-copy-id $($script:Target)"
}
if ($pre.Out -match 'NO_PYTHON') { Fail "python3 tidak ada di STB. Pasang: sudo apt install -y python3" }
if ($pre.Out -match 'NO_TAR') { Fail "tar tidak ada di STB." }
if ($pre.Out -notmatch 'SUDO_OK') { Write-Host "[zt] PERINGATAN: sudo -n gagal di STB (butuh password?)." -ForegroundColor Yellow }
Write-Step "SSH terhubung. Arsitektur STB: $(($pre.Out -split "`n")[0].Trim())"

# --- 2. Kirim file .env lewat stdin (token tidak masuk argumen perintah) ---
$stamp = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
$envLines = @(
    "# CortexCam STB edge node - dibuat otomatis oleh zero_touch_deploy pada $stamp",
    "# Kunci utama dibaca oleh edge_ingest_client.py. Kunci alias untuk alat lain.",
    "CORTEX_SITE_ID=$SiteId",
    "SITE_ID=$SiteId",
    "CORTEX_TARGET_URL=$IngestEndpoint",
    "INGEST_ENDPOINT=$IngestEndpoint",
    "CORTEX_INGEST_TOKEN=$IngestToken",
    "CAM1_RTSP_URL=$RtspUrl",
    "CAM1_NAME=kamera1",
    "RTSP_URL=$RtspUrl",
    "TS_AUTHKEY=$TsAuthKey",
    "TS_HOSTNAME=$tsHostname",
    "CORTEX_QUEUE_MAX=5000",
    "CORTEX_HEARTBEAT=300"
)
$envText = ($envLines -join "`n") + "`n"
$w = Invoke-SshScript -Command "umask 077; cat > $envFile && echo ENV_WRITTEN" -ScriptText $envText
if ($w.Out -notmatch 'ENV_WRITTEN') { Fail "Gagal menulis $envFile di STB. $($w.Err)" }
Write-Step "Konfigurasi sementara dikirim ke $envFile (izin 600)"

# --- 3. Tailscale (opsional) ---
if ($TsAuthKey) {
    Write-Step "Daftarkan Tailscale sebagai $tsHostname bila belum aktif ..."
    $tsScript = @'
set -u
KEY="$(sed -n 's/^TS_AUTHKEY=//p' "$ENVF" | head -1)"
if [ -z "$KEY" ]; then echo "[ts] TS_AUTHKEY kosong, lewati"; exit 0; fi
if ! command -v tailscale >/dev/null 2>&1; then
  echo "[ts] tailscale belum ada, pasang ..."
  (curl -fsSL https://tailscale.com/install.sh | sh) || { echo "[ts] gagal pasang tailscale"; exit 0; }
fi
sudo -n systemctl enable --now tailscaled >/dev/null 2>&1 || true
sudo -n tailscale up --authkey="$KEY" --hostname="$HOSTNAME_TS" --accept-routes \
  || echo "[ts] tailscale up gagal atau node sudah terdaftar"
echo "[ts] IP: $(sudo -n tailscale ip -4 2>/dev/null | head -1)"
'@
    $ts = Invoke-SshScript -Command "ENVF='$envFile' HOSTNAME_TS='$tsHostname' bash -s" -ScriptText $tsScript
    Write-Host $ts.Out
} else {
    Write-Step "TsAuthKey kosong - lewati pendaftaran Tailscale"
}

# --- 4. Salin paket ke STB ---
Write-Step "Salin paket ke STB ..."
if ((Invoke-Scp -LocalPath $PackagePath -RemotePath $remotePkg) -ne 0) { Fail "scp tarball gagal." }
if ($remoteGo2rtc) {
    if ((Invoke-Scp -LocalPath $Go2RtcFile -RemotePath $remoteGo2rtc) -ne 0) { Fail "scp go2rtc gagal." }
}
Write-Step "Paket tersalin ke $remotePkg"

# --- 5. Pasang di STB, lalu verifikasi ---
Write-Step "Pasang aplikasi, .env, service systemd, dan verifikasi di STB ..."
$deployScript = @'
set -u
PKG="$1"; GO="$2"; ENVF="$3"; SITE="$4"; SKIP="$5"
FAIL=0
say() { printf '[stb] %s\n' "$*"; }

# a) Ekstrak paket ke /opt/cortexcam/app
mkdir -p /opt/cortexcam/app
if ! tar -xzf "$PKG" -C /opt/cortexcam/app; then say "GAGAL ekstrak $PKG"; exit 1; fi
say "Paket diekstrak ke /opt/cortexcam/app"

# b) Tulis .env secara atomik
if [ ! -s "$ENVF" ]; then say "GAGAL: file .env sementara kosong"; exit 1; fi
install -m 600 -o root -g root "$ENVF" /opt/cortexcam/.env.new || { say "GAGAL tulis /opt/cortexcam/.env.new"; exit 1; }
mv -f /opt/cortexcam/.env.new /opt/cortexcam/.env
rm -f "$ENVF"
ln -sfn ../.env /opt/cortexcam/app/.env
say ".env terpasang (600) dan /opt/cortexcam/app/.env -> ../.env"

# c) Jalankan installer non-interaktif
GOARG=""
[ -n "$GO" ] && GOARG="--go2rtc-file $GO"
if ! bash /opt/cortexcam/app/install-stb.sh $GOARG; then
  say "GAGAL: install-stb.sh keluar dengan error"; exit 1
fi
say "install-stb.sh selesai"

# d) Service harus active (running) dan enabled
systemctl daemon-reload
systemctl enable cortexcam-go2rtc cortexcam-ingest >/dev/null 2>&1 || true
systemctl restart cortexcam-go2rtc >/dev/null 2>&1 || true
systemctl restart cortexcam-ingest >/dev/null 2>&1 || true
sleep 6
for U in cortexcam-go2rtc cortexcam-ingest; do
  ACT="$(systemctl is-active "$U" 2>/dev/null || true)"
  ENA="$(systemctl is-enabled "$U" 2>/dev/null || true)"
  if [ "$ACT" = "active" ] && [ "$ENA" = "enabled" ]; then
    say "SERVICE $U: active (running), enabled"
  else
    say "SERVICE $U: GAGAL (is-active=$ACT, is-enabled=$ENA)"
    FAIL=1
  fi
done

# e) Readiness + kirim 1 event uji
if [ "$SKIP" = "1" ]; then
  say "Readiness dilewati (-SkipReadiness)"
else
  say "Jalankan check_stb_readiness.py --send-test ..."
  python3 /opt/cortexcam/app/check_stb_readiness.py --send-test
  RC=$?
  [ "$RC" -eq 0 ] || { say "Readiness keluar dengan kode $RC"; FAIL=1; }
fi

# f) Uji HTTP langsung, tampilkan kode status
CODE="$(python3 - <<'PY'
import json, urllib.request, urllib.error
env = {}
for ln in open("/opt/cortexcam/.env", encoding="utf-8", errors="replace"):
    ln = ln.strip()
    if not ln or ln.startswith("#") or "=" not in ln:
        continue
    k, v = ln.split("=", 1)
    env[k.strip()] = v.strip()
site = env.get("CORTEX_SITE_ID") or env.get("SITE_ID", "")
url = env.get("CORTEX_TARGET_URL") or env.get("INGEST_ENDPOINT", "")
token = env.get("CORTEX_INGEST_TOKEN", "")
body = json.dumps({"site_id": site, "camera_id": "zero-touch",
                   "event": "deploy_check", "source_node": "zero-touch"}).encode()
req = urllib.request.Request(url, data=body, method="POST",
                             headers={"Content-Type": "application/json",
                                      "X-Ingest-Token": token})
try:
    with urllib.request.urlopen(req, timeout=20) as r:
        print(r.status)
except urllib.error.HTTPError as e:
    print(e.code)
    print("[http] " + e.read()[:200].decode("utf-8", "replace"), flush=True)
except Exception as e:
    print(0)
    print("[http] " + type(e).__name__ + ": " + str(e), flush=True)
PY
)"
CODE="$(printf '%s' "${CODE:-0}" | head -1)"
say "HTTP ke receiver: ${CODE:-0}"
case "${CODE:-0}" in
  200) say "HASIL AKHIR: HTTP 200 OK - event uji diterima receiver Mini PC" ;;
  400) say "HASIL AKHIR: HTTP 400 - site_id tidak dikirim/tidak valid"; FAIL=1 ;;
  401) say "HASIL AKHIR: HTTP 401 - token tidak cocok dengan Mini PC"; FAIL=1 ;;
  403) say "HASIL AKHIR: HTTP 403 - site_id belum terdaftar di config/endpoints.json Mini PC"; FAIL=1 ;;
  0)   say "HASIL AKHIR: receiver tidak terjangkau (cek Tailscale, firewall, port 8787)"; FAIL=1 ;;
  *)   say "HASIL AKHIR: HTTP ${CODE} - cek journalctl -u cortexcam-ingest -n 50"; FAIL=1 ;;
esac

# g) Ringkasan log singkat
say "--- 15 baris log terakhir cortexcam-ingest ---"
journalctl -u cortexcam-ingest -n 15 --no-pager 2>/dev/null || true
exit "$FAIL"
'@

$cmd = "sudo -n bash -s -- '$remotePkg' '$remoteGo2rtc' '$envFile' '$SiteId' '$skipFlag'"
$dep = Invoke-SshScript -Command $cmd -ScriptText $deployScript
Write-Host $dep.Out
if ($dep.Err) { Write-Host $dep.Err.Trim() -ForegroundColor DarkGray }

Write-Host ''
if ($dep.ExitCode -eq 0) {
    Write-Host "[zt] SELESAI: STB $SiteId terpasang, service aktif, kiriman uji HTTP 200." -ForegroundColor Green
    exit 0
}
Fail "Deployment $SiteId selesai dengan masalah (kode $($dep.ExitCode)). Cek pesan [stb] di atas."
