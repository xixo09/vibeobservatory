# Stops the Observatory server (runs hidden, so there is no window to close).
# Usage: powershell.exe -NoProfile -ExecutionPolicy Bypass -File '<repo>\stop.ps1'
# The venv launcher spawns a child with the base interpreter; both carry the venv path in the command line.
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Join-Path $root '.venv\Scripts\python.exe'
$procs = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
    Where-Object { $_.CommandLine -and $_.CommandLine.Contains($python) -and $_.CommandLine -match 'observatory\s+serve' }
if (-not $procs) { Write-Output 'Observatory is not running.'; exit 0 }
foreach ($p in $procs) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
Write-Output "Stopped $(@($procs).Count) process(es)."
