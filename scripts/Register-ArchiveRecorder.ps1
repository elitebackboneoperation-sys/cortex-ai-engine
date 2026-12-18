# Daftarkan layanan perekam arsip 14 hari + auto-cleanup tiap jam.
# Default hanya rencana. Pendaftaran nyata: tambah -Apply.
param(
  [string]$Repo = "C:\Users\Lenovo_10FL\cortex-ai-engine",
  [string]$Python = "C:/Users/Lenovo_10FL/AppData/Local/Programs/Python/Python315/python.exe",
  [switch]$Apply
)

$ErrorActionPreference = "Stop"
$script = Join-Path $Repo "scripts\archive_recorder.py"

if (-not (Test-Path $script)) { Write-Output "FILE_MISSING: $script"; exit 1 }

$jobs = @(
  @{ Name = "CortexCam-ArchiveRecorder"; Arg = "`"$script`"";
     Trigger = { New-ScheduledTaskTrigger -AtStartup };
     Desc = "Perekam arsip 14 hari CortexCam (substream + auto-cleanup)" },
  @{ Name = "CortexCam-ArchiveCleanup"; Arg = "`"$script`" --cleanup";
     Trigger = { New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
                   -RepetitionInterval (New-TimeSpan -Hours 1) };
     Desc = "Auto-cleanup rekaman > 14 hari atau disk < 15%" }
)

foreach ($job in $jobs) {
  if (-not $Apply) {
    Write-Output ("RENCANA {0} | {1} {2}" -f $job.Name, $Python, $job.Arg)
    continue
  }
  $action = New-ScheduledTaskAction -Execute $Python -Argument $job.Arg -WorkingDirectory $Repo
  $trigger = & $job.Trigger
  $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType S4U -RunLevel Highest
  $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 2)
  Register-ScheduledTask -TaskName $job.Name -Action $action -Trigger $trigger `
    -Principal $principal -Settings $settings -Description $job.Desc -Force | Out-Null
  Write-Output ("TERDAFTAR {0} | {1} {2}" -f $job.Name, $Python, $job.Arg)
}

if (-not $Apply) { Write-Output "DRY_RUN: tidak ada tugas yang didaftarkan. Tambah -Apply." }
