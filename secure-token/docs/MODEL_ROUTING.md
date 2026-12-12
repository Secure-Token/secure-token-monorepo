# Model routing, budgets and token accounting

Every model call in Core — requirement review, chat replies, agent steps, the semantic judge, research planning —
goes through one module, the **ProviderGateway** (`gateway.py`). Nothing else talks to a model.

## Providers

| Provider | Kind | Enabled when | Default model | Setting |
|---|---|---|---|---|
| `local` | Ollama on this machine | always | `qwen3:4b` | `OLLAMA_BASE_URL`, `QWEN_MODEL` |
| `anthropic` | central (cloud) | `ANTHROPIC_API_KEY` set | `claude-opus-5-5` | `ANTHROPIC_MODEL` |
| `openai` | central | `OPENAI_API_KEY` set | `gpt-5` | `OPENAI_MODEL` |
| `mistral` | central | `MISTRAL_AI_API_KEY` set | `mistral-medium-latest` | `MISTRAL_MODEL`, `MISTRAL_AI_BASE_URL=https://api.mistral.ai/v1` |
| `gemini` | central | `GEMINI_API_KEY` set | `gemini-flash-latest` | `GEMINI_MODEL` |
| `deepseek` | central | `DEEPSEEK_API_KEY` set | `deepseek-flash` | `DEEPSEEK_MODEL` |
| `groq` | central, free tier | `GROQ_API_KEY` set | `openai/gpt-oss-120b` | `GROQ_MODEL` |
| `cerebras` | central, free tier | `CEREBRAS_API_KEY` set | `gpt-oss-120b` | `CEREBRAS_MODEL` |
| `openrouter` | central, free tier | `OPENROUTER_API_KEY` set | `openrouter/free` (routes across free models) | `OPENROUTER_MODEL` |
| `github` | central, free tier | `GITHUB_MODELS_TOKEN` set (never `GITHUB_TOKEN`) | `openai/gpt-4.1` | `GITHUB_MODELS_MODEL` |
| `huggingface` | central, free tier | `HF_TOKEN` set | `Qwen/Qwen4-35B-A3B` | `HF_MODEL` |

Free tiers are rate-limited: a 429 counts as transient, and after the bounded retries the gateway moves to the next
provider in the chain. The default model ids were checked against each provider's model list in December 2026.

**Order** (`provider_catalog.provider_chain`): `ST_LLM_PROVIDER` is tried first (default `local`);
`ST_LLM_FALLBACKS` (comma-separated, e.g. `anthropic,openai,local`) is tried next, in order, when the previous one
is unavailable (no key, outage, rate limit). Errors another provider cannot fix — a cancelled call, an exhausted
budget — stop the chain. `ST_AGENT_MODEL` can pin agent calls to one registered model.

## Data classes: what may leave the machine

| Class | Example | Local model | Cloud models |
|---|---|---|---|
| PUBLIC | public docs | yes | yes |
| PROJECT_SHARED | normal project context | yes | yes |
| TASK_RESTRICTED | task-only material | yes | **no** |
| SENSITIVE | secrets, personal data | yes | **no** |

Cloud models are registered for PUBLIC and PROJECT_SHARED only, so routing can never send restricted or sensitive
data off the machine. High-risk work (auth, RBAC, security, schema, secrets) is never routed to a local-only model
when a central model is required by policy.

## Specialist routing (free models per task class)

Before the router scores anything, `core_llm.model_chain(task_class)` builds the candidate list from the
**model roster**: the configured providers' models for that task class, ordered by public-benchmark prior, minus
models that are cooling down after a 429 or are at their free-tier limit. For judging (EVALUATE/REVIEW), the
author's model family is left out. The operator chain (`ST_LLM_PROVIDER`, `ST_LLM_FALLBACKS`) follows. A failed
model is excluded on the next attempt. See [MODEL_SELECTION.md](MODEL_SELECTION.md) for the ranking, its sources
and the live provider check.

