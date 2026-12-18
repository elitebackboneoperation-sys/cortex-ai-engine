# Daftarkan layanan Telegram Agent Oyyo di Task Scheduler Windows.
# Default hanya memeriksa berkas. Pendaftaran nyata: tambah -Apply.
# Contoh:
#   powershell -NoProfile -File scripts\Register-OyyoTelegram.ps1 -Validate
#   powershell -NoProfile -File scripts\Register-OyyoTelegram.ps1 -Apply

param(
  [string]$Repo = "C:\Users\Lenovo_10FL\cortex-ai-engine",
  [string]$Python = "C:/Users/Lenovo_10FL/AppData/Local/Programs/Python/Python315/python.exe",
  [switch]$Validate,
  [switch]$Apply
)

$ErrorActionPreference = "Stop"

$handler   = Join-Path $Repo "oyyo_telegram_handler.py"
$scheduler = Join-Path $Repo "oyyo_scheduler.py"

foreach ($path in @($handler, $scheduler)) {
  if (-not (Test-Path $path)) { Write-Output "FILE_MISSING: $path"; exit 1 }
}

$envFile = Join-Path $Repo ".env"
$hasToken = $false
if (Test-Path $envFile) {
  $hasToken = [bool](Select-String -Path $envFile -Pattern '^TELEGRAM_BOT_TOKEN=.+' -Quiet)
}
Write-Output ("TOKEN_TELEGRAM: {0}" -f $(if ($hasToken) { "terisi" } else { "BELUM diisi" }))
Write-Output ("KILL_SWITCH  : kirim ke klien mengikuti config\external_actions.json")

if ($Validate) {
  & $Python (Join-Path $Repo "oyyo_telegram_handler.py") --dry-run
  Write-Output "VALIDASI selesai. Tidak ada tugas yang didaftarkan."
  exit 0
}

# pythonw.exe = tanpa jendela hitam (jendela tidak tertutup tak sengaja).
$PyBg = $Python -replace "python\.exe$", "pythonw.exe"
if (-not (Test-Path $PyBg)) { $PyBg = $Python }
$bridgeDir = Join-Path $Repo "agent_osso_bridge"
$bridgePy  = Join-Path $bridgeDir ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $bridgePy)) { $bridgePy = $PyBg }
# Poller & bridge: trigger tiap 5 menit sebagai watchdog. Lock PID di kode memastikan
# instance kedua langsung keluar, jadi tetap 1 poller Oyyo + 1 bridge Osso.
$jobs = @(
  @{ Name = "CortexCam-OyyoTelegram";  Exe = $PyBg;     Arg = "`"$handler`" --poll"; Dir = $Repo;      Every = 5; Unit = "minute" },
  @{ Name = "CortexCam-OssoBridge";    Exe = $bridgePy; Arg = "agent_osso_bridge.py"; Dir = $bridgeDir; Every = 5; Unit = "minute" },
  @{ Name = "CortexCam-OyyoScheduler"; Exe = $PyBg;     Arg = "`"$scheduler`" --run"; Dir = $Repo;      Every = 5; Unit = "minute" }
)

foreach ($job in $jobs) {
  $argv = "-NoProfile -ArgumentList `"$($job.Arg)`" -WorkingDirectory `"$Repo`""
  if (-not $Apply) {
    Write-Output ("RENCANA {0} | tiap {1} {2} | {3} {4}" -f $job.Name, $job.Every, $job.Unit, $job.Exe, $job.Arg)
    continue
  }
  $action = New-ScheduledTaskAction -Execute $job.Exe -Argument $job.Arg -WorkingDirectory $job.Dir
  $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes $job.Every)
  # ExecutionTimeLimit 0 = tidak dimatikan otomatis (default Windows 72 jam akan
  # membunuh poller). IgnoreNew = trigger berikutnya tidak membuat instance ganda.
  $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -DontStopIfGoingOnBatteries -AllowStartIfOnBatteries -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 2) -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit ([TimeSpan]::Zero)
  Register-ScheduledTask -TaskName $job.Name -Action $action -Trigger $trigger `
    -Settings $settings -Description "Agent Oyyo Telegram (EBO CortexCam)" -Force | Out-Null
  Write-Output ("TERDAFTAR {0} | tiap {1} {2}" -f $job.Name, $job.Every, $job.Unit)
}

if (-not $Apply) { Write-Output "DRY_RUN: tidak ada tugas yang didaftarkan. Tambah -Apply untuk mendaftar." }
