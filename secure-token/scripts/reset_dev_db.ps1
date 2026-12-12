# DEV ONLY: destroys the local Compose PostgreSQL volume and rebuilds the schema from migrations.
# Usage: pwsh scripts/reset_dev_db.ps1 -Confirm
param([switch]$Confirm)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

if (-not $Confirm) {
    throw "This deletes all local development data. Re-run with -Confirm to proceed."
}

docker compose down -v postgres
docker compose up -d --wait postgres
if ($LASTEXITCODE -ne 0) { throw "PostgreSQL did not become healthy." }

if (-not $env:DATABASE_URL) {
    $env:DATABASE_URL = "postgresql+psycopg://secure_token:secure_token_dev_only@127.0.0.1:5432/secure_token"
}
& .\.venv\Scripts\python.exe -m alembic upgrade head
if ($LASTEXITCODE -ne 0) { throw "Alembic migration failed." }
Write-Host "Development database recreated at the latest migration."
