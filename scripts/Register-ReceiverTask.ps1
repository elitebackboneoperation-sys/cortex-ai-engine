<#
.SYNOPSIS
  Daftarkan server_ingest_receiver.py ke Windows Task Scheduler (otomatis jalan saat login).

.DESCRIPTION
  Default: DRY-RUN. Hanya menampilkan rencana task, tidak mengubah sistem.
  -Apply       : mendaftarkan task (modifikasi sistem, wajib persetujuan user).
  -Unregister  : menghapus task (dry-run kecuali ditambah -Apply).
  Token TIDAK disimpan di task. Receiver membaca CORTEX_INGEST_TOKEN dari
  User environment variable saat login.
#>
[CmdletBinding()]
param(
    [switch]$Apply,
    [switch]$Unregister
)
$ErrorActionPreference = 'Stop'

$TaskName = 'CortexCam-IngestReceiver'
$root     = Split-Path -Parent $PSScriptRoot
$script   = Join-Path $root 'server_ingest_receiver.py'
$python   = (Get-Command python -ErrorAction Stop).Source

if ($Unregister) {
    if (-not $Apply) {
        "[DRY-RUN] Akan menghapus task '$TaskName'. Tambahkan -Apply untuk menghapus."
        return
    }
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    "Task '$TaskName' dihapus."
    return
}

$launcher = Join-Path $PSScriptRoot 'Start-Receiver.ps1'
$action   = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$launcher`"" -WorkingDirectory $root
$trigger  = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
# Pengulangan tiap 5 menit: jika receiver mati, task menyalakannya lagi.
# MultipleInstances=IgnoreNew (default) mencegah dua receiver berjalan bersamaan.
$repeat   = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 3650)
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -Hidden

if (-not $Apply) {
    "[DRY-RUN] Rencana task '$TaskName':"
    "  Program   : powershell.exe (launcher: $launcher)"
    "  Python    : $python"
    "  Receiver  : `"$script`""
    "  Kerja     : $root"
    "  Pemicu    : saat login user $env:USERNAME, lalu ulang tiap 5 menit (3650 hari)"
    "  Akun      : $env:USERNAME (Interactive, tanpa elevasi)"
    "  Restart   : 3x, jeda 1 menit jika gagal"
    "  Token     : dibaca dari User environment variable CORTEX_INGEST_TOKEN (tidak disimpan di task)"
    "Tambahkan -Apply untuk mendaftarkan task."
    return
}

Register-ScheduledTask -TaskName $TaskName -Action $action `
    -Principal $principal -Settings $settings `
    -Trigger @($trigger, $repeat) `
    -Description 'CortexCam ingest receiver (port 8787). Token dari User env CORTEX_INGEST_TOKEN.' -Force | Out-Null
"Task '$TaskName' terdaftar. Cek: Get-ScheduledTask -TaskName '$TaskName'"
