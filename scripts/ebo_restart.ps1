# Restart Agent Oyyo (1 poller) + Agent Osso (1 bridge), lalu tampilkan status.
param([string]$Repo = "C:\Users\Lenovo_10FL\cortex-ai-engine",
      [string]$Python = "C:\Users\Lenovo_10FL\AppData\Local\Programs\Python\Python315\python.exe")
if (-not (Test-Path $Python)) { $Python = (Get-Command python).Source }
$Bridge = Join-Path $Repo "agent_osso_bridge"
$BridgePy = Join-Path $Bridge ".venv\Scripts\python.exe"
if (-not (Test-Path $BridgePy)) { $BridgePy = $Python }
Write-Host "Menghentikan Oyyo & Osso lama..."
Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
  Where-Object { $_.CommandLine -match 'oyyo_telegram_handler\.py|agent_osso_bridge\.py' } |
  ForEach-Object { Write-Host ("  stop PID {0}" -f $_.ProcessId); Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 2
Remove-Item (Join-Path $Repo "logs\oyyo_poller.lock"), (Join-Path $Bridge "logs\osso_bridge.lock") -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path (Join-Path $Repo "logs"), (Join-Path $Bridge "logs") | Out-Null
Write-Host "Menyalakan lagi..."
if (Get-ScheduledTask -TaskName "CortexCam-OyyoTelegram" -ErrorAction SilentlyContinue) { Start-ScheduledTask -TaskName "CortexCam-OyyoTelegram" }
else { Start-Process -FilePath $Python -ArgumentList "`"$Repo\oyyo_telegram_handler.py`" --poll" -WorkingDirectory $Repo -WindowStyle Hidden `
         -RedirectStandardOutput "$Repo\logs\oyyo_poller.out.log" -RedirectStandardError "$Repo\logs\oyyo_poller.err.log" }
if (Test-Path (Join-Path $Bridge "OSSO_DIPINDAH_KE_STB.txt")) { Write-Host "  Osso berjalan di STB, tidak dinyalakan di Mini PC." }
elseif (Get-ScheduledTask -TaskName "CortexCam-OssoBridge" -ErrorAction SilentlyContinue) { Start-ScheduledTask -TaskName "CortexCam-OssoBridge" }
else { Start-Process -FilePath $BridgePy -ArgumentList "agent_osso_bridge.py" -WorkingDirectory $Bridge -WindowStyle Hidden `
         -RedirectStandardOutput "$Bridge\logs\bridge.out.log" -RedirectStandardError "$Bridge\logs\bridge.err.log" }
Start-Sleep -Seconds 8
& (Join-Path $Repo "scripts\ebo_status.ps1") -Repo $Repo -Python $Python
