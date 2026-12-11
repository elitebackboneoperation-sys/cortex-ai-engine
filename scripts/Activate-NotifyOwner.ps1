<#
.SYNOPSIS
  Aktivasi handler notify_owner (WhatsApp MCP) di Mini PC Windows.
  Mengikuti docs/EXTERNAL_ACTIONS_SPEC.md: persetujuan eksplisit, kill switch, uji di folder sementara.

.DESCRIPTION
  Default: DRY-RUN. Hanya menampilkan rencana, tidak mengubah apa pun.
  -Apply : menerapkan perubahan (modifikasi kode, config, env). WAJIB persetujuan user.
  -Rollback : membatalkan aktivasi (kembalikan ke kondisi RANCANGAN).

  Langkah:
  1. Download file terbaru dari GitHub (handlers_external.py, module_manifest.py, tests).
  2. Verifikasi CORTEX_OWNER_NUMBER terisi di User env.
  3. Perbarui config/external_actions.json: tambah penerima "ryan", kill switch tetap false.
  4. Aktifkan handler: impor notify_owner di action_worker.py, daftarkan di HANDLERS.
  5. Nyalakan kill switch (external_actions_enabled = true).
  6. Jalankan tes pipeline (580/580).
  7. Uji di folder sementara dengan jaringan diblokir.

  Token, nomor telepon, dan password TIDAK pernah dicetak atau ditulis ke log.

  Catatan status: tes pipeline dan module manifest mendukung dua kondisi sah,
  yaitu rancangan (belum terdaftar) dan aktif (terdaftar). Setelah -Apply, tes
  harus tetap 580/580 tanpa perubahan tambahan.
