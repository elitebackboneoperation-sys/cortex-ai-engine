<#
.SYNOPSIS
  Cek status receiver (port 8787) dan, opsional, kirim 1 event uji dari STB.

.DESCRIPTION
  Default: hanya cek status port 8787 dan jumlah baris log. Tidak mengirim apa pun.
  -SendTest : kirim 1 event uji dari STB (root@192.168.1.130) via SSH kunci cortex_stb.
              Ini menambah 1 baris ke logs\ingested_events.jsonl. Tanpa -SendTest tidak terjadi.
  Token dibaca dari User environment variable CORTEX_INGEST_TOKEN, diteruskan lewat stdin
  sebagai byte ASCII, dan tidak pernah ditampilkan.
#>
[CmdletBinding()]
param(
    [switch]$SendTest,
    [string]$CameraId = 'cam-xiaomi-check',
    [ValidateSet('motion_detected','internal_check')][string]$Event = 'motion_detected'
)
$ErrorActionPreference = 'Stop'

$root   = Split-Path -Parent $PSScriptRoot
$logFile = Join-Path $root 'logs\ingested_events.jsonl'
$key    = Join-Path $env:USERPROFILE '.ssh\cortex_stb'
$stb    = 'root@192.168.1.130'
$remote = "read -r CORTEX_INGEST_TOKEN; export CORTEX_INGEST_TOKEN; cd /root/cortex-ai-engine && python3 edge_ingest_client.py --target-url http://192.168.1.124:8787/ingest --camera-id $CameraId --event motion_detected"

function Get-LogCount {
    if (Test-Path $logFile) { return @(Get-Content $logFile -Encoding UTF8).Count }
    return 0
}

# 1. Status port 8787
$listen = Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -eq 8787 } | Select-Object -First 1
if ($listen) {
    "[OK] port 8787 LISTENING di $($listen.LocalAddress) (pid $($listen.OwningProcess))"
} else {
    "[X] port 8787 TIDAK LISTENING. Jalankan receiver atau task CortexCam-IngestReceiver."
}

# 2. Jumlah baris log
$before = Get-LogCount
"log ingest: $before baris"

if (-not $SendTest) {
    "[DRY-RUN] Tidak ada event dikirim. Tambahkan -SendTest untuk 1 uji pengiriman dari STB."
    return
}

# 3. Token harus ada (nilainya tidak ditampilkan)
$token = [Environment]::GetEnvironmentVariable('CORTEX_INGEST_TOKEN', 'User')
if (-not $token) { throw 'CORTEX_INGEST_TOKEN belum diset di User environment variable.' }
if ($listen -eq $null) { throw 'Port 8787 tidak LISTENING. Uji pengiriman dibatalkan.' }

# 4. Kirim 1 event lewat scripts\send_stb_event.py (logika pengiriman dan verifikasi ada di sana).
#    Token diteruskan lewat environment proses ini, tidak dicetak.
$env:CORTEX_INGEST_TOKEN = $token
$token = $null
try {
    & python (Join-Path $PSScriptRoot 'send_stb_event.py') --camera-id $CameraId --event $Event
    $exit = $LASTEXITCODE
} finally {
    Remove-Item Env:\CORTEX_INGEST_TOKEN -ErrorAction SilentlyContinue
}
if ($exit -ne 0) { throw "Uji kirim gagal (exit $exit)." }
