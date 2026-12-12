# ST v2.0 roadmap: feature specs, design and implementation plan

Status: draft for approval · 2026-12-10 · Branch: `feat/token-goal-roles-generation`

This document has three parts:
1. **Product specs:** what each feature does, for whom, and how we know it is done.
2. **Engineering design:** data model, dependencies, ordering, conflicts between features, and risks.
3. **Implementation plan:** files, steps, tests and commits for each work package.

Scope is the combined plan: Phases A–I. Old phases 1–5 are already shipped (commits 4d6c7a6 → ffa49b9) and are not
repeated here.

---

# Part 1: Product specs (product owner)

## Goals and success metrics
| Goal | Metric | Target |
|---|---|---|
| G1 Cheaper agent work | Provider tokens per passing benchmark case vs the naive baseline | ≤ 70% of baseline, pass rate ≥ baseline, on ≥ 2 models |
| G2 Safe multi-tenant use | Cross-project access attempts that succeed | 0 (enforced by the database, not just the app) |
| G3 Reliable runs | Tasks stuck > 10 min with no lease holder | 0. No events lost when the API restarts |
| G4 Team awareness | Review requests seen within 1 h (in-app or email) | ≥ 90% |
| G5 Trust and transparency | Every agent step can show what context it got and why | 100% of steps |

## Personas and roles (unchanged)
OWNER, ADMIN, REVIEWER, MEMBER and VIEWER (`authz.CAPABILITIES`), plus the provider portal user (Pool). New
capabilities are listed per feature. No existing capability is removed.

---

## F1 Token benchmark and ROI (Phases A, B, H2)
**Problem:** "fewer tokens" is the product's core promise, and it is unproven.
**Users:** OWNER and ADMIN (spend), VIEWER (reporting), sales (proof).

User stories:
- As an OWNER, I see how many tokens and how much money ST saved compared with a single-agent baseline, per project
  and per month.
- As a VIEWER, I export the ROI report as CSV (export exists; it gains the benchmark columns).
- As an engineer, I run `benchmark.py` and get a reproducible report.

Functional requirements:
1. 30 frozen cases (suite `core30`) covering the routing-matrix domains: backend bugfix, frontend, SQL, docs,
   security, data, design, research.
2. Three modes:
   - **baseline**: one agent, full repo text in the prompt, the same tools and checks
   - **st**: the current pipeline
   - **st_lean**: `ST_LEAN_EXECUTION=true`
3. Per case: pass/fail, fresh input tokens, cached input tokens, output tokens, cost, wall time, model.
4. Report: tokens per passing case, the reduction %, the pass-rate delta, and a 95% bootstrap confidence interval.
5. The UI page **Benchmarks** (`/benchmarks`) lists runs, compares two runs, and shows the per-layer token split
   (after F3).

Acceptance criteria:
- A run is reproducible: same suite version + model gives ±10% tokens.
- The report states "goal met" only if reduction ≥ 30% **and** pass rate ≥ baseline on every listed model.
- Results go to `docs/TOKEN_BENCHMARK.md`, and `STATUS.md` drops "unproven".

Out of scope: comparisons with competitors' products.

## F2 Memory and context efficiency (Phase C)
**Problem:** tasks resend unchanged memory and re-read raw files, and one memory write invalidates every task's
cache.
**Users:** indirect (cost, speed). ADMINs see the effect in F1 and F7.

Requirements:
1. **Scoped invalidation:** a memory or file change invalidates only cached packets that used that item.
2. **Memory digest:** a short (≤ 600 tokens) per-project summary of active facts and decisions, versioned.
3. **Delta reads:** an agent receives the digest plus only memory written after its last read (a watermark).
4. **Content summaries:** each unique file, module or doc section is summarised once (keyed by content hash) and
   reused across tasks and snapshots.
5. **Ranked recall:** `recall` returns the most relevant, most authoritative, recent entries, skips anything
   already in the packet, and returns ≤ 300 chars each with an "expand" id.
6. **Typed handoffs:** decision, files_changed, open_questions and evidence refs, capped at ~1k tokens.