#>
[CmdletBinding()]
param(
    [switch]$Apply,
    [switch]$Rollback,
    [switch]$SkipDownload,
    [switch]$SkipTests
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$python = (Get-Command python -ErrorAction Stop).Source

# ---- Konstanta ----
$githubRaw = 'https://raw.githubusercontent.com/elitebackboneoperation-sys/cortex-ai-engine/main'
$filesToDownload = @(
    'core/handlers_external.py',
    'core/module_manifest.py',
    'tests/run_pipeline_tests.py'
)

# ---- Fungsi bantu ----
function Show-Plan {
    param([string]$Message)
    Write-Host "[RENCANA] $Message" -ForegroundColor Cyan
}

function Show-Ok {
    param([string]$Message)
    Write-Host "[OK] $Message" -ForegroundColor Green
}

function Show-Fail {
    param([string]$Message)
    Write-Host "[X] $Message" -ForegroundColor Red
}

function Show-Warn {
    param([string]$Message)
    Write-Host "[!] $Message" -ForegroundColor Yellow
}

function Get-OwnerNumber {
    # Windows: User environment. Linux (automation): fallback ke environment proses.
    $v = $null
    try { $v = [Environment]::GetEnvironmentVariable('CORTEX_OWNER_NUMBER', 'User') } catch { $v = $null }
    if ([string]::IsNullOrWhiteSpace($v)) { $v = $env:CORTEX_OWNER_NUMBER }
    return $v
}

# ---- Rollback ----
if ($Rollback) {
    if (-not $Apply) {
        Show-Plan "Akan membatalkan aktivasi notify_owner:"
        Show-Plan "  1. Kembalikan action_worker.py (hapus impor & registrasi notify_owner)."
        Show-Plan "  2. Set external_actions_enabled = false di config/external_actions.json."
        Show-Plan "  3. Tambahkan -Apply untuk menerapkan."
        return
    }
    Show-Warn "Rollback memerlukan persetujuan user. Lanjutkan? (Y/N)"
    $confirm = Read-Host
    if ($confirm -ne 'Y') { Show-Fail "Rollback dibatalkan."; return }

    # 1. Kembalikan action_worker.py
    $awPath = Join-Path $root 'action_worker.py'
    $awContent = Get-Content $awPath -Raw -Encoding UTF8
    $awContent = $awContent -replace 'from core\.handlers_external import notify_owner\r?\n?', ""
    $awContent = $awContent -replace [regex]::Escape('    "notify_owner": notify_owner,'), ""
    Set-Content -Path $awPath -Value $awContent -Encoding UTF8 -NoNewline
    Show-Ok "action_worker.py dikembalikan (notify_owner tidak terdaftar)."

    # 2. Kill switch mati
    $cfgPath = Join-Path $root 'config\external_actions.json'
    $cfg = Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $cfg.external_actions_enabled = $false
    $cfg | ConvertTo-Json -Depth 5 | Set-Content -Path $cfgPath -Encoding UTF8
    Show-Ok "Kill switch dimatikan (external_actions_enabled = false)."

    Show-Ok "Rollback selesai. Handler notify_owner tidak aktif."
    return
}

# ---- Dry-run plan ----
if (-not $Apply) {
    Write-Host ""
    Write-Host "=== RENCANA AKTIVASI notify_owner (DRY-RUN) ===" -ForegroundColor Cyan
    Write-Host ""
    Show-Plan "1. Download file terbaru dari GitHub (kecuali -SkipDownload):"
    foreach ($f in $filesToDownload) { Show-Plan "     $f" }
    Show-Plan "2. Verifikasi CORTEX_OWNER_NUMBER di User environment variable."
    Show-Plan "3. Perbarui config/external_actions.json:"
    Show-Plan "     - Tambah penerima 'ryan' (alias, channel agent_kerja, number_ref env:CORTEX_OWNER_NUMBER, allowed_cameras cam-xiaomi-check)."
    Show-Plan "     - Kill switch tetap false (diaktifkan terpisah setelah uji)."
    Show-Plan "4. Aktifkan handler di action_worker.py:"
    Show-Plan "     - Tambah: from core.handlers_external import notify_owner"
    Show-Plan "     - Tambah: `"notify_owner`": notify_owner di HANDLERS"
    Show-Plan "5. Nyalakan kill switch (external_actions_enabled = true)."
    Show-Plan "6. Jalankan tes pipeline (python tests\run_pipeline_tests.py)."
    Show-Plan "7. Uji di folder sementara dengan jaringan diblokir."
    Write-Host ""
    Show-Warn "Tambahkan -Apply untuk menerapkan. Persetujuan user WAJIB (docs/EXTERNAL_ACTIONS_SPEC.md bagian 5)."
    Write-Host ""
    Show-Warn "LANGKAH MANUAL YANG DIPERLUKAN SEBELUM -Apply:"
    Show-Warn "  a. Set CORTEX_OWNER_NUMBER di User env (jika belum):"
    Show-Warn "     [Environment]::SetEnvironmentVariable('CORTEX_OWNER_NUMBER', '<nomor>', 'User')"
    Show-Warn "  b. Pastikan WhatsApp MCP gateway aktif di Mini PC."
    Show-Warn "  c. Backup folder project sebelum aktivasi."
    return
}

# ---- Apply (memerlukan persetujuan) ----
Write-Host ""
Write-Host "=== AKTIVASI notify_owner (APPLY) ===" -ForegroundColor Yellow
Write-Host ""
Show-Warn "PERINGATAN: Ini akan mengubah kode, config, dan kill switch."
Show-Warn "Pastikan Anda sudah membaca docs/EXTERNAL_ACTIONS_SPEC.md."
$confirm = Read-Host "Ketik 'YA' untuk melanjutkan"
if ($confirm -ne 'YA') { Show-Fail "Aktivasi dibatalkan."; return }

# 1. Download file terbaru dari GitHub
if (-not $SkipDownload) {
    Show-Plan "Mengunduh file terbaru dari GitHub..."
    foreach ($f in $filesToDownload) {
        $url = "$githubRaw/$f"
        $dest = Join-Path $root $f
        $dir = Split-Path -Parent $dest
        if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
        try {
            Invoke-WebRequest -Uri $url -OutFile $dest -UseBasicParsing
            Show-Ok "  $f"
        } catch {
            Show-Fail "  Gagal unduh $f : $_"
            throw
        }
    }
} else {
    Show-Warn "Lewati unduhan (-SkipDownload)."
}

# 2. Verifikasi CORTEX_OWNER_NUMBER
$ownerNumber = Get-OwnerNumber
if ([string]::IsNullOrWhiteSpace($ownerNumber)) {
    Show-Fail "CORTEX_OWNER_NUMBER belum diset di User environment variable."
    Show-Warn "Set dulu: [Environment]::SetEnvironmentVariable('CORTEX_OWNER_NUMBER', '<nomor>', 'User')"
    throw "CORTEX_OWNER_NUMBER missing"
}
Show-Ok "CORTEX_OWNER_NUMBER terisi (nilai tidak ditampilkan)."

# 3. Perbarui config/external_actions.json
$cfgPath = Join-Path $root 'config\external_actions.json'
$cfg = Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json

# Tambah penerima "ryan" jika belum ada
$hasRyan = $false
foreach ($r in $cfg.recipients) {
    if ($r.alias -eq 'ryan') { $hasRyan = $true; break }
}
if (-not $hasRyan) {
    $ryanRecipient = [PSCustomObject]@{
        alias           = 'ryan'
        channel         = 'agent_kerja'
        number_ref      = 'env:CORTEX_OWNER_NUMBER'
        allowed_cameras = @('cam-xiaomi-check')
    }
    if ($null -eq $cfg.recipients) { $cfg.recipients = @() }
    $cfg.recipients = @($cfg.recipients) + $ryanRecipient
    Show-Ok "Penerima 'ryan' ditambahkan ke config."
} else {
    Show-Warn "Penerima 'ryan' sudah ada, dilewati."
}

# Kill switch tetap false pada tahap ini (diaktifkan setelah uji)
$cfg.external_actions_enabled = $false
$cfg | ConvertTo-Json -Depth 5 | Set-Content -Path $cfgPath -Encoding UTF8
Show-Ok "Config diperbarui (kill switch tetap false)."

# 4. Aktifkan handler di action_worker.py
$awPath = Join-Path $root 'action_worker.py'
$awContent = Get-Content $awPath -Raw -Encoding UTF8

# Tambah impor jika belum ada
if ($awContent -notmatch 'from core\.handlers_external import notify_owner') {
    $awContent = $awContent -replace 'from core\.handlers_internal import record_internal_notice',
        "from core.handlers_internal import record_internal_notice`nfrom core.handlers_external import notify_owner"
    Show-Ok "Impor notify_owner ditambahkan."
} else {
    Show-Warn "Impor notify_owner sudah ada."
}

# Daftarkan di HANDLERS jika belum
if ($awContent -notmatch '"notify_owner":\s*notify_owner') {
    $awContent = $awContent -replace '("record_internal_notice": record_internal_notice,)',
        "`$1`n    `"notify_owner`": notify_owner,"
    Show-Ok "notify_owner didaftarkan di HANDLERS."
} else {
    Show-Warn "notify_owner sudah terdaftar di HANDLERS."
}

Set-Content -Path $awPath -Value $awContent -Encoding UTF8 -NoNewline

# 5. Nyalakan kill switch
$cfg2 = Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
$cfg2.external_actions_enabled = $true
$cfg2 | ConvertTo-Json -Depth 5 | Set-Content -Path $cfgPath -Encoding UTF8
Show-Ok "Kill switch dinyalakan (external_actions_enabled = true)."

# 6. Jalankan tes pipeline
if (-not $SkipTests) {
    Show-Plan "Menjalankan tes pipeline..."
    & $python (Join-Path $root 'tests\run_pipeline_tests.py')
    if ($LASTEXITCODE -ne 0) {
        Show-Fail "Tes pipeline GAGAL. Membatalkan aktivasi."
        # Rollback otomatis
        $cfg3 = Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $cfg3.external_actions_enabled = $false
        $cfg3 | ConvertTo-Json -Depth 5 | Set-Content -Path $cfgPath -Encoding UTF8
        Show-Warn "Kill switch dimatikan kembali (tes gagal)."
        throw "Tests failed"
    }
    Show-Ok "Tes pipeline lulus."
} else {
    Show-Warn "Lewati tes (-SkipTests)."
}

# 7. Verifikasi module manifest
Show-Plan "Memverifikasi module manifest..."
& $python -c "import sys; sys.path.insert(0,'.'); from core.module_manifest import build_manifest; from pathlib import Path; m=build_manifest(Path('core'), Path('action_worker.py'), Path('tests/run_pipeline_tests.py')); print('Manifest OK' if m['ok'] else m['issues']); sys.exit(0 if m['ok'] else 1)"
if ($LASTEXITCODE -ne 0) {
    Show-Fail "Module manifest check GAGAL (drift). Periksa output di atas."
    throw "Manifest drift"
}

Write-Host ""
Write-Host "=== AKTIVASI SELESAI ===" -ForegroundColor Green
Write-Host ""
Show-Ok "Handler notify_owner terdaftar di HANDLERS."
Show-Ok "Kill switch: ON."
Show-Ok "Penerima: ryan (cam-xiaomi-check)."
Show-Ok "CORTEX_OWNER_NUMBER: terisi."
Write-Host ""
Show-Warn "LANGKAH BERIKUTNYA (manual):"
Show-Warn "  1. Uji di folder sementara dengan jaringan diblokir."
Show-Warn "  2. Verifikasi tidak ada panggilan jaringan selama uji."
Show-Warn "  3. Jika ada masalah, jalankan: .\Activate-NotifyOwner.ps1 -Rollback -Apply"
Show-Warn "  4. Rotasi password STB dan DVR yang sudah terekspos di chat."
