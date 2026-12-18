<#
.SYNOPSIS
  Launcher receiver untuk Task Scheduler. Membaca CORTEX_INGEST_TOKEN dari User environment
  setiap kali dijalankan (menghindari environment lama), lalu menjalankan server_ingest_receiver.py.
  Token hanya ada di memori proses ini dan tidak pernah dicetak.
#>
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$token = [Environment]::GetEnvironmentVariable('CORTEX_INGEST_TOKEN', 'User')
if ($token) { $env:CORTEX_INGEST_TOKEN = $token }
$token = $null

$python = (Get-Command python -ErrorAction Stop).Source
& $python (Join-Path $root 'server_ingest_receiver.py')
