# The weekly run: every store's products, prices, stock and sizes, then the candidates for the next 3D models.
#   powershell -ExecutionPolicy Bypass -File scripts\weekly.ps1
# About 15 minutes. It can be stopped and started again: it goes on from the last saved answer (for two days). When a
# store refuses three times its run ends by itself: try again tomorrow, never faster.
param([string]$Candidates = 'candidates.json', [string[]]$Stores = @('habitt', 'interwood'))
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
$python = '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw 'Run scripts\start.ps1 once first.' }
docker compose up -d --wait
if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL did not start. Is Docker Desktop running?' }
# every picture of a product counts for its 3D model; this wins over an older number in .env
$env:MAX_IMAGES_PER_PRODUCT = '20'
$worst = 0
foreach ($store in $Stores) {
    & $python -m catalogue.cli scrape $store --all
    if ($LASTEXITCODE -ne 0) {
        Write-Host "$store did not finish well: see the lines above. What was read is saved." -ForegroundColor Yellow
        $worst = [Math]::Max($worst, $LASTEXITCODE)
    }
}
& $python -m catalogue.cli targets --candidates $Candidates
if ($LASTEXITCODE -ne 0) { throw 'The candidates could not be written: see the lines above. Do not use an older file.' }
Write-Host 'Next, in the dashboard: scripts\run.ps1'
Write-Host "Only for a NEW list of products to model: scripts\run.ps1 -NoQueue -Choose $((Resolve-Path $Candidates).Path)"
exit $worst
