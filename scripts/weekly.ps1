# The weekly run: price, stock and size of every product we already have, then the list of what to model next.
#   powershell -ExecutionPolicy Bypass -File scripts\weekly.ps1
# Slow on purpose (one page a minute for Habitt). It can be stopped and started again at any time. When the store
# refuses three times the run ends by itself: try again tomorrow, never faster.
param([string]$Ids = 'targets.txt')
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
$python = '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw 'Run scripts\start.ps1 once first.' }
docker compose up -d --wait
if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL did not start. Is Docker Desktop running?' }
& $python -m catalogue.cli scrape habitt --known
$scrape = $LASTEXITCODE
& $python -m catalogue.cli targets --ids $Ids
if ($LASTEXITCODE -ne 0) { throw 'The list of products could not be written: see the lines above. Do not use an older list.' }
if ($scrape -ne 0) { Write-Host 'The scrape did not finish: see the lines above. What was read is saved.' -ForegroundColor Yellow }
Write-Host "Next, in the dashboard: scripts\run.ps1 -Select $((Resolve-Path $Ids).Path)"
exit $scrape
