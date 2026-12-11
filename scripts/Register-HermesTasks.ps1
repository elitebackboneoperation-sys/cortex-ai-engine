# Daftarkan jadwal laporan Hermes di Task Scheduler Windows.
# Default hanya menampilkan rencana. Pendaftaran nyata: tambah -Apply.
# Contoh:
#   powershell -NoProfile -File scripts\Register-HermesTasks.ps1
#   powershell -NoProfile -File scripts\Register-HermesTasks.ps1 -Apply

param(
  [string]$Repo = "G:\Projects\AgentOsso\cortex-ai-engine",
  [string]$Python = "python",
  [switch]$Apply
)

$ErrorActionPreference = "Stop"
$wrapper = Join-Path $Repo "scripts\Run-HermesReport.ps1"
if (-not (Test-Path $wrapper)) { Write-Output "WRAPPER_MISSING: $wrapper"; exit 1 }

$jobs = @(
  @{ Name = "Hermes-LaporanPagi"; Kind = "morning_report"; Time = "06:30" },
  @{ Name = "Hermes-RekapMalam";  Kind = "night_recap";    Time = "22:00" }
)

foreach ($job in $jobs) {
  $argv = "-NoProfile -File `"$wrapper`" -Repo `"$Repo`" -Kind $($job.Kind) -Python `"$Python`""
  if (-not $Apply) {
    Write-Output ("RENCANA  {0} | {1} setiap hari | powershell {2}" -f $job.Name, $job.Time, $argv)
    continue
  }
  $action = New-ScheduledTaskAction -Execute "powershell" -Argument $argv -WorkingDirectory $Repo
  $trigger = New-ScheduledTaskTrigger -Daily -At $job.Time
  $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -DontStopIfGoingOnBatteries -AllowStartIfOnBatteries
  Register-ScheduledTask -TaskName $job.Name -Action $action -Trigger $trigger `
    -Settings $settings -Description "Laporan klien Hermes" -Force | Out-Null
  Write-Output ("TERDAFTAR {0} | setiap hari {1}" -f $job.Name, $job.Time)
}

if (-not $Apply) { Write-Output "DRY_RUN: tidak ada tugas yang didaftarkan." }
