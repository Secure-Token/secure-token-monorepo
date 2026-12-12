param([switch]$Seed)

$ErrorActionPreference = "Stop"

# Resolve project root independently of the caller's working directory.
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $projectRoot

# The host-side launcher uses the published PostgreSQL port. Docker Compose
# supplies its internal "postgres" hostname to the API container.
if (-not $env:DATABASE_URL) {
    $env:DATABASE_URL = "postgresql+psycopg://secure_token:secure_token_dev_only@127.0.0.1:5432/secure_token"
}

Write-Host "ST project root: $projectRoot"
Write-Host "ST database: $($env:DATABASE_URL -replace ':[^:@/]+@', ':***@')"

# Make sure the database is up before migrating (starts the Compose service when it is used locally).
if ($env:DATABASE_URL -match '@(127\.0\.0\.1|localhost):5432/' -and (Get-Command docker -ErrorAction SilentlyContinue)) {
    docker compose up -d --wait postgres
    if ($LASTEXITCODE -ne 0) {
        throw "PostgreSQL did not become healthy. Is Docker Desktop running?"
    }
}

# Apply migrations using the same DATABASE_URL as the application.
& .\.venv\Scripts\python.exe -m alembic upgrade head

if ($LASTEXITCODE -ne 0) {
    throw "Alembic migration failed."
}

# Optional demo data (development only): users for every role, credentials in docs/USERS_INFO.md.
if ($Seed) {
    & .\.venv\Scripts\python.exe scripts\seed_demo.py
    if ($LASTEXITCODE -ne 0) { throw "Demo seeding failed." }
}

# Verify the configured database and migration revision.
@'
import os
from sqlalchemy import inspect, text
from src.st_app.database import engine

with engine.connect() as conn:
    database = conn.execute(text("SELECT current_database()")).scalar()
    revision = conn.execute(
        text("SELECT version_num FROM alembic_version")
    ).scalar()

tables = set(inspect(engine).get_table_names())

print("Application engine:", engine.url)
print("Connected database:", database)
print("Migration revision:", revision)
print("Audit table:", "tool_operation_audit" in tables)

assert engine.dialect.name == "postgresql", "Application is not using PostgreSQL."
assert database == "secure_token", "Application connected to an unexpected database."
assert revision is not None, "Alembic revision is missing."
assert "tool_operation_audit" in tables, "Audit table is missing."
'@ | .\.venv\Scripts\python.exe -

if ($LASTEXITCODE -ne 0) {
    throw "Database verification failed."
}

# Start backend.
& .\.venv\Scripts\python.exe -m uvicorn src.st_app.main:app --host 127.0.0.1 --port 8000

if ($LASTEXITCODE -ne 0) {
    throw "Backend startup failed."
}