Acceptance criteria:
- With three parallel tasks writing memory, no task loses its cache because of another task's write.
- The second task reading the same doc triggers 0 new summary computations.
- Benchmark tokens fall relative to F1's first measurement (reported, not assumed).

## F3 Prompt cache tiers (Phase D)
Requirements:
1. Every model prompt is built in a fixed layer order:
   - L0 system/persona/tools
   - L1 project rules digest
   - L2 requirement pack
   - L3 memory digest
   - L4 context packet
   - L5 delta tail
2. L0–L4 are byte-identical across steps of one task while their inputs are unchanged.
3. Provider prompt caching is turned on: Anthropic `cache_control`, OpenAI automatic prefix caching, Ollama
   `keep_alive`.
4. Usage records cached tokens and per-layer estimates for each call.
5. A rules edit by an ADMIN replaces L1 (one cache miss); it is never appended.

Acceptance criteria:
- Step 2 of a task on Anthropic or OpenAI reports cached tokens > 0.
- Prefix hash equality holds across steps in tests.
- The F1 report shows fresh and cost-weighted reduction separately.

## F4 Tenant isolation in the database (Phase E)
Requirements:
1. Row-level security on every Core table that has `project_id` or `org_id`.
2. The API sets the tenant for each request. Workers set it for each task.
3. Production refuses to start with `ST_ALLOW_UNSANDBOXED` or `ST_ALLOW_LOCAL_SERVICES` set.

Acceptance criteria:
- An automated sweep calls every project-scoped endpoint as a user of another project and gets 403 or 404. With RLS
  forced off at the database (a test-only switch), the DB-level tests fail, proving RLS does the enforcing.

## F5 Reliable events and workers (Phase F)
Requirements:
1. Business events (snapshot captured, review requested or decided, task failed or succeeded, budget threshold
   crossed, escalation changed) are written in the same transaction as the change, then delivered at least once.
2. A worker whose main loop hangs loses its lease within 2 × lease time, and another worker picks up the task.
3. A supervisor script restarts crashed workers with backoff.
4. Every caught exception either re-raises or marks the task or step FAILED with a reason. None are silent.

Acceptance criteria:
- Kill the API between commit and side effect: the event is still delivered after restart.
- Freeze a worker's main thread: the task is re-claimed by another worker within 2 minutes.

## F6 Notifications (Phase H1)
**Users:** all roles.
Requirements:
1. An in-app bell with an unread count and a list, plus mark-read and mark-all-read.
2. Email, with a per-user preference per event type: immediately, daily digest, or off.
3. Events and recipients:

   | Event | Recipients |
   |---|---|
   | review requested | REVIEWERs of the project |
   | review decided | the task requester |
   | task failed | the requester + ADMINs |
   | budget 80% / 100% | ADMINs + OWNER |
   | escalation opened or changed | the escalation's assignee chain (from 2bd0efa) |
   | claim decided | the claim filer |

4. Built on F5 events. The existing escalation inbox becomes one tab of the notification centre.

Acceptance criteria: each event above produces exactly one notification per recipient, even when the outbox
delivers twice (idempotent).

## F7 Cost estimate before running (Phase H3)
1. On plan approval, show the estimated tokens and cost range per step and in total, using the model chosen by
   routing and history from `usage`.
2. If the estimate exceeds the remaining project budget, approval needs an ADMIN.

Acceptance criteria: the estimate's median error is under 40% on the benchmark suite (measured, then improved).

## F8 URL inputs at intake (Phase H4)
1. A requirement can cite up to 5 URLs (http/https only).
2. Each is fetched server-side, with:
   - a timeout of 10 s
   - a size limit of 2 MB
   - text, HTML, markdown, JSON and PDF only
   - blocked private/link-local IPs (SSRF)
   - at most 3 redirects, each re-checked
3. The content is converted to text, passed through the existing upload safety checks, stored as a blob, and
   indexed like an upload.

Acceptance criteria: SSRF tests (127.0.0.1, 169.254.169.254, DNS rebinding to a private IP) are refused.

## F9 Context inspection page (Phase H5)
For any agent step, show the packet's items: source, version, tokens, rank score, why it was chosen, and the layer
(after F3). ADMIN and REVIEWER only (new capability `inspectContext`).

