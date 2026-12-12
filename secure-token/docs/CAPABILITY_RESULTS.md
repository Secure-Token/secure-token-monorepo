# Capability results (live local model)

Produced by `scripts/capability_run.py`. Each run is appended as measured; failures are kept.
Pipeline: approved requirement + PRE snapshot -> accepted artifacts -> auto-planner -> agents with LOCAL-only grants -> worker + Ollama -> sandboxed verification -> independent review -> merge.

## Run 2026-12-10 14:26 UTC — model `qwen3:4b`

### DEBUG — **FAIL** (DEBUG plan from TEMPLATE)

- Tests before: exit 1 ( / FAILED (failures=1))
- Tests after: exit 1 ( / FAILED (failures=1))
- Wall time: 939.5 s · model calls: 4 (INVALID_RESPONSE: 4) · local tokens in/out: 4484/8192
- Handoffs: none · human reviews: 0
- Files created: none

| Task | Type | State | Attempts | Failure / blocker | Model calls | Tool calls | Local tokens |
|---|---|---|---|---|---|---|---|
| fix | IMPLEMENTATION | WAITING_DEPENDENCY | 0 | — | 0 | 0 | 0 |
| review | REVIEW | WAITING_DEPENDENCY | 0 | — | 0 | 0 | 0 |
| verify | TEST | WAITING_DEPENDENCY | 0 | — | 0 | 0 | 0 |
| discover | DISCOVERY | BUDGET_EXHAUSTED | 3 | BUDGET_EXHAUSTED | 4 | 0 | 12676 |

