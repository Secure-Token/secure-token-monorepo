# Secure-Token: Build Plan (open-source models only)

Secure-Token is an insurance layer between developers and AI coding agents: it meters every token, and when an output fails it evaluates the result, attributes fault, and refunds tokens from a Reserve Pool. This plan follows the System Design document (7 layers) and the "understandings" notes, using **only open-source models** — no ChatGPT, Claude or Gemini, and no per-token bills.

## Key decision: where the open-source models run

This app runs on a lightweight web host that cannot run models itself. Models will run on an **OpenAI-compatible open-source server you control**, which the gateway calls:

- **Ollama** (laptop / single GPU box) or **vLLM** (GPU server) — free, unlimited, your hardware.
- Models (configurable): Qwen2.5-Coder 7B/32B, DeepSeek-Coder-V2-Lite, Llama 3.1 8B, Mistral/Codestral-Mamba, Phi-3.5 (cheap judge / requirement rewriter).
- Optional free hosted fallback (OpenRouter `:free` models) for when your server is down.

Since there is no provider bill, "tokens" become Secure-Token's own unit: each developer gets a token wallet/quota, the gateway charges it from real counts the model server returns, and refunds credit it back. This is exactly the wallet + Reserve Pool model from the documents.

## Phases

Each phase is a separate build step you approve. Phase 1 is the current request (Task 1).

### Phase 1 — Gateway, Universal IDE Proxy, Token Metering (Layers 1-2)
- **Sign-in:** Google OAuth + email; organizations with owner/admin/member roles.
- **Virtual API keys:** per-developer `sk-st-...` keys for IDE plugins, CLIs, CI; shown once, stored hashed, revocable.
- **OpenAI-compatible proxy:** `/v1/chat/completions`, `/v1/completions`, `/v1/models` (plus Anthropic-style `/v1/messages` translated, so Claude-Code-style CLIs can point at open models). Works with Continue, Cline, Cursor (custom base URL), aider, OpenAI SDK.
- **Model registry + router:** admin registers model servers (Ollama/vLLM URL, models, context size, task tags). Router picks a model by task type, org allowlist and budget; falls back to another server if one is down; blocks disallowed models.
- **Policy filter:** block/redact prompts containing secrets (API keys, private keys, passwords) before they reach a model.
- **Rate limits & budgets:** requests/min per key/user/org; daily token budget per user/org; returns `429` with `Retry-After`.
- **Token metering:** input/output tokens from model responses, including the final streaming chunk; tokenizer estimate as fallback (flagged). Each record tied to user, session, request, model, latency, status. Live usage view.
- **Wallets (foundation):** each developer has a token wallet; requests debit it.
- **Immutable audit log:** append-only, each entry hash-chained to the previous; requests, routing decisions, policy blocks, admin actions; "Verify chain" button.
- **Console pages:** Keys, Models, Limits, Live Usage, Audit Log, Setup guide (copy-paste config for VS Code Continue, Cline, aider, curl).

### Phase 2 — Requirement Contract & Artifacts (Layers 1, 3)
- Small open model rewrites the prompt into a spec + testable acceptance criteria; developer reviews/edits/confirms in the web app before the main model runs.
- Confirmed criteria embedded in the system prompt; output stored as an artifact (text/diff/files) with a SHA-256 hash, linked to the token record.

### Phase 3 — Sandboxed Execution
- External self-hosted runner (Docker + gVisor, or Firecracker) — the web host cannot run sandboxes. Runner pulls jobs, applies the diff to a repo snapshot, builds/tests with CPU/memory/time limits and registry-only network, then reports back. E2B listed as a paid alternative only.

### Phase 4 — Multi-Signal Evaluation (Layer 4)
- Static analysis (ESLint/Ruff/Semgrep) on the changed lines only; tests (existing + criteria-derived); semantic judge (open model, run 3-5 times for confidence); delta check (latency/memory/errors before vs after).
- Q = 0.40 T + 0.30 R + 0.15 S + 0.15 D; build failure or critical security finding caps Q at 0.20; confidence < 0.60 goes to human review. Bands: pass >= 0.75, partial 0.45-0.75, fail < 0.45.

### Phase 5 — Claims, Ledger, Reserve Pool (Layers 5-6)
- Manual and auto claims (build fail, revert, repeated re-prompts) with evidence bundle.
- Fault attribution: model / prompt / environment (ours vs developer's) and the refund table from the document (full, proportional to 1 - Q, reject, re-run).
- Double-entry, append-only, hash-chained ledger; Reserve Pool balance; per-claim and monthly caps; fraud checks.
- Pool contribution rule from the notes: a configurable % of each optimized request's saved tokens goes to the pool.

### Phase 6 — Dashboard & Feedback Loop (Layer 7)
- Spend trends, claim outcomes with plain-language reasons, model quality over time, and a model performance matrix that feeds the router's "auto" model selection.
- Token-saving features from the notes: context/history compaction and caching to cut repeated history re-reads.

## Flow (Phase 1)

```text
IDE / CLI --(sk-st key)--> Secure-Token gateway /v1/*
  -> verify key, find user/org          [audit]
  -> secret filter, rate + budget check [audit if blocked]
  -> router picks open model + server   [audit: routing]
  -> forward to Ollama / vLLM (stream)
  <- stream back, read usage from final chunk
  -> save request + tokens, debit wallet [audit: completed]
```

## What I need from you (after approval)
- The URL of your Ollama or vLLM server (must be reachable from the internet, e.g. via a tunnel). Until then I'll build and test against a free hosted open model so everything is verifiable.

## Technical details
- Lovable Cloud: auth (Google + email), Postgres, realtime.
- Tables: `organizations`, `org_members`, `user_roles` + `has_role()`, `api_keys` (sha256, prefix, revoked_at), `model_servers` (base URL; server auth token kept as a secret), `models` (name, server, tags, context), `org_model_allowlist`, `rate_limits`, `rate_counters`, `daily_usage`, `sessions`, `requests` (token record; future FK for artifacts/claims), `wallets`, `audit_log` (append-only, BEFORE INSERT hash-chain trigger, UPDATE/DELETE revoked + blocked by trigger). All with GRANTs and org-scoped RLS.
- Proxy: TanStack server routes under `src/routes/api/public/v1/`, key verified in-handler, Zod validation, atomic Postgres functions for limits and wallet debits.
- Gateway modules: `src/lib/gateway/*.server.ts` — openai-compat client, anthropic<->openai translator, SSE usage tap (`stream_options.include_usage`), tokenizer fallback, router, secret filter, audit writer.
- Console: `createServerFn` with auth middleware, pages under `_authenticated/`.
- Tests: vitest for translator, SSE parsing, limit math, hash chain; end-to-end curl through the proxy.
