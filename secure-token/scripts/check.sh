#!/usr/bin/env bash
# Full quality gate: every step must pass. Usage: bash scripts/check.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PY=".venv/Scripts/python.exe"; [ -x "$PY" ] || PY=".venv/bin/python"
echo "== ruff";   "$PY" -m ruff check src tests migrations scripts
echo "== mypy";   "$PY" -m mypy src
echo "== pytest"; "$PY" -m pytest -q -p no:cacheprovider -W error::DeprecationWarning tests
echo "== tsc";    npx tsc -b
echo "== eslint"; npx eslint src e2e --max-warnings 0
echo "== vitest"; npx vitest run --configLoader runner
echo "== build";  npx vite build
if [ "${ST_RUN_E2E:-0}" = "1" ]; then echo "== playwright"; npx playwright test; fi
echo "ALL GATES PASSED"