## How the model is chosen (`routing.py`)

Every model call goes through the router in two steps: **hard gates** and then a **score**. The gates decide
which models are allowed at all. The score picks the best of the allowed ones.

### Step 1: hard gates (any failure rules the model out)

The gates include `FREE_TIER_LIMIT_OR_COOLDOWN` (from `model_quota`), unless the model is pinned.


| Gate | Rejection code |
|---|---|
| Not already tried for this stage (after a failure) | `ALREADY_ATTEMPTED` |
| Enabled, within its validity dates, not marked unavailable | `DISABLED_OR_EXPIRED`, `UNAVAILABLE` |
| The data class is on the model's allowlist (restricted data never leaves the machine) | `DATA_CLASS_NOT_APPROVED` |
| Has every capability the call needs (structured output, tool calls) | `CAPABILITY_MISSING:…` |
| Context + output tokens fit the context window; output fits the output limit | `CONTEXT_WINDOW_EXCEEDED`, `OUTPUT_CAPACITY_EXCEEDED` |
| High-risk work is not sent to a local-only model | `HIGH_RISK_LOCAL_FORBIDDEN` |
| Benchmarked for this task class, **or** configured by the operator (`ST_LLM_PROVIDER`, `ST_LLM_FALLBACKS`, `ST_AGENT_MODEL`) | `CENTRAL_NOT_BENCHMARKED`, `LOCAL_NOT_BENCHMARKED` |
| A local model that is not operator-configured must be within 95% of the best central pass rate | `LOCAL_BELOW_RELATIVE_PASS_RATE`, `LOCAL_SEMANTIC_GAP` |

The grant and budget checks run around the call (preflight), and are never relaxed by the score.

### Step 2: the score

```
score = 0.40·Q + 0.25·E + 0.20·L + 0.10·A + 0.05·F + P
```

| Term | Meaning | How it is measured | When unknown |
|---|---|---|---|
| **Q** quality | How often this model's work passes evaluation for this task class | Rolling mandatory pass rate over the last 50 evaluated steps (`benchmark_profile`) | 0.5 |
| **E** token efficiency | How few paid (central) tokens it spends | `1 − expected central tokens ÷ the largest among the candidates`. Local models have no central spend, so E = 1 | 0.5 |
| **L** latency | How fast it answers | `1 − p90 latency ÷ the slowest candidate's p90` | 0.5 |
| **A** availability | How reliably it answers | Measured availability, else 1.0 when AVAILABLE and 0.5 when DEGRADED | — |
| **F** context fit | Headroom left in the context window | `1 − (context + output tokens) ÷ context window` | — |
| **P** operator preference | Your provider order | `0.05 × (n − i) ÷ n` for the i-th of n configured models (first = +0.05) | 0 |

The highest score wins. A tie goes to the earlier configured provider, then to the model key, so the choice is
always deterministic. If no model passes the gates, the call stops with `MODEL_UNAVAILABLE` (or
`HUMAN_REQUIRED` for high-risk work); quality and privacy are never quietly lowered.

**Learning from results.** When a plan step is evaluated as PASS or FAIL, the outcome is fed back into the profile
of each model that step used: the pass rate (Q), p90 latency (L) and, for cloud models, the average tokens per call
(E). So the router gradually prefers the models that actually get your project's work right at the lowest cost.

**Failover.** If the chosen model fails for a provider reason (outage, rate limit, timeout), it is removed from the
set and the router scores the rest again. A failure that another provider cannot fix (a cancelled task, a denied
permission or an exceeded budget) stops immediately. `ST_AGENT_MODEL` still pins agent steps to a single model.

### Worked example

A FIX step needs 4,000 context tokens and up to 1,000 output tokens. Configured order:
`ST_LLM_PROVIDER=local`, `ST_LLM_FALLBACKS=anthropic,mistral`.

