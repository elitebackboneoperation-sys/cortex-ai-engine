# Wrapper untuk Task Scheduler: isi angka event lalu susun laporan.
# Contoh manual:
#   powershell -NoProfile -File scripts\Run-HermesReport.ps1 -Repo "G:\Projects\AgentOsso\cortex-ai-engine" -Kind morning_report

param(
  [string]$Repo = "G:\Projects\AgentOsso\cortex-ai-engine",
  [string]$Python = "python",
  [Parameter(Mandatory = $true)]
  [string]$Kind
)

$ErrorActionPreference = "Stop"
$filler = Join-Path $Repo "fill_report_state.py"
$runner = Join-Path $Repo "report_scheduler.py"
if (-not (Test-Path $filler)) { Write-Output "FILLER_MISSING: $filler"; exit 1 }
if (-not (Test-Path $runner)) { Write-Output "RUNNER_MISSING: $runner"; exit 1 }

& $Python $filler
if ($LASTEXITCODE -ne 0) { Write-Output "FILLER_FAILED"; exit $LASTEXITCODE }
& $Python $runner --kind $Kind --emit --probe
exit $LASTEXITCODE