## F10 Policy form editor (Phase H6)
Replaces the raw JSON editor in the provider portal with a form generated from the policy JSON Schema in
`schemas/`. It validates as you type, previews the JSON diff, and saves a new policy version. Raw JSON stays
available under "Advanced".

## F11 Git host push and pull requests (Phase H7)
1. Per project, optionally connect GitHub or GitLab with a fine-grained token. Only OWNER or ADMIN can set it.
2. The token is encrypted at rest using existing `crypto_primitives` and is never shown again.
3. After an approved review, "Push & open PR" pushes the branch and opens a PR whose body contains the requirement,
   evidence summary and review decision.
4. Force push is never used. A conflict shows a clear error and leaves the local commit in place.

## F12 Data retention (Phase H8)
1. A per-org retention policy (default 365 days) for metadata, packets, blobs not referenced by a live snapshot,
   and Pool metadata (DEV-POOL-04).
2. A nightly job deletes expired data. A deleted project gets a tombstone so its IDs are never reused.

Acceptance criteria: a dry-run report lists what would be deleted. Audit events are kept for the legally required
period (configurable).

## F13 API v1 completion (Phase G)
All task and requirement operations are available under `/api/v1`. `/api` routes stay for one release with a
`Deprecation` header. The frontend uses only v1.

## Prioritisation (MoSCoW)
- **Must:** F1, F2, F3, F4, F5
- **Should:** F6, F7, F9, F13
- **Could:** F8, F10, F11, F12
- **Won't (this release):** SSO/OIDC, a multi-region deployment

---

# Part 2: Engineering design (senior engineer)

## 2.1 Dependency graph
```
A (commit WIP)
 └─ B  benchmark v1  ───────────────┐ measures
     └─ C  memory/context (F2) ─────┤
         └─ D  cache tiers (F3) ────┘
E  RLS (F4)          ← must land before any new tenant tables are added in H, or they need RLS added twice
F  outbox (F5)       ← required by F6 notifications and F7 budget events
G  route split + v1  ← before H, so new routes are written once in the new layout
H  features: F6←F, F7←(F3 usage), F9←(C, D), F11, F8, F10, F12←(E tombstones)
I  tests continuously; nightly live CI after B
```
**Critical path:** A → B → C → D. **Parallel track:** E → F → G. Both must be done before H.

