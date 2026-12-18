param(
  [string]$Repo = "C:\Users\Lenovo_10FL\cortex-ai-engine",
  [switch]$Apply
)
$ErrorActionPreference = "Stop"
$launcher = Join-Path $Repo "scripts\start_dashboard.ps1"
if (-not (Test-Path $launcher)) { Write-Output "LAUNCHER_MISSING: $launcher"; exit 1 }

$TaskName = "CortexCam-Dashboard"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$launcher`"" -WorkingDirectory (Join-Path $Repo "web_dashboard")
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$repeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 1) -RepetitionDuration (New-TimeSpan -Days 3650)
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -Hidden

if (-not $Apply) {
    Write-Output "DRY_RUN: task $TaskName would be registered. Add -Apply to register."
    return
}

Register-ScheduledTask -TaskName $TaskName -Action $action -Principal $principal -Settings $settings `
    -Trigger @($trigger, $repeat) -Description "CortexCam CCTV dashboard (port 8088, hidden launcher)." -Force | Out-Null
Write-Output "REGISTERED: $TaskName"
