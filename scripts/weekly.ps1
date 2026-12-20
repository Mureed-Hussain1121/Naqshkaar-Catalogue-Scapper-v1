# The weekly run: every store's products, prices, stock and sizes, then the list of what to model next.
#   powershell -ExecutionPolicy Bypass -File scripts\weekly.ps1
# About 15 minutes. It can be stopped and started again: it goes on from the last saved answer (for two days). When a
# store refuses three times its run ends by itself: try again tomorrow, never faster.
param([string]$Ids = 'targets.txt', [string[]]$Stores = @('habitt', 'interwood'))
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
$python = '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw 'Run scripts\start.ps1 once first.' }
docker compose up -d --wait
if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL did not start. Is Docker Desktop running?' }
$worst = 0
foreach ($store in $Stores) {
    & $python -m catalogue.cli scrape $store --all
    if ($LASTEXITCODE -ne 0) {
        Write-Host "$store did not finish well: see the lines above. What was read is saved." -ForegroundColor Yellow
        $worst = [Math]::Max($worst, $LASTEXITCODE)
    }
}
& $python -m catalogue.cli targets --ids $Ids
if ($LASTEXITCODE -ne 0) { throw 'The list of products could not be written: see the lines above. Do not use an older list.' }
Write-Host "Next, in the dashboard: scripts\run.ps1 -Select $((Resolve-Path $Ids).Path)"
exit $worst