## 2.2 Conflict and feasibility analysis
| # | Risk / conflict | Resolution |
|---|---|---|
| X1 | **C and D both change prompt assembly** (`context_service`, `worker`, `lean.py`) | One owner module: a new `prompt_builder.py` owns layer assembly. C produces the data (digest, deltas, summaries) and D only orders and caches it. C lands first. D's tests assert byte stability of what C produced. |
| X2 | **RLS (E) can break workers, migrations, the Pool and background jobs** that query across projects | Three DB roles: `st_app` (RLS enforced), `st_worker` (RLS enforced, tenant set per task), and `st_maint` (BYPASSRLS, used only by migrations, the retention job and the outbox dispatcher). `SET LOCAL app.project_id` goes in a session event hook in `database.py`, so a missed call fails closed (zero rows). |
| X3 | **Outbox (F) vs existing direct `mailer` calls** in escalations and invites | Move the calls into outbox handlers in F. Invites and password reset stay direct (the user is waiting), but are wrapped in "never raises" (already true). |
| X4 | **Route split (G) vs feature branches** touching `main.py` | Do G in one fast PR with no behaviour change, verified by a route-table diff test (same paths, methods and dependencies before and after). Freeze `main.py` edits while it is open. |
| X5 | **`/api` → `/api/v1` vs the Playwright E2E tests and the provider portal** | v1 is added alongside `/api`, not as a rename. The frontend switches in one commit, then E2E runs. Removing `/api` is out of scope. |
| X6 | **Benchmark comparability across C and D**: changing the suite mid-way invalidates comparisons | Freeze `core30` with a suite version in `benchmark_suite`. Any case change bumps the version, and comparisons only run within one version. |
| X7 | **Provider caching needs a minimum prefix length** (OpenAI ≥ 1024 tokens; Anthropic ≥ 1024/2048 by model) | Small local packets may never hit the cache. The report shows cache-hit rate, and the 30% goal is judged on cost-weighted tokens for cloud models and fresh tokens for Ollama. Both are stated in the report. |
| X8 | **Memory digest consolidation by a model** costs tokens, which could defeat the goal | Consolidation is deterministic first (group by `subject_key`, keep the newest ACTIVE entry, trim). A model is used only when there are more than 20 changed entries, and it is a local model. Those tokens are counted in the benchmark. |
| X9 | **Summaries (C4) from a model** cost tokens once per unique content; a large repo could be expensive | Summaries are lazy (made on first retrieval, never by a bulk pre-pass), the first level is deterministic (signature + docstring + top comments), and model summaries are made only for modules with ≥ 3 retrievals. |
| X10 | **Notifications (H1) fan-out duplicates** under at-least-once delivery | A unique key `(event_id, recipient_id, channel)` on `notification`; handlers are idempotent upserts. |
| X11 | **Git host tokens (F11) on Windows dev machines and in Docker** | The token is held only in the DB (encrypted) and passed to git through a `GIT_ASKPASS` helper environment for the single push, never written to `.git/config`. |
| X12 | **URL fetch (F8) inside the API process** can block or cause SSRF | Fetching runs in the worker as an `intake_fetch` task, not the API. It resolves DNS once and connects to that IP, and uses an IP allowlist check. |
| X13 | **Retention (F12) vs content-addressed blobs** shared across projects | Blobs are deduped *per project and data class* (TOKEN_STRATEGY §1), so deleting per project is safe. Mark-and-sweep: a blob is deleted only if no live snapshot, packet or artifact references it. |
| X14 | **RLS on `retrieval_cache`, `prompt_segment` and `content_summary`** if they are shared across projects | `prompt_segment` L0 rows are global (no tenant), with the table owned by `st_maint` and SELECT granted to everyone. All other new tables carry `project_id` and RLS. |
| X15 | **Migration ordering**: several phases add Alembic revisions on one branch | Strictly linear revisions, one per phase. CI checks `alembic heads` has exactly one head and runs up/down/up on a seeded database. |

## 2.3 Data model additions
All new tables have `id uuid pk`, `created_at`, and `project_id` (RLS) unless marked global.

| Table | Phase | Key columns | Notes |
|---|---|---|---|
| `memory_digest` | C | project_id, version, text, token_count, source_versions jsonb | unique(project_id, version) |
| `agent_run.memory_watermark` (column) | C | bigint memory seq | nullable; null = everything |
| `content_summary` | C | project_id, blob_sha256, level (file/module/section), text, token_count, method (det/model) | unique(project_id, blob_sha256, level) |
| `retrieval_cache.source_hash_set` | C | already exists; add a GIN index | needed for scoped invalidation |
| `project_rules_digest` | D | project_id, version, text, hash | rebuilt when rules change |
| `prompt_segment` | D | hash pk, layer, text, token_count, project_id nullable | L0 rows global |
| `usage_record` + columns | D | cached_input_tokens, layer_tokens jsonb | extends the existing usage table |
| `core_outbox` | F | id, project_id, event_type, payload jsonb, created_at, dispatched_at, attempts, last_error | index on (dispatched_at is null, created_at) |
| `notification` | H1 | recipient_id, event_id, channel, kind, payload, read_at | unique(event_id, recipient_id, channel) |
| `notification_pref` | H1 | user_id, kind, mode (instant/digest/off) | |
| `project_git_remote` | H7 | project_id, host, repo, token_ciphertext, created_by | one per project |
| `retention_policy`, `project_tombstone` | H8 | org_id, days; project_id, deleted_at | tombstone is never deleted |

## 2.4 Interfaces (contracts)
- `prompt_builder.build(run_ctx) -> Prompt(layers: list[Layer], cache_breakpoints: list[int])`.
  `providers.py` adapters translate the breakpoints: Anthropic → `cache_control`, OpenAI → none (automatic),
  Ollama → `keep_alive`.
