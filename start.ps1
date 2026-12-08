# Starts the Observatory (collector + web UI) and opens the browser.
# Usage: powershell.exe -NoProfile -ExecutionPolicy Bypass -File '<repo>\start.ps1'
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Join-Path $root '.venv\Scripts\python.exe'
$port = 8765
$url = "http://127.0.0.1:$port/"

$listening = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if (-not $listening) {
    Start-Process -FilePath $python -ArgumentList '-m', 'vibeobservatory', 'serve', '--port', $port `
        -WorkingDirectory $root -WindowStyle Hidden
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 500
        try { Invoke-WebRequest -UseBasicParsing -Uri "$url`healthz" -TimeoutSec 2 | Out-Null; break } catch { }
    }
}
Start-Process $url
