# Status Agent Oyyo & Agent Osso: jumlah proses, PID, lock, log terakhir.
# Bisa dijalankan langsung di Mini PC atau dari laptop lewat:  ssh minipc ...
param([string]$Repo = "C:\Users\Lenovo_10FL\cortex-ai-engine",
      [string]$Python = "C:\Users\Lenovo_10FL\AppData\Local\Programs\Python\Python315\python.exe",
      [switch]$ResponseTest)
if (-not (Test-Path $Python)) { $Python = (Get-Command python -ErrorAction SilentlyContinue).Source }
$all  = Get-CimInstance Win32_Process -Filter "Name like 'python%'"
$oyyo = @($all | Where-Object { $_.CommandLine -match 'oyyo_telegram_handler\.py' })
$osso = @($all | Where-Object { $_.CommandLine -match 'agent_osso_bridge\.py' })
$mw   = @($all | Where-Object { $_.CommandLine -match 'cortex_motion_watcher\.py' })
Write-Host ""
Write-Host "===== STATUS EBO CORTEXCAM  $(Get-Date -Format 'dd-MM-yyyy HH:mm') WITA ====="
"Agent Oyyo (poller) : {0} proses | PID {1}" -f $oyyo.Count, ((($oyyo | ForEach-Object ProcessId) -join ", ") -replace '^$','-')
"Agent Osso (bridge) : {0} proses | PID {1}" -f $osso.Count, ((($osso | ForEach-Object ProcessId) -join ", ") -replace '^$','-')
"Motion watcher      : {0} proses | PID {1}" -f $mw.Count, ((($mw | ForEach-Object ProcessId) -join ", ") -replace '^$','-')
$ossoDiStb = Test-Path (Join-Path $Repo "agent_osso_bridge\OSSO_DIPINDAH_KE_STB.txt")
if ($ossoDiStb) {
  "Catatan             : Agent Osso sudah pindah ke STB (cek: Desktop\EBO Remote\5 Cek Osso di STB)"
  if ($oyyo.Count -eq 1 -and $osso.Count -eq 0) { Write-Host "HASIL: OK - tepat 1 Oyyo di Mini PC (Osso di STB)" -ForegroundColor Green }
  elseif ($osso.Count -gt 0) { Write-Host "HASIL: Osso LAMA masih hidup di Mini PC - bentrok dengan STB" -ForegroundColor Red }
  else { Write-Host "HASIL: Oyyo tidak 1 proses - jalankan Restart" -ForegroundColor Red }
}
elseif ($oyyo.Count -eq 1 -and $osso.Count -eq 1) { Write-Host "HASIL: OK - tepat 1 Oyyo + 1 Osso" -ForegroundColor Green }
elseif ($oyyo.Count -eq 0 -or $osso.Count -eq 0) { Write-Host "HASIL: ADA YANG MATI - jalankan Restart" -ForegroundColor Red }
else { Write-Host "HASIL: GANDA - jalankan Restart" -ForegroundColor Yellow }
$blog = Join-Path $Repo "agent_osso_bridge\logs\bridge.log"
if (Test-Path $blog) {
  Write-Host "--- Log Osso terakhir ---"
  Get-Content $blog -Tail 6 | Where-Object { $_ -notmatch '(?i)token=|key=|password' }
}
$hlog = Join-Path $Repo "logs\hermes.log"
if (Test-Path $hlog) {
  Write-Host "--- Model AI yang benar-benar menjawab (5 balasan Oyyo terakhir) ---"
  $rows = Get-Content $hlog -Tail 400 | ForEach-Object { try { $_ | ConvertFrom-Json } catch { $null } } |
    Where-Object { $_ -and $_.agent -eq "oyyo" -and $_.ai_model } | Select-Object -Last 5
  if ($rows) { foreach ($r in $rows) { "{0}  {1,-18} {2}" -f ([string]$r.timestamp).Substring(0,19), $r.ai_route, $r.ai_model } }
  else { "  (belum ada balasan tercatat sejak perbaikan)" }
}
$olog = Join-Path $Repo "logs\oyyo_poller.err.log"
if ((Test-Path $olog) -and (Get-Item $olog).Length -gt 0) {
  Write-Host "--- Error Oyyo terakhir ---"
  Get-Content $olog -Tail 5 | Where-Object { $_ -notmatch '(?i)token=|key=|password' }
}
if ($ResponseTest -and $Python) {
  Push-Location $Repo
  $t = Measure-Command { & $Python -m core.oyyo_chat --session tes-singkat --text "halo, tes singkat" --channel local_api | Out-Host }
  "Waktu respons tes singkat: {0:N1} detik" -f $t.TotalSeconds
  Pop-Location
}