- `outbox.emit(session, event_type, project_id, payload)` is called inside the business transaction. Handlers are
  registered with `@outbox.handler("review.requested")` and must be idempotent.
- `tenancy.bind(session, project_id | org_id)` is called by the request dependency and the worker claim. Using a
  session without a bound tenant raises in dev and returns zero rows in prod (RLS).
- `/api/v1` errors use RFC 7807 problem+json. List endpoints use cursor pagination.

## 2.5 Non-functional requirements
- Prompt build p95 < 150 ms (lookups, not rendering).
- RLS overhead under 10% on the five hottest queries, checked with `EXPLAIN ANALYZE` in a perf test.
- Outbox dispatch latency p95 < 5 s.
- Every feature behind a flag in `.env` (`ST_FEATURE_*`), off by default until its phase test passes, then on by
  default. Rollback means turning the flag off.

## 2.6 Rollout and rollback
- Every migration is reversible (down tested in CI).
- RLS ships with `ST_RLS_ENFORCE=false` → (shadow mode: log a would-deny) → `true` after a week with no
  would-denies.
- The benchmark gate before merging to `main` is unchanged.

---

# Part 3: Implementation plan (senior developer)

Conventions:
- One phase = one PR into the feature branch, with small commits inside it.
- Each PR includes code, tests, docs (`STATUS.md` + the relevant doc) and a migration if needed.
- Gate: `scripts/check.ps1` green, CI green, `alembic heads` = 1.

## Phase A: Commit the work in progress (0.5 day)
1. `git diff` review of the 13 modified files plus `lean.py`, `scripts/bench/`, `scripts/benchmark.py`,
   `tests/fixtures/shopkit/` and `test_lean.py`.
2. Commits:
   - `feat: lean execution (no-model discover/verify, compact review)`
   - `feat: benchmark runner and shopkit fixtures`
   - `fix: provider/usage accounting for cached tokens`
   - `docs: token strategy and capability results`
3. Fix the README's Alembic head if it is out of date.

## Phase B: Benchmark v1 (2 days + run time)
1. `scripts/benchmark.py`:
   - `--suite core30 --modes baseline,st,st_lean --models … --out docs/TOKEN_BENCHMARK.md`
   - each result is written to `benchmark_run` and `benchmark_result`
2. Freeze `core30`: seed the cases in `scripts/bench/core30.yaml` and load them into `benchmark_suite`/`case`
   with `version=1`.
3. Baseline mode: build one prompt with the whole fixture repo (truncated to the model's context window, and
   recorded when truncated), using the same tool loop and checks.
4. Report: tokens per passing case, reduction %, pass-rate delta and bootstrap CI (numpy, 1,000 resamples).
5. Tests:
   - a unit test for the report maths on synthetic results
   - a `test_lean.py` case asserting that lean mode has no lower pass rate on the stubbed suite
6. Run live, then commit the report.

## Phase C: Memory and context (4–5 days)
1. **Scoped invalidation:** rewrite `context_service.invalidate_cache(db, project_id, reason)` as
   `invalidate_for(db, project_id, changed_hashes: set[str])`, filtering with
   `RetrievalCache.source_hash_set.overlap(changed)` (add a GIN index in the migration). Update the callers in
   `agent_knowledge.remember` and the snapshot capture.
2. **Digest:** `memory_digest.py`, where `rebuild(db, project_id)` is deterministic and groups by `subject_key`.
   Trigger it from `remember` through a debounce (rebuild after 5 writes or at task end).
3. **Watermark:** set `AgentRun.memory_watermark` when a packet is built. `delta_entries(project_id, watermark)`.
4. **Summaries:** `content_summary.py`, where `get_or_create(blob_sha, level)` is deterministic first. The model
   path is behind a flag and the retrieval-count threshold. Packets use summaries first in `context_service`
   ranking.
5. **Recall:** in `agent_knowledge.recall`, replace `ILIKE` with `ts_rank(to_tsvector…) + similarity()` (pg_trgm,
   enabled in the migration) × authority × recency decay. Exclude item hashes already in the packet.