| Model | Q | E | L | A | F | P | Score |
|---|---|---|---|---|---|---|---|
| qwen3:4b (local, 32k window) | 0.55 | 1.00 | 0.00 | 1.00 | 0.85 | 0.050 | 0.22 + 0.25 + 0 + 0.10 + 0.04 + 0.05 = **0.66** |
| claude-opus-5-5 (200k) | 0.92 | 0.00 | 0.40 | 1.00 | 0.98 | 0.033 | 0.37 + 0 + 0.08 + 0.10 + 0.05 + 0.03 = **0.63** |
| mistral-medium-latest (128k) | 0.70 | 0.40 | 0.70 | 1.00 | 0.96 | 0.017 | 0.28 + 0.10 + 0.14 + 0.10 + 0.05 + 0.02 = **0.69** |

Here Mistral wins: it is not the best on quality or the cheapest, but it is good enough on quality, fast and
moderately cheap. If the local model's pass rate climbs to 0.65, its score becomes 0.70 and it takes over.

Every decision is stored in `route_decision`: the rejected models with their reasons, and each candidate's score
and components (Q, E, L, A, F, P). It is visible at `GET /api/v1/tasks/{id}/route-decisions`, and the rationale
spells out the arithmetic.

## One call, step by step

1. **Preflight**: grant valid, task not cancelled, baseline not stale; **reserve** budget.
2. Insert a `model_call` row (IN_PROGRESS) and commit it **before** the network call — so even a crash leaves a
   record.
3. Call the provider adapter (`providers.py`).
4. Finalise the row once: status, latency, response hash, and a `token_usage_snapshot` row.
5. **Settle** the budget with actual usage. Unknown usage keeps the full reservation (never counted as zero).

Retries: at most 2 retries for transient errors (backoff 1 s then 4 s, ±20% jitter, honouring `Retry-After`);
one repair attempt for invalid structured output; then at most one fallback route per stage. Each retry is its own
`model_call` row linked to its parent. **Prompts are hashed, never stored or logged.**

Timeouts: local model 600 s (`ST_LOCAL_TIMEOUT_SECONDS`), agent calls 600 s (`ST_AGENT_TIMEOUT_SECONDS`).

## Token accounting (exact, not estimated)

`usage.py` normalises each provider's own usage report (Ollama `prompt_eval_count`/`eval_count`; Anthropic, OpenAI,
Mistral `usage`):

- **input** and **output** are inclusive; cached input is a subset of input and reasoning a subset of output —
  never added twice.
- A value the provider did not report is **unknown** (`null`), never zero. Zero only when the provider reported
  zero.
- Estimates (`utf8-bytes-div4`) are kept in separate fields and never become REPORTED.

**Usage & spend** totals use reported tokens only; calls without reported usage are listed separately and excluded
from totals. Drill down by task, stage and model to individual calls (`/api/v1/projects/{id}/usage`,
`/api/v1/tasks/{id}/usage`).

## Budgets

| Level | Limits |
|---|---|
| Plan task | central and local token budgets, retry cap, reserve |
| Agent grant | 20 model calls, 100 tool calls, 30k central tokens, 15k local tokens |
| Context packet | stage caps; the approved requirement and mandatory ACs are never dropped |

Exceeding a budget moves the task to `BUDGET_EXHAUSTED`; it is never silently continued.

## Web research (`research.py`)

Used when it helps (an amendment to spec 14's "no research by default", see [DECISIONS.md](DECISIONS.md)): BUILD
work, changes adding dependencies, research questions, and low-confidence intake.

1. Plan 3–5 sub-queries (approach, pitfalls, current library versions).
2. Tavily advanced search, deduplicated by URL, at most 2 results per domain.
3. Extract full text of the top pages (truncated).
4. Add code-index hits as `REPO-xx` sources.

Sources are treated as untrusted, citations are checked, and every run is stored in `research_run` for audit.
Requires `TAVILY_API_KEY`; without it research is skipped.
