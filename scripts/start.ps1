# First run and every later run on Windows, from any folder:
#   powershell -ExecutionPolicy Bypass -File scripts\start.ps1
# Creates .env (with a random local database password) and .venv when they are missing, starts
# PostgreSQL in Docker, applies migrations and the seed, and runs the checks. Safe to run again:
# an existing .env, database or product is never replaced.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Invoke-Step([string]$What, [scriptblock]$Run) {
    Write-Host "-- $What"
    & $Run
    if ($LASTEXITCODE -ne 0) { throw "$What failed (exit code $LASTEXITCODE)" }
}

if (-not (Test-Path .env)) {
    $bytes = New-Object byte[] 24
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    $rng.GetBytes($bytes); $rng.Dispose()
    $password = ([BitConverter]::ToString($bytes) -replace '-', '').ToLower()
    $text = (Get-Content .env.example -Raw) -replace 'change-me', $password
    [IO.File]::WriteAllText((Join-Path $root '.env'), $text)
    Write-Host '-- created .env with a new local database password (not shown)'
}
# packages: again whenever pyproject.toml changed or the last install did not finish
$stamp = '.venv\installed.txt'
$wanted = (Get-FileHash pyproject.toml).Hash
$uv = Get-Command uv -ErrorAction SilentlyContinue
if (-not (Test-Path .venv\Scripts\python.exe)) {
    if ($uv) { Invoke-Step 'create .venv' { uv venv --python 3.12 .venv } }
    else { Invoke-Step 'create .venv' { py -3 -m venv .venv } }
}
if (-not (Test-Path $stamp) -or (Get-Content $stamp -TotalCount 1) -ne $wanted) {
    if ($uv) {
        Invoke-Step 'install packages' { uv pip install --python .venv\Scripts\python.exe -q -e '.[dev]' }
    } else {
        Invoke-Step 'install packages' { .venv\Scripts\python.exe -m pip install -q -e '.[dev]' }
    }
    Set-Content $stamp $wanted
}
Invoke-Step 'start PostgreSQL (Docker Desktop must be running)' { docker compose up -d --wait }
Invoke-Step 'apply migrations' { .venv\Scripts\python.exe -m alembic upgrade head }
Invoke-Step 'seed stores and categories' { .venv\Scripts\python.exe -m catalogue.cli seed }
Invoke-Step 'check the database' { .venv\Scripts\python.exe -m catalogue.cli db-check }
Write-Host ''
Write-Host 'Ready. Next: .venv\Scripts\python.exe -m catalogue.cli scrape habitt --all'