6. **Handoffs:** a `HandoffV2` Pydantic model in `agents.py`, accepting the old format for in-flight runs.
7. Migration `c…_memory_digest_summaries`.
8. Tests: `test_context_scoped_invalidation.py` (three parallel tasks), `test_content_summary_reuse.py`,
   `test_recall_ranking.py`, plus extended `test_context_retrieval.py`.
9. Re-run the benchmark and append the results.

## Phase D: Cache tiers (3–4 days)
1. New `src/st_app/prompt_builder.py` with layers L0–L5. Each layer is rendered once, hashed and stored in
   `prompt_segment`.
2. `worker.py` and `lean.py` call `prompt_builder.build()` instead of building strings inline (remove the
   duplication).
3. `providers.py`:
   - Anthropic adapter adds `cache_control: {"type":"ephemeral"}` at the breakpoints
   - OpenAI reads `usage.prompt_tokens_details.cached_tokens`
   - Ollama passes `keep_alive: "10m"`
4. `usage.py` stores `cached_input_tokens` and `layer_tokens`.
5. `project_rules_digest` is built from the project charter. An ADMIN edit bumps the version.
6. Tests: `test_prompt_builder.py` (byte stability, L1 swap, delta only in L5), provider adapter unit tests with
   recorded responses, and a live check in `capability_run.py`.
7. Re-run the benchmark. If the goal is met, request the merge gate.

## Phase E: RLS (3 days)
1. Migration: create the roles `st_app`/`st_worker`/`st_maint`, then
   `ALTER TABLE … ENABLE ROW LEVEL SECURITY; CREATE POLICY tenant ON … USING (project_id = current_setting('app.project_id')::uuid)`
   for every Core table. Generate the table list from the SQLAlchemy metadata (columns `project_id`/`org_id`) with
   a test asserting none are missed.
2. `database.py`: an `after_begin` event runs `SET LOCAL app.project_id`/`app.org_id` from a contextvar set by
   `tenancy.bind`.
3. Wire it into the FastAPI dependency (project-scoped routers) and the worker claim.
4. `ST_RLS_ENFORCE` shadow mode: a policy plus a logging trigger in dev only. In prod, use a feature flag that
   switches the app role.
5. `tests/integration/test_core_rls.py`: generate the endpoint list from `app.routes` with a `{project_id}` path
   param, then call each as a user of another project. Add a DB-level test that queries as `st_app` without a
   tenant and gets 0 rows.
6. `deployment.py` guard covers `ST_ALLOW_LOCAL_SERVICES`, with a test in `test_deployment_guard.py`.

## Phase F: Outbox and workers (3 days)
1. `outbox.py`: `emit`, a `@handler` registry, and `dispatch_once(db, batch=50)` using `FOR UPDATE SKIP LOCKED`
   with exponential retry and a dead letter after 10 attempts.
2. Emit from: snapshot capture, `review.request/decide`, task state transitions (`harness.py`), budget checks,
   escalation transitions.
3. The worker loop calls `dispatch_once` every cycle. Add a `--dispatcher-only` mode.
4. Heartbeat: the lease thread records `last_main_progress`, a timestamp updated by the main loop. It stops
   renewing if that is older than `ST_MAX_STALL_S` (default 120 s).
5. Error-handling audit: grep the 14 `except Exception` blocks and fix each to log with `exc_info` and mark FAILED
   or re-raise. Add a ruff rule (`BLE001`) with explicit `# noqa` and a reason where a broad catch is intended.
6. `scripts/run_workers.ps1`: N workers, restart with backoff, logs to `logs/worker-N.log`.
7. Tests:
   - `test_outbox.py`: atomicity, so a rollback emits nothing, plus at-least-once delivery and idempotency
   - `test_worker_stall.py`: freeze the main loop and check the lease expires and the task is re-claimed

## Phase G: Structure and API v1 (3 days)
1. Snapshot the route table with a test: `[(path, methods, endpoint_name)]` from `app.routes`, saved to
   `tests/fixtures/routes_before.json`.
2. Move `main.py` routes into `task_routes.py`, `requirement_routes.py`, `project_routes.py` and others. `main.py`
   keeps only the app factory, middleware and router includes. The route-table test must pass unchanged.
