# Token benchmark: Secure Token vs a naive single agent

Produced by `scripts/benchmark.py` on the 30 frozen shopkit cases (`scripts/bench/cases.py`). Tokens are provider-reported input + output. Every run is appended as measured; failures are kept.

## 2026-12-10 15:52 UTC — `deepseek:deepseek-flash` — first live run (6 cases)

> **Invalid run, no measurement.** Every DeepSeek call returned `402 Payment Required` (the account has no credit), so both modes report 0 tokens. It is kept because results are appended as measured. It did expose a worker bug: the failed calls left agent runs open, so ST reported `AGENT_CONCURRENCY_CAP` instead of the provider error (fixed in the same branch; regression test in `tests/integration/test_worker_concurrency.py`).

- **baseline**: 0/6 passed · 0 tokens (0 cached) · 0 calls · — tokens per pass · 6.2 s
- **st**: 0/6 passed · 0 tokens (0 cached) · 12 calls · — tokens per pass · 31.0 s

| Case | Domain | Baseline | Baseline tokens | ST | ST tokens | ST breakdown (step: calls/tokens) |
|---|---|---|---|---|---|---|
| money-rounding | backend | FAIL | 0 | FAIL | 0 | fix: 2/0 · {'fix': 'AGENT_CONCURRENCY_CAP', 'review': 'DEPENDENCY_FAILED'} |
| money-allocate | backend | FAIL | 0 | FAIL | 0 | fix: 2/0 · {'fix': 'AGENT_CONCURRENCY_CAP', 'review': 'DEPENDENCY_FAILED'} |
| money-format-negative | backend | FAIL | 0 | FAIL | 0 | fix: 2/0 · {'fix': 'AGENT_CONCURRENCY_CAP', 'review': 'DEPENDENCY_FAILED'} |
| money-parse-padding | backend | FAIL | 0 | FAIL | 0 | fix: 2/0 · {'review': 'DEPENDENCY_FAILED', 'fix': 'AGENT_CONCURRENCY_CAP'} |
| pricing-tier-order | backend | FAIL | 0 | FAIL | 0 | fix: 2/0 · {'review': 'DEPENDENCY_FAILED', 'fix': 'AGENT_CONCURRENCY_CAP'} |
| pricing-coupon-floor | backend | FAIL | 0 | FAIL | 0 | fix: 2/0 · {'fix': 'AGENT_CONCURRENCY_CAP', 'review': 'DEPENDENCY_FAILED'} |

## 2026-12-10 16:01 UTC — `gemini:gemini-flash-latest` — live run (6 cases)

> **Invalid run, no measurement.** Gemini's free tier answered `429 Too Many Requests` (and one `503`) to every call, so both modes report 0 tokens. A valid measurement needs a paid or higher-quota key.

- **baseline**: 0/6 passed · 0 tokens (0 cached) · 0 calls · — tokens per pass · 228.9 s
- **st**: 0/6 passed · 0 tokens (0 cached) · 18 calls · — tokens per pass · 62.6 s

| Case | Domain | Baseline | Baseline tokens | ST | ST tokens | ST breakdown (step: calls/tokens) |
|---|---|---|---|---|---|---|
| money-rounding | backend | FAIL | 0 | FAIL | 0 | fix: 3/0 · {'fix': 'BUDGET_EXHAUSTED'} |
| money-allocate | backend | FAIL | 0 | FAIL | 0 | fix: 3/0 · {'fix': 'BUDGET_EXHAUSTED'} |
| money-format-negative | backend | FAIL | 0 | FAIL | 0 | fix: 3/0 · {'fix': 'BUDGET_EXHAUSTED'} |
| money-parse-padding | backend | FAIL | 0 | FAIL | 0 | fix: 3/0 · {'fix': 'BUDGET_EXHAUSTED'} |
| pricing-tier-order | backend | FAIL | 0 | FAIL | 0 | fix: 3/0 · {'fix': 'BUDGET_EXHAUSTED'} |
| pricing-coupon-floor | backend | FAIL | 0 | FAIL | 0 | fix: 3/0 · {'fix': 'BUDGET_EXHAUSTED'} |

