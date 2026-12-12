# Full quality gate: every step must pass. Usage: pwsh scripts/check.ps1
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$py = ".venv/Scripts/python.exe"
$steps = @(
  @("ruff",   { & $py -m ruff check src tests migrations scripts }),
  @("mypy",   { & $py -m mypy src }),
  @("pytest", { & $py -m pytest -q -p no:cacheprovider -W error::DeprecationWarning tests }),
  @("tsc",    { npx tsc -b }),
  @("eslint", { npx eslint src e2e --max-warnings 0 }),
  @("vitest", { npx vitest run --configLoader runner }),
  @("build",  { npx vite build })
)
foreach ($step in $steps) {
  Write-Host "== $($step[0])"
  & $step[1]
  if ($LASTEXITCODE -ne 0) { throw "gate failed: $($step[0])" }
}
if ($env:ST_RUN_E2E -eq "1") {
  Write-Host "== playwright"
  npx playwright test
  if ($LASTEXITCODE -ne 0) { throw "gate failed: playwright" }
}
Write-Host "ALL GATES PASSED"