3. Add `/api/v1` routers that reuse the same service functions. `/api` stays, with a `Deprecation` header
   middleware.
4. Frontend: `src/frontend/api.ts` base path moves to `/api/v1`. Update `api.test.ts`, then run Playwright.
5. Move the remaining TSX helpers into `*.utils.ts` with vitest tests.

## Phase H: Features (about 2 weeks; each item is its own PR)
- **H1 Notifications:**
  - `notification_models.py`, `notifications.py` (outbox handlers to rows to email via `mailer.py`), and
    `notification_routes.py` (list, mark-read, prefs)
  - frontend bell component in `components/`, a page under `pages/Notifications.tsx`, and the escalation inbox
    reused as a tab
  - a daily digest job in the worker
- **H2 Benchmarks page:** `quality_routes.py` `GET /api/v1/benchmarks`, `/benchmarks/{id}` and `/compare?a&b`;
  `pages/Benchmarks.tsx` with a table and per-layer bars.
- **H3 Cost estimate:** `estimate.py` uses the planner step count × median tokens per step class from
  `usage_record` × model price (`provider_catalog.py`). Shown at plan approval, with an ADMIN gate when over budget.
- **H4 URL inputs:** `intake_fetch.py` in the worker, with an SSRF guard (`ipaddress` checks after DNS resolve,
  connect to the resolved IP), a content-type allowlist, and PDF to text. It reuses the upload safety pipeline.
  Tests use a local test server plus the SSRF cases.
- **H5 Context page:** `GET /api/v1/steps/{id}/context` returns the packet manifest and layers; `pages/Context.tsx`.
  New capability `inspectContext` in `authz.py` and `rbac.ts`; extend the role-matrix tests.
- **H6 Policy editor:** a JSON-Schema form (`@rjsf/core`, or a small in-house renderer if bundle size matters) in
  `src/frontend/provider/`, with a diff preview and a save that creates a new policy version.
- **H7 Git remote:** `project_git_remote` model, routes and an encrypted token; in `git_ops.push_and_open_pr()`,
  push through `GIT_ASKPASS`, then the PR is opened through the GitHub/GitLab REST API (httpx). Tests run against a
  local bare repo plus a mocked REST API.
- **H8 Retention:** `retention.py`, a nightly worker job using the `st_maint` role, with dry-run and mark-and-sweep
  for blobs and tombstones. Tests cover the dry-run listing and the sweep, ensuring referenced blobs are kept.

## Phase I: Test gaps (runs alongside the other phases; finish after H)
- `.github/workflows/nightly.yml`: live `capability_run.py --scenario all` and `--scenario routing` with one cheap
  model. Secrets come from repo settings.
- `tests/concurrency/`: two-worker claim, lease expiry during an edit, two reviewers deciding at once, the rate
  limiter under a burst (threads against the real Postgres).
- `tests/adversarial/`: traversal, symlinks (marked Linux-only in CI), a 5 MB diff, binary files, prompt-injection
  fixtures (the assertion is that tools refuse or the grant blocks, not model behaviour).
- `tests/integration/test_failure_injection.py`: DB disconnect (terminate the backend), Docker unavailable
  (patched), disk full (patched `OSError(ENOSPC)`), git conflict.
- Seeded migration up/down/up in CI.
- CI: the Playwright job is required on `main`.

## Estimated effort and sequence
| Phase | Effort | Can run alongside |
|---|---|---|
| A | 0.5 d | — |
| B | 2 d + run | E |
| C | 5 d | E, F |
| D | 4 d | F, G |
| E | 3 d | B, C |
| F | 3 d | C, D |
| G | 3 d | D |
| H | ~10 d | I |
| I | ~4 d spread | all |

Total is about 6–7 weeks for one developer, or about 4 weeks with two (critical-path track A–D, platform track
E–G).

## Definition of done (every phase)
- Code + tests + docs + migration (if any) in one PR.
- `scripts/check.ps1` and CI are green, `alembic heads` = 1, and the down migration is tested.
- `docs/STATUS.md` updated, with the feature flag documented in `docs/CONFIGURATION.md`.
- No new broad `except` without a reason, and no new endpoint without an RLS test entry.
