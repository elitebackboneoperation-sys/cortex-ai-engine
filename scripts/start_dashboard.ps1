$ErrorActionPreference = "SilentlyContinue"
$Python = "C:\Users\Lenovo_10FL\AppData\Local\Programs\Python\Python315\python.exe"
$Dashboard = "C:\Users\Lenovo_10FL\cortex-ai-engine\web_dashboard"
$Port = 8088

$listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if (-not $listener) {
    Start-Process -FilePath $Python `
        -ArgumentList "app.py" `
        -WorkingDirectory $Dashboard `
        -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $Dashboard "server.log") `
        -RedirectStandardError (Join-Path $Dashboard "server.err.log")
}
