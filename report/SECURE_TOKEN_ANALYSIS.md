# Secure-Token integration analysis

## 1. Executive summary

The two source repositories cover complementary portions of Secure-Token. `project_a` is the Python/FastAPI workspace in `secure-token/`. It owns requirement review, repository snapshots, the execution harness, task-quality evidence and an independent simulated Pool. `project_b` is the TypeScript/TanStack workspace in `securetoken/`. It owns the IDE-facing gateway, virtual keys, protocol translation, request accounting and exact-context team response reuse. These names are inferred from the two local checkouts because the supplied paths `/project_a/` and `/project_b/` do not exist. The analysis pins A to `1c7f0767c74db91cf6f598319bb371400d96f296` and B to `36edc4dd75b714e72202b51817ee82cc668b83c5`.

The unified system should preserve the gateway protocol, the workflow and evidence model, and the Pool's separation of duties. The major new work is a single idempotent double-entry ledger, claim-triggered four-signal evaluation, session-aware cost hysteresis, a versioned reproducible snapshot pair and tenant-filtered Qdrant retrieval. Wallet debits and settlements currently use different semantics in the two repositories. The Rust implementation should map both histories to canonical IDs and balances with an explicit reconciliation step.

**Scope of verification.** Status below comes from source, checked-in tests, migrations and documented historical runs. Existing test suites, hosted endpoints and model servers were not run against live services for this report. No running service or configuration change was necessary to inspect the design.

### Source register

| Key | Source | Used for |
| --- | --- | --- |
| N | [Understandings of the solution](https://docs.google.com/document/d/1-fZJX_yCGB08Olt0Ll4_t_Bou9sJLRE7NraVoYvUJIY/edit) | Agent token accounting, savings and funding hypotheses, baseline/post workflow, performance matrix |
| O | [Secure Token overview](https://docs.google.com/document/d/1hgJq-fZGzrLGpFyrUOgVDHiwBt0aMcvZPFE72doqiAE/edit) | Problem, objectives, three service groups and comparable-workload delta analysis |
| S | [System Design Module](https://docs.google.com/document/d/1CITPAwQpwDZGOmWfOY13zkHvMpc3BK-HUqe2k5LmtDM/edit) | Seven layers, evaluation, claim decision table, ledger, ratios and metrics |
| R | `Secure-Token Project Report Phase-1.docx`, §§1.4, 2.3–2.4, 3–5 | REVA R1–R8 and historical implementation evidence |
| RD | [Secure token Report](https://docs.google.com/document/d/1fbdGqUri5NHdZsu2u4Hem-wv5KoFAOY9ggkx3uGJcP8/edit), §§1.4, 2.4, 3.4, 5.2 | Alternate R1–R8 numbering and proposed Phase-2 scope. Several test results are placeholders. |
| DG | `Secure-Token-Developer-Guide (1).pdf`, pp. 4–19 | Gateway contract, legacy storage model, security boundaries and roadmap |
| LG | `Secure-Token-Open-Source-LLM-Setup-Guide (1).pdf`, pp. 1–13 | Ollama/vLLM, alias registration, private model ingress, IDE setup and Team Memory behavior |
| E | `evaluation.pdf`, p. 1 | Evidence vault, on-claim diagnosis, failure classes, eligibility and settlement flow |
| A1 | `architecture.docx` | Platform components, seven architecture groupings including persistent storage, reusable answers and settlement capacity |
| H | `ST_Insurance_Pool_Database_Schema_Handoff_v1.1.docx`, §§1, 4–9, 12 | Logical schema and integrity rules for usage, evidence, pricing, claims, pool and settlement |
| F | `mermaid diagram (1).png` | Pre-execution signature, evidence trigger, A/B/C eligibility, same-model credits, retry and appeal |
| P | User's attached Rust project brief | Workspace, infrastructure, RAG, test and deployment requirements |

`System design and Arch. Design.docx` contains a single empty paragraph and has no embedded figures or linked design content. The connected System Design Module and the separately supplied architecture and evaluation diagrams provide the design evidence. Commands and workflow directions embedded in reference files describe those systems. The chat request controls the work and its phase boundary.

## 2. Problem, value proposition and objectives

Coding agents consume input, output and sometimes reasoning tokens across repeated planning, tool and retrieval steps. Costs grow when agents resend context, switch models, or retry a failed change. Metering alone cannot determine which spends resulted from a covered failure. Secure-Token captures the developer's intent as approved, testable criteria, records what the agent used, and returns internal credits for eligible failures using reproducible evidence and a capped reserve. It should reduce wasted context through reuse and economical routing while preserving developer control over changes, claims and rollback.

| Objective | Required evidence |
| --- | --- |
| Capture intent and gather context before execution | Signed contract version, criteria, origin and authorized context references |
| Meter and constrain cost | Per-call usage basis, per-key/user/org limits, rate and budget decisions, invoice reconciliation where applicable |
| Diagnose covered failures and halt further loss | Claim-triggered evaluation, independent evidence, technical cause, confidence, pause and authorized resume |
| Credit eligible usage and support safe rollback | Reproducible pricing, capped and auditable balanced postings, explicit rollback authorization and branch checks |
| Secure code, keys and team records | Tenant-scoped queries, private artifact references, redaction before persistence and embeddings, isolated execution and local model option |
| Improve trust and ROI | Spend, reuse, validation and claim metrics, a task/model performance matrix and baseline-vs-optimized benchmarks |

The original concept notes' 50% savings and high-accuracy targets, and the overview's 60% review-time and 90% regression-capture targets, are hypotheses to measure. The worked example contributes 150 tokens out of 250 estimated saved. It leaves the funding rate, evidence for counterfactual savings and scope open.

## 3. Complete workflow

1. A developer starts a task in the web app, IDE or CLI. The platform classifies intent, gathers only accessible context and drafts explicit requirements and acceptance criteria. The developer edits and signs the immutable version. The signature binds identity, version and hash before covered execution. A plain compatibility request can use the gateway without task coverage. Record contract, project and task IDs on covered calls.
2. Capture the PRE snapshot from the base commit before applying agent changes. Record a versioned workload definition, baseline build/test outcomes, redacted logs, environment and dependency digests, CPU, memory and latency. Save source and evidence hashes and mark missing measurements as unknown. Keep failure in the baseline distinct from a new regression. For a new repository, record that the baseline is absent or empty with a reason.
3. At the gateway validate OAuth or scoped virtual key, resolve tenant membership, apply request limits, redact, and resolve an eligible exact reuse hit. It still counts as a request, with zero upstream tokens and a separate reuse event. On a miss, use authorized project context, apply wallet and budget reservations, and select a registered open-weight model by explicit alias or task/quality/cost policy. Record fallbacks and switch decisions. Forward the compatible request and relay streaming events while collecting usage. Record each attempt and finalize accounting exactly once.
4. Persist generated output and execution evidence as content-addressed artifacts. Apply changes in an isolated branch and capture POST under the same image, commands, fixtures, workload and measurement settings. Produce a delta report with changed files, new regressions, log signatures and resource shifts. Lightweight criteria checks and evidence capture can occur here. Deep insurance diagnosis starts with a claim.
5. A satisfied developer accepts the output. Record acceptance, update the changed-file index after accepted output or a merge, and close the normal workflow. An unsatisfied developer files a claim, or a configured low-cost trigger creates a claim record. Preserve its evidence and validate signer, owner, contract version, claim window, duplicate history, usage and coverage limits before scheduling evaluation. Incomplete evidence goes to a request-for-information or manual review state.
6. Run evidence-backed tests, changed-line static analysis, repeated judge runs and delta comparison. Compute the versioned Q-score and confidence. Attribute cause independently using clear criteria, baseline, post state, tool results and incident evidence. Confirm affected calls and eligible measured usage. Route low confidence, ambiguous attribution or incomplete evidence to a reviewer. Pause further model spend on the affected thread for confirmed model/prompt fault until the developer authorizes continuation. Rollback uses a separately authorized, reviewed revert of the proposed change.
7. Apply fault, severity and policy, then calculate per-call input/output credits with historical pricing. Determine eligibility before capacity. Check per-claim and monthly limits and solvency, then settle the approved amount atomically with one ledger writer, an idempotency key and an audit event. A rejected or blocked claim gets its reason. Deliver status, calculated amounts and appeal deadline, record a reasoned appeal outcome, and use compensating postings for adjustments.
8. Publish balances, spend, reserve health, claim outcomes, failure patterns and quality trends in the dashboard. Feed model/task outcomes into routing, prompt-fault findings into requirement templates and reviewed labels into evaluator calibration. Invalidate responses linked to confirmed failures.

### Quality and reimbursement rules

`Q = 0.40T + 0.30R + 0.15S + 0.15D`. T is tests and criteria coverage, R is repeated semantic judge agreement with criteria, S is normalized new static findings, and D measures baseline regression. Build failure or a critical security finding caps Q at `0.20`. Pass is `Q ≥ 0.75`, partial failure is `0.45 ≤ Q < 0.75`, and failure is `Q < 0.45`. Confidence `< 0.60`, missing material evidence or inconclusive cause routes to review. Quality and causality are distinct evidence. Below, all automated outcomes require validated eligibility and an unambiguous decision row.

| Established cause | Band | Proposed disposition |
| --- | --- | --- |
| Model | Fail | Full covered usage, subject to policy caps |
| Model | Partial failure | Covered usage scaled by `1 − Q`, subject to policy caps |
| Prompt or incomplete/changed requirement | Any | Reject with affected criteria and a suggested requirement revision |
| Secure-Token infrastructure | Fail or partial failure | Full covered usage and a free rerun under the coverage policy |
| Developer environment or pre-existing defect | Any | Reject with baseline or dependency evidence |
| Criteria passed | Pass | Reject with evidence. Confirmed infrastructure fault plus a passing score requires review because S lists overlapping rows. |
| Mixed, unknown, or low confidence | Any | Hold for review and evidence reconstruction |

The claim diagram uses A for eligible, B for conditional/manual and C for ineligible. Each eligible line records model version, token category, affected usage, factor, pricing version and final credits. Historical pricing converts the same-model credits into the reserve's accounting unit. A partial award and an atomic posting of that award are compatible. Reserve-limited partial settlement requires explicit policy because the references disagree about insufficient funds.

## 4. Object inventory

`A/` and `B/` below reference the pinned repositories. **Present** means source exists for the stated responsibility. **Partial** signals a documented difference or incomplete coverage. **Missing** means no corresponding implementation was found in either checkout. **Test only** and **retired** denote intentional lifecycle states. `A/app/` abbreviates `secure-token/src/st_app/`. `B/lib/`, `B/routes/` and `B/sql/` abbreviate `securetoken/src/lib/`, `securetoken/src/routes/` and `securetoken/drizzle/migrations/`.

| Name | Type | Responsibility | Source doc | Source code path | Status |
| --- | --- | --- | --- | --- | --- |
| User layer | Layer | IDE, CLI and web experience, review, claim and track | O, S, DG | B/routes/; A/src/frontend/ | Partial, IDE setup and web exist, unified CLI absent |
| API and Gateway | Layer | Authentication, normalization, policies, routing and metering | O, S, DG | B/lib/gateway/; A/app/gateway.py | Partial, independent surfaces |
| AI Execution | Layer | Compose prompts, call model, capture output, isolate changes | S, A1, LG | A/app/gateway.py, sandbox.py, worker.py; B/lib/gateway/core.server.ts | Partial |
| Evaluation | Layer | Reproducible quality and diagnosis | S, E | A/app/evaluation.py, quality.py | Partial |
| Claim and Reimbursement | Layer | Validate, investigate, decide and issue credits | S, E, F, H | A/app/core_pool.py, pool/ | Partial, provider simulation rules differ |
| Ledger and Reserve | Layer | Post and reconcile usage, liability and credits | S, H, F | A/app/pool/service.py; B/sql/0000_migration.sql | Partial |
| Observability and Analytics | Layer | Spend, risk, reliability, performance and feedback | S, A1 | A/app/metrics.py, telemetry_routes.py, quality.py; B/routes/_authenticated/dashboard.tsx | Partial |
| Developer, organization admin, reviewer | Actors | Submit work, configure tenancy, adjudicate assigned claims | S, RD, H, P | A/app/authz.py, pool/auth.py; B/lib/console.functions.ts | Present in distinct role schemes |
| Organization, UserAccount, Membership, Invitation | Entities | Tenant identity and authorized membership | S, H, DG | A/app/identity_models.py; B/sql/0000, 0002 | Present |
| OAuth, session, MFA, step-up and RBAC | Services | Human identity, scoped roles and sensitive actions | S, DG, P | B/src/integrations/supabase/; A/app/identity.py, authz.py | Partial, identity systems differ |
| ApiKey | Entity | Revocable developer key, store SHA-256 digest | R, S, DG | B/lib/console.functions.ts; B/sql/0000 | Present |
| Auth, policy filter and protocol adapters | Components | Authenticate, redact, translate OpenAI/Anthropic, return SSE/errors | S, DG, LG | B/lib/gateway/core.server.ts, translate.ts | Present for existing supported formats |
| ModelServer, Model, registry and allowlist | Entities/services | Store upstream URL, aliases, secret ref, capabilities and eligibility | R, S, DG | B/sql/0000, 0001; A/app/telemetry_models.py, model_roster.py | Present, incompatible schemas |
| Request, Session, ModelInteraction, ModelCall | Entities | Track requests, attempts, contract, routing, usage and outcome | H, R, DG | B/sql/0000; A/app/telemetry_models.py, models.py | Partial, lacks one end-to-end lineage |
| RateLimit, DailyUsage and budget reservation | Entities/services | Shared admission control and UTC counters | S, DG, P | B/sql/0000; A/app/rate_limit.py | Partial, Redis and atomic admission/reservation missing |
| Token metering and measurement status | Service | Exact provider counts, estimated fallback, zero and unknown | S, H, LG | B/lib/gateway/translate.ts; A/app/usage.py | Partial, null/estimate handling differs |
| Daily reconciliation | Job | Compare request totals with applicable invoices or internal usage | S, RD, H | B/sql/0000; A/app/usage.py | Missing scheduled reconciliation |
| Task classifier, fallback and model probe | Components | Select candidates, check upstream IDs and fail over safely | N, R, LG | A/app/intent.py, routing.py, model_quota.py; B/lib/gateway/core.server.ts, console.functions.ts | Present, different policies |
| Cost-aware hysteresis | Algorithm | Switch only for sufficient net gain, quality and dwell | R, RD, P | A/app/routing.py; B/lib/gateway/core.server.ts | Missing stateful rule |
| Requirement, Contract, AcceptanceCriterion, Task, version and signature | Entities | Freeze intent and signed evidence before covered execution | O, S, H, F | A/app/spec_service.py, review.py, models.py; A/contracts/ | Partial, cryptographic contract binding and gateway link missing |
| Requirement analysis and artifacts | Services | Draft criteria, answer clarifications, classify intent, generate approved documents | N, O, DG | A/app/spec_service.py, repo_analysis.py, intent.py, generation.py, artifacts.py | Present in A |
| Plan, PlanTask, Agent, AgentRun, TaskGrant, ToolOperation, Handoff, ReviewDecision | Entities | Decompose, execute and review project changes with bounded permissions | N, O, A1 | A/app/planner.py, harness_models.py, review_models.py, worker.py | Present in A |
| Baseline runner, post runner and Sandbox | Services | Compare the same workload under constrained execution | O, S, E, P | A/app/sandbox.py, snapshots.py, worker.py; A/sandbox/Dockerfile | Partial, separate runner and workload parity absent |
| Snapshot, ChangeManifest and DeltaReport | Entities | Versioned PRE/POST state, regressions, logs and performance | N, O, S, E, P | A/app/snapshots.py, review.py, evaluation.py | Partial, resource measurements and paired workload schema absent |
| Artifact, EvidenceArtifact, EvidenceManifest and artifact registry | Entities/services | Opaque references, hashes, provenance, redacted evidence, preservation and access audit | S, E, H | A/app/artifacts.py, context_models.py, core_pool.py | Partial, S3-backed vault and full lifecycle absent |
| Static, execution, semantic and delta evaluators | Components | Measure new findings, tests, requirements and behavioral change | S, E, DG | A/app/evaluation.py, quality.py, sandbox.py | Partial, test and advisory paths exist, coordinated four-signal runs absent |
| Q-score, confidence, hard gates and TestResult | Algorithms/evidence | Score four independent signals, cap on failure, escalate weak evidence | S, E, P | A/app/quality.py, evaluation.py; A/app/pool/rules.py | Partial, alternate rubrics and gates only |
| Fault Attribution, EvaluationRun, EvaluationDimensionResult | Algorithm/entities | Preserve versioned findings, coverage, evidence and independently supported cause | O, S, E, H | A/app/quality.py, quality_models.py, evaluation.py | Partial, taxonomy and metrics differ |
| Claim, ClaimInteraction, Investigation, Finding, FindingEvidence | Entities | Tie claimant and confirmed cause to affected calls and artifacts | H, E, F | A/app/core_pool_models.py, pool/models.py, claim_engine.py | Partial, provider model and retired Core differ |
| Claim triggers and validation | Service | Manual/automatic filing, evidence, window, duplicates and ownership | S, E, F | A/app/core_pool.py, pool/rules.py, pool/service.py | Partial, active manual path and eligibility gates exist |
| Risk and fraud monitoring | Component | Flag anomalous claims, vague criteria and repeat or fabricated evidence | S, H | A/app/pool/rules.py, pool/service.py | Partial, gates and replay checks exist, behavioral risk monitoring absent |
| Policy, PolicyVersion, PricingSchedule and PricingRate | Entities | Version coverage, limits, historical rates and conversion bases | S, H, F | A/app/policy_registry.py, pool/models.py, pool/rules.py | Partial, preserve active Pool versioning and migrate rules |
| Decision, Calculation and CalculationLine | Entities/rules | Determine eligible usage, severity, cap-adjusted credit and requested/approved/settled amounts | S, E, H, F | A/app/pool/rules.py, pool/models.py, pool/service.py | Partial, prototype decision and unit differ |
| Review, Appeal and notification/callback | Services | Assigned review, reasoned decisions, credits/status and time-bounded appeal | S, F, H | A/app/pool/routes.py, pool/service.py, notifications.py, core_pool.py | Present in simulated Pool |
| Wallet and ReservePool | Entities | Tenant ledger balances and available monthly capacity | N, S, H, F | B/sql/0000; A/app/pool/models.py, pool/service.py | Partial, separate token and simulated amount balances |
| LedgerEntry, LedgerTransaction and settlement | Entities/service | Post balanced immutable entries on reserve and wallet atomically | S, H, F, P | A/app/pool/service.py, pool/models.py; B/sql/0000 | Partial, unified balanced journal missing |
| AuditEntry, chain verifier and WORM export | Entities/services | Hash-chained events, verify chain, signed export to object storage | S, H, R | B/sql/0000; A/app/pool/models.py | Partial, global audit chain in B, export missing |
| Solvency ratio | Metric/algorithm | Available reserve divided by expected next-30-day payouts, threshold `1.5` | S, P | A/app/pool/rules.py | Missing documented ratio, existing transaction-to-reserve ratio differs |
| Team, Project, roles and access scope | Entities | Tenant/project boundaries and data classes | S, DG, LG, P | B/sql/0002–0004; A/app/identity_models.py, context_models.py | Present, tenant/ID maps required |
| Memory, ResponseMemory, Conversation, Turn, ExecutionRecord | Entities | Versioned shared knowledge and redacted capture of requests and submitted results | N, LG, P | B/lib/memory/; B/sql/0002–0004; A/app/context_models.py | Partial, capture path separated from durable evidence and RAG |
| Exact-context reuse | Algorithm | Match canonical request and scoped fresh context, zero upstream tokens | R, LG, P | B/lib/memory/session.ts, session.server.ts, resolve.ts | Partial, validation promotion and commit-aware freshness missing |
| EmbeddingProvider | Interface | Version embeddings and choose local or remote backend | E, RD, P | No matching module | Missing |
| `team_context`, `code_chunks`, `snapshots`, `model_registry` | Qdrant collections | Scope context, Tree-sitter symbols, delta summaries and model profiles with provenance | P | A/app/code_index.py, context_service.py, routing.py provide source concepts | Missing vector collections and dense indexing |
| Incremental indexing, hybrid retrieval and rerank | Algorithms | Reindex changed files, tombstone stale revisions, combine lexical/dense and rerank | N, O, P | A/app/code_index.py, context_service.py | Partial, lexical/versioned retrieval exists |
| Performance matrix and feedback | Algorithms/data | Quality by model/task, route preference, template feedback, reviewed calibration and cache invalidation | N, S, A1 | A/app/routing.py, quality.py, feedback_models.py; B/sql/0002 | Partial |
| Spend, reuse, success, latency and errors | Metrics | Per-user/team/model/task usage, cache savings, request success and gateway overhead | N, O, S, DG | A/app/metrics.py, usage.py; B/routes/_authenticated/dashboard.tsx | Partial, no verified isolated p95 overhead |
| Claim rate, upheld rate, refund share, fault mix, evaluation cost, quality trend | Metrics | Outcomes, adjudication cost and trends over time | S, E | A/app/quality.py, pool/service.py; A/src/frontend/pages/InsurancePage.tsx | Partial |
| Gateway console, workflow console and provider portal | Interfaces | Keys, models, usage, audit, team space, evidence, governance, settlements | S, DG, A1 | A/src/frontend/; B/routes/_authenticated/ | Present in separate applications |
| Registered open-weight model hosts | External service | Ollama/vLLM OpenAI-compatible upstreams, per-server secret and model aliases | R, DG, LG | B/lib/gateway/core.server.ts; A/app/providers.py | Present adapters, live availability unverified |
| Git, repository CI and dependency registries | External services | Clone and pin repository, branch changes, run equivalent workloads, obtain pinned dependencies | O, S | A/app/git_ops.py, sandbox.py; A/.github/workflows/ci.yml | Partial for external integrations |
| PostgreSQL | Infrastructure | Authoritative tenant, evidence metadata, pricing, ledger and audit data | S, H, P | A/migrations/versions/; B/sql/ | Present through Alembic and Supabase SQL, SQLx pending |
| Redis, Redis Streams and durable outbox | Infrastructure | Shared limits and durable delivery of evaluation, snapshot and embedding jobs | S, P | A/app/outbox.py, worker.py; B/sql/0000 | Partial, existing Postgres jobs and rate counters |
| S3, Qdrant, OTLP and sandbox runtime | Infrastructure | Private artifacts and audit export, search projections, tracing, isolated execution | O, S, P | A/app/sandbox.py, metrics.py, context_service.py | Partial, Docker sandbox exists. Rust integrations pending. |
| Optional vendors and tools in references | Alternatives | Proxy products, SaaS judges, SonarQube, k6/Loki, package mirrors, Firecracker/gVisor/E2B and cloud hosting | O, S, LG | A/sandbox/Dockerfile; A/app/research.py | Planned or optional references, no mandatory vendor dependency |
| Email, research, notifications and report generation | Services | Invitation and security mail, optional web research, workflow updates and exports | O, A1; A repository docs | A/app/mailer.py, research.py, outbox.py, notifications.py, reports.py | Present, live credentials/provider availability unverified |
| Built-in echo, demo pool, legacy insurance | Reference behavior | Test responders, safe simulation and historical records | R, DG; A repository docs | B/lib/gateway/core.server.ts; A/app/core_pool.py, claim_engine.py | Test only for echo/demo, legacy claim writes retired |

### Schema handoff constraints

Use UUIDs for business identities, UTC timestamps for lifecycle ordering, nonnegative integer counters for usage, and exact decimal arithmetic for rate schedules and liabilities. Retain independently reported reasoning and cached-input categories without counting them again in inclusive totals. Persist the call role and retry lineage as well as raw provider usage provenance. An eligible calculation references the historical schedule and uniquely identifies each call and token category. Findings have controlled scope, cause, severity and confirmation state. Preserve the many-to-many finding/evidence links and maintain separate raw, approved and settled amounts. Use immutable versions for contracts, pricing, evaluation settings and policy. Record evidence preservation state and retain its hash even after payload removal under an approved policy. Derive dashboard reporting from transactional data. (H §§1, 4–9, 12.)

## 5. Source repository analysis

### project_a — Python workflow and simulated Pool

```text
secure-token/
  src/st_app/          FastAPI, SQLAlchemy domain services, worker, pool/
  src/frontend/       React/Vite workflow, governance and provider portal
  migrations/versions/ Alembic SQL schema revisions and RLS migrations
  contracts/ schemas/ JSON task, requirement and evaluation schemas
  tests/ e2e/          pytest unit/integration/load and Playwright journeys
  scripts/ docs/      Windows/POSIX setup, seed, checks, benchmarks and guides
  sandbox/            Container image for repository commands
  Dockerfile docker-compose.yml .github/workflows/ci.yml
```

Python 3.11+, FastAPI, Pydantic, SQLAlchemy, psycopg, Alembic, HTTPX, cryptography and a React/TypeScript frontend. PostgreSQL is the authoritative store, with provider-domain RLS and application-level Core authorization. The Alembic head is `e8a2c4f6b913`. `docs/API_REFERENCE.md` catalogs route families. [`pyproject.toml`](../secure-token/pyproject.toml) · [`PROJECT_STRUCTURE.md`](../secure-token/docs/PROJECT_STRUCTURE.md) · [`API_REFERENCE.md`](../secure-token/docs/API_REFERENCE.md)

| Area | Public interface and data | Implementation evidence |
| --- | --- | --- |
| Identity and project | `/api/v1/auth/*`, `/me`, `/projects`, project users and invitations; identities, sessions, access grants, MFA and roles | Auth and membership integration tests, browser role journeys and signup/bootstrap tooling |
| Workspace and contracts | `/api/tasks`, `/tasks/{id}/analyze-review`, requirement version approval routes, task/chat threads and file uploads | Intent classification, R0/R1/R2, version approval, clarification, docs and requirement artifacts. URL intake and clarification ranking are incomplete. |
| Harness and Git | `/api/v1/tasks/{id}/plans`, agent activity SSE, review decisions, tool registry and project services | Deterministic planning templates, agent role selection, grants, leases and cancellation, protected tool access, branch commits and review. Project-local host services remain dev-only. |
| Evidence, context and quality | `/api/tasks/{id}/snapshot`, `/snapshots/post`, `/evaluations`; `/api/v1` memory, index, artifacts, retrieval, review and benchmark routes | Idempotent snapshot roots, hash- and sequence-bound review, incremental lexical index, evidence-first checks and advisory judge. Full performance delta and the specified Q-score are missing. |
| Model and usage | `/api/routing/decide`, `/api/v1/model-registry`, project and task usage, calls and route decisions | Internal gateway, specialist roster, hard gates and weighted ranking, cooldown/failover, provider-reported token metadata. Per-process quotas and no public drop-in IDE bridge. |
| Claims and Pool | Core `/api/v1/projects/{id}/pool-*`, signed `/core/v1/pool-callbacks/claim-status`, provider `/api/provider/v1/*` | Preview and consent, Ed25519 evidence, isolated simulated Pool, owner/claimant roles, reviewer actions, policy, reserve cycles, idempotency, retention, callbacks and appeals. Legacy claim mutation routes return 410. |
| Delivery and operations | Health, readiness, dashboard, reports, inbox and notification API | Postgres outbox and workers, Docker Compose, sandbox Dockerfile, web and provider portals, lint/type/unit/migration/browser CI. Production runner isolation and complete Core RLS remain open. |

Core configuration uses `.env.example` and `ST_*` environment settings for database, security, providers, time budgets, mail, sandbox and optional services. Source tests include `test_gateway.py`, `test_snapshots.py`, `test_evaluation.py`, `test_pool_e2e.py`, `test_pool_rls.py`, `test_migrations.py`, `test_worker_concurrency.py` and `test_concurrent_users.py`. The repository reports 423 integration, 248 unit, 97 frontend and 20 browser tests passing, including a 50-user load run. It records the token-saving benchmark as unproven and uses stubs for most automated upstream tests. [`CONFIGURATION.md`](../secure-token/docs/CONFIGURATION.md) · [`STATUS.md`](../secure-token/docs/STATUS.md) · [`TOKEN_BENCHMARK.md`](../secure-token/docs/TOKEN_BENCHMARK.md)

### project_b — TypeScript IDE gateway and Team Memory

```text
securetoken/
  src/routes/api/public/v1/  Public gateway and team-memory endpoints
  src/routes/_authenticated/ Tenant console routes
  src/lib/gateway/           I/O pipeline, protocol normalization and SSE
  src/lib/memory/            Exact reuse, fingerprints and capture
  src/integrations/supabase/ Authentication, generated clients and types
  drizzle/migrations/        PostgreSQL tables, RPCs, triggers and RLS
  supabase/ tests/db/         Platform configuration and rolled-back SQL tests
  package.json bun.lock       Build/test/lint scripts and pinned dependencies
  vite.config.ts .lovable/    TanStack/edge configuration and design history
```

TypeScript, React, TanStack Start, Vite, Zod, Supabase Auth/PostgreSQL/Realtime, Drizzle SQL, Tailwind and Vitest. OAuth and email identify users in the console. Virtual API keys identify public gateway callers. The edge entry point and Supabase service client are server-side. `MODEL_KEY_*` names route to configured upstream secrets. Key values are shown at creation and hashed for persistence. The workspace includes a platform `.env`, which was excluded from the analysis and should be excluded from integration commits. [`package.json`](../securetoken/package.json) · [`AGENTS.md`](../securetoken/AGENTS.md) · [`roadmap.md`](../securetoken/roadmap.md)

| Area | Public interface and data | Implementation evidence |
| --- | --- | --- |
| Inference | `POST /api/public/v1/chat/completions`, `/completions`, `/messages`; `GET /models`; OPTIONS | OpenAI chat/legacy and Anthropic shape translation with streaming. Key validation, redaction, per-scope RPM and budget checks, candidate resolution, fallback and request finalization. Built-in echo is a test path. |
| Accounting and audit | Usage/limits/audit console, `hit_rate`, `finalize_request`, `verify_audit_chain` | Atomic SQL counter and usage debit function, chained event append, audit verification. Existing finalization lacks retry deduplication and preflight budget reads are separate from debit. |
| Teams and memory | `GET/POST /api/public/v1/team-memory`, configured capture/reuse headers, Teams, Response Memory and Team Memory pages | Organization and scoped team/project records, invitation and role rules, response reuse/claims, redacted conversation and submitted execution capture. Capture records results without running commands. |
| Settings and adoption | `/auth`, `/dashboard`, `/keys`, `/models`, `/limits`, `/audit`, `/setup`, `/teams`, `/response-memory`, `/team-memory` | Live usage console, server/alias registration and `/models` probe, audit verification, IDE examples and team administration. |
| Tests and deployment | Vitest, SQL suites, hosted Lovable/Supabase | `translate.test.ts`, `resolve.test.ts`, `session.test.ts`, `app-routing.test.tsx`, `tests/db/{teams,team-memory}.sql`. Roadmap records SQL suite blocked by role assumptions in its sandbox. No standalone container/cloud deployment verified. |

The base schema includes organizations, memberships, keys, servers, aliases, requests, user/org wallets, daily usage, rate counters and audit records. Later SQL adds invitations, team/project records, response memory, memory claims and events, conversations, turns and execution evidence. Memory claims concern response validation and reuse. The Rust reimbursement service must represent insurance claims separately. Requirements, runner, evaluation, insurance and reserves are roadmap entries in B. R documents seven historical live gateway tests and one approximately 102-second boundary run against a stated 100-second target. Treat that time as a missed or inconclusive target despite the recorded pass. [`0000_migration.sql`](../securetoken/drizzle/migrations/0000_migration.sql) · [`0002_teams_and_response_memory.sql`](../securetoken/drizzle/migrations/0002_teams_and_response_memory.sql) · [`0003_team_memory_sessions.sql`](../securetoken/drizzle/migrations/0003_team_memory_sessions.sql) · [`0004_gateway_execution_capture.sql`](../securetoken/drizzle/migrations/0004_gateway_execution_capture.sql)

## 6. Requirement traceability

The local REVA report R supplies the primary identifiers. RD uses a different set of identifiers. The table records both where the scopes intersect.

| R | Requirement | RD | Existing evidence | Status and Rust destination |
| --- | --- | --- | --- | --- |
| R1 | Revocable SHA-256 virtual keys, protected upstream credentials | R1, R3 | B `console.functions.ts`, `core.server.ts`, `0000_migration.sql` | Present in B. `st-auth`, `st-gateway`, `st-limits` |
| R2 | OpenAI and Anthropic compatible inference and streaming | R1 | B public routes, `translate.ts`, translation tests | Present for supported shapes. `st-gateway` |
| R3 | Registered open-source model alias/auto selection with fallback | R5 | B registry and candidate loader, A routing and specialist failover | Partial against hysteresis. `st-router` |
| R4 | Input/output metering, wallet debit, RPM and daily budgets | R2, R3 | B gateway/SQL RPCs, A usage and rate limits | Partial, idempotent balanced postings, shared reservations and conditional daily reconciliation pending. `st-metering`, `st-limits`, `st-ledger` |
| R5 | Append-only hash-chained audit with verification | R4 | B audit SQL and console, A provider audit | Present in B, scoped future chain and WORM export pending. `st-ledger` |
| R6 | Validated team answer reused for identical context | Team Memory work in §§3, 5 | B memory RPCs, gateway read, fingerprints and Vitest | Partial, verified promotion and commit freshness pending. `st-memory`, `st-gateway` |
| R7 | Claim-driven snapshots/tests, Q-score, attribution and capped refund | R6, R7 | A snapshots, quality, evaluation and simulated Pool | Partial, canonical policy, Q-score and postings pending. `st-snapshot`, `st-sandbox`, `st-eval`, `st-claims`, `st-ledger` |
| R8 | Open-source models, low added latency, tunnel budget | R8 and model-supply decision | B open model gateway, R historical timing, A artifacts | Partial, reproducibility contract and proxy-overhead benchmark pending. `st-gateway`, `st-router`, `st-snapshot`, `st-analytics` |

| Product objective | Existing evidence | Gap and Rust destination |
| --- | --- | --- |
| Capture and sharpen intent | A `spec_service.py`, `review.py` | Sign and bind each covered call. `st-requirements` |
| Gather authorized context | A `context_service.py`, `code_index.py`; B Team Memory | Dense/keyword retrieval, scoped filtering and provenance. `st-memory` |
| Keep insurance evaluation dormant until a claim | A `core_pool.py`, `evaluation.py`; B independent metering | Separate acceptance check from claim job and respect auto-trigger policy. `st-claims`, `st-worker`, `st-eval` |
| Diagnose weak prompt, model and environment independently | A `quality.py`, `pool/rules.py` | Use reproducible cause evidence and independent confidence. `st-eval` |
| Prevent continued loss | A `cancellation.py`, `worker.py`; B rate/budget checks | Persist claim-linked pause and authorized resume. `st-gateway`, `st-claims`, `st-limits` |
| Reclaim proportionate credits | A `pool/service.py`; B wallet | Version eligibility, amount, policy and single-writer postings. `st-claims`, `st-ledger` |
| Revoke unsafe work safely | A `git_ops.py`, `review.py`, `snapshots.py` | Wire proposal, approval and revert with base/head checks. `st-snapshot`, `st-cli` |
| Secure project data and work locally | A sandbox and local routing; B RLS/redaction | Isolated runner, scopes and local embedding backends. `st-auth`, `st-sandbox`, `st-memory` |
| Measure trust and ROI | A usage, quality, benchmark and feedback; B dashboard | Add cross-layer metrics and paired performance/reuse benchmarks. `st-analytics` |
| Explain funding and protection limits | A simulated reserve cycles/policies; N, O, S funding proposals | Version initial deposit/contributions and validate simulations. `st-ledger` |

## 7. Conflicts, risks and open questions

| Conflict or risk | Resolution or decision needed |
| --- | --- |
| B relays compatible OpenAI/Anthropic formats to open models. A supports free and central providers, including proprietary services. S names commercial providers. | Preserve both wire formats and the provider adapter boundary. Enforce the explicit open-weight upstream policy in R, RD, DG and LG. Disabled legacy provider history remains readable. A `central` model may be an approved open-weight shared host. |
| The overview and claim diagram require user-triggered investigation. S and DG allow automatic claims. | Use manual submission by default. Collect cheap failure signals as draft candidates. Allow automatic submission only for explicit tenant policy and verified signals. The full evaluator always requires a claim ID. |
| B's session and team-project fingerprints differ from A's project/context packet cache. | Keep response reuse and context retrieval distinct. Include tenant/team/project, context and approved contract hashes, generation controls and commit/freshness in a versioned identity. Preserve code whitespace and only reuse accepted complete eligible responses. Cached responses never add model call spend. |
| A has application-level Core membership checks and provider RLS, B has Supabase RLS and service-role RPCs. | Map issuer/subject into one user, share IDs across gateway and workspace, and require tenant checks in Postgres, worker operations, Qdrant filters and artifact access. Keep provider permissions separately scoped. Verify exact reuse, vector retrieval and ledger isolation across tenants. |
| A has multiple project/task/call entities and two historical claim systems. B's `response_claims` are reuse claims and its requests carry model metadata directly. | Use typed IDs, a canonical request-to-attempt relationship and immutable source ID crosswalks. Preserve legacy claim records and the active provider workflow. Keep reuse events and reimbursement claims as separate records. |
| B's `finalize_request` can debit twice if invoked twice for the same request. Capacity reads occur before finalization. H requires atomic, idempotent postings and unknown usage semantics. | Let Redis enforce shared admission, and reserve/release authoritative budget and wallet capacity through transactional ledger operations. Unique idempotency keys and conditional state transitions guarantee single finalization. Distinguish provider-reported, estimated, measured zero, unknown and cache reuse. Reconcile ambiguous attempts separately. |
| B's `verify_audit_chain()` iterates a global chain. A has separate audit domains. DG prose calls verification organization-scoped. | Preserve and verify legacy checksums before import. Create tenant-scoped append-only chains with a service-owned sequence/head and explicitly versioned canonical serialization. Export signed checkpoints to private object storage. |
| A rates models by weighted task scores, B by tags and explicit priority. Neither models context reload as hysteresis. | Use hard gates first, then candidate ranking by current quality/latency/availability and cost. Track model/session state and switch only when expected savings subtracting context reload exceed H, candidate quality meets the floor and dwell has elapsed. Retry only before an irreversible response fragment. |
| A's criterion verdict and Pool evidence score differ from S's Q-score. N's `> 0.7` heuristic uses opposite semantics to Q. | Keep workflow, insurance evidence completeness and Q-score as distinct outputs. Use S for claim Q-score. Cite evidence, preserve the existing hard acceptance gate and keep judge output advisory on mandatory evidence. |
| F and E allow partial results under policy. A's active Pool forbids reserve-driven partial settlement. S recommends partial payment when reserve solvency is below `1.5`. | Compute award first, then payment capacity. Once chosen, atomically post the approved amount. Use versioned partial funding only when explicitly applicable. Hold for review if reserve policy is unspecified. Publish approved vs settled values separately. |
| B debits internal tokens, A's Pool uses simulated monetary values and historical rate cards. | Keep token quantities and reserve denomination distinct. Price eligible input/output lines at the original rate and round deterministically. Post balanced entries separately per denomination, linking subledgers to one transaction and preserving exact model version. Keep simulation credit separate from provider billing. |
| A executes Docker commands and optionally starts local services. O and P specify isolated workers and reproducible workload comparison. | Use an external, authenticated job runner with per-workspace isolation, fixed CPU/memory/time limits, default-deny egress and no production secrets. Port supported checks and Git workflows. Preserve local-development operation behind the same authorized controls. |
| RD suggests pgvector and cross-team sharing. P requires Qdrant and strict team isolation. | Build Qdrant projections from Postgres outbox events. Require org/team/project/scope payload filters on every query. Keep model registry Postgres authoritative. Use Tree-sitter languages in P, changed-file indexing and versioned tombstones. |
| R mentions a 100-second edge constraint and reports 102 seconds. Timing mixes gateway and upstream. | Measure TTFT, total response time, timeout rate and p95 added gateway overhead with a loopback stub and streamed/non-streamed tests. Validate the end-to-end budget on the chosen hosting route as a separate deployment check. |

Open decisions are claim window and eligible retry scope, organization vs shared pool funding, how to measure counterfactual savings for contributions, pricing/rounding, low-solvency policy, appeals and evidence retention, definition of a passing infrastructure-incident claim, source of labelled calibration cases, acceptable automatic triggers, human review availability, and how to forecast 30-day payout when historical data is sparse. Collect explicit policy inputs before assigning any default that would move value or delete evidence. Unresolved publication and deployment details include the Rust workspace path collision, identity migration, named ingress, and provider-specific usage behavior. Approval is an authenticated contract action, with its signature representation to be finalized against the diagram and compatibility requirements.

## 8. Target diagrams

### System architecture

```mermaid
flowchart TB
    U[Web console, IDE and CLI] --> G[API and gateway]
    G --> X[Execution and evidence capture]
    X --> C[Claim intake and validation]
    C --> E[Evaluation and fault attribution]
    E --> D[Reimbursement and human review]
    D --> L[Ledger and reserve]
    G --> M[Team context and response reuse]
    M --> V[(Qdrant projections)]
    X --> S[(Protected artifact storage)]
    E --> S
    G --> P[(PostgreSQL)]
    L --> P
    G --> R[(Redis counters and Streams)]
    E --> R
    X --> O[Registered open-weight model hosts]
    X --> B[Isolated sandbox worker]
    G --> A[Observability, analytics and feedback]
    E --> A
    L --> A
    A --> G
    A --> U
```

### Request and claim lifecycle

```mermaid
flowchart TD
    Start([Developer submits task]) --> Draft[Sharpen requirement and gather context]
    Draft --> Sign{Approved contract signed?}
    Sign -->|No| Draft
    Sign -->|Yes| Pre[Capture baseline and workload recipe]
    Pre --> Gateway[Authenticate, redact and enforce limits]
    Gateway --> Cache{Eligible exact reuse?}
    Cache -->|Yes| Reuse[Record zero upstream tokens]
    Cache -->|No| Route[Select model, stream result and meter attempts]
    Reuse --> Post[Capture output, change and matched post snapshot]
    Route --> Post
    Post --> Accept{Developer accepts?}
    Accept -->|Yes| Index[Record acceptance, index changed files]
    Accept -->|No| Filed{Claim submitted or authorized trigger?}
    Filed -->|No| Complete([Close normal execution])
    Index --> Complete
    Filed -->|Yes| Evidence[Preserve and validate contract, usage and evidence]
    Evidence --> Score[Evaluate tests, static, semantic and delta signals]
    Score --> Fault{Eligibility and fault established?}
    Fault -->|Needs evidence| Review[Manual review and evidence reconstruction]
    Review --> Fault
    Fault -->|Eligible| Check[Price affected token categories and check caps and reserve]
    Check --> Writes[Atomically settle or hold for policy review]
    Fault -->|Ineligible| Reject[Record rejection and explanation]
    Writes --> Notice[Publish outcome and offer time-bounded appeal]
    Reject --> Notice
    Notice --> Dash([Dashboard and routing feedback])
```

### Claim sequence

```mermaid
sequenceDiagram
    actor Dev as Developer
    participant API as Claims API
    participant Store as Evidence and usage stores
    participant Worker as Evaluation worker
    participant Reviewer as Assigned reviewer
    participant Journal as Ledger service
    Dev->>API: Submit claim against signed contract version
    API->>Store: Preserve evidence and check ownership and billed usage
    API->>Worker: Enqueue validated claim
    Worker->>Store: Read PRE, POST, execution and pinned pricing references
    Worker->>Worker: Reproduce tests and delta, score signals, attribute cause
    Worker-->>API: Report with Q, confidence and evidence
    alt Evidence missing or low confidence
        API->>Reviewer: Request review with reason
        Reviewer-->>API: Resolve evidence and record decision
    end
    alt Eligible and funded
        API->>Journal: Settle approved credits using idempotency key
        Journal->>Store: Commit balanced entries, reserve and audit event
        Journal-->>API: Return settlement ID and amounts
    else Ineligible or reserve limited
        API->>Store: Record rejection or settlement hold
    end
    API-->>Dev: Notify outcome, reasoning and appeal window
```

### Domain entities

```mermaid
erDiagram
    ORGANIZATION ||--o{ TEAM : contains
    ORGANIZATION ||--o{ MEMBERSHIP : grants
    USER_ACCOUNT ||--o{ MEMBERSHIP : holds
    USER_ACCOUNT ||--o{ API_KEY : owns
    TEAM ||--o{ PROJECT : contains
    PROJECT ||--o{ CONTRACT : approves
    PROJECT ||--o{ MEMORY : stores
    CONTRACT ||--o{ REQUEST : governs
    API_KEY ||--o{ REQUEST : authenticates
    REQUEST ||--o{ MODEL_CALL : incurs
    MODEL_SERVER ||--o{ MODEL : registers
    MODEL ||--o{ MODEL_CALL : executes
    MODEL_CALL ||--o{ ARTIFACT : produces
    REQUEST ||--o{ SNAPSHOT : captures
    REQUEST ||--o{ CLAIM_INTERACTION : covered_by
    CLAIM ||--|{ CLAIM_INTERACTION : links
    CLAIM ||--o{ EVALUATION_RUN : investigates
    CLAIM ||--o{ CALCULATION : calculates
    CALCULATION ||--|{ CALCULATION_LINE : contains
    MODEL_CALL ||--o{ CALCULATION_LINE : prices
    CLAIM o|--o{ LEDGER_TRANSACTION : settles
    LEDGER_TRANSACTION ||--|{ LEDGER_ENTRY : posts
    WALLET o|--o{ LEDGER_ENTRY : receives
    RESERVE_POOL o|--o{ LEDGER_ENTRY : funds
    ORGANIZATION ||--o{ AUDIT_ENTRY : records
```

### Data flow level 0

```mermaid
flowchart LR
    U[Developer and IDE] -->|Task, context, claim or appeal| ST((Secure-Token))
    ST -->|Stream, usage, evidence and credits| U
    A[Organization admin] -->|Membership, model and funding policy| ST
    ST -->|Spend, audit and reserve health| A
    ST -->|Model input and correlation ID| M[Open-weight model server]
    M -->|Model output and token usage| ST
    ST <-->|Pinned repository and run evidence| G[Git and isolated runner]
    ST <-->|Assigned evidence and reasoned verdict| V[Reviewer]
```

### Data flow level 1

```mermaid
flowchart LR
    U[Developer or IDE] --> P1((Authenticate, redact and limit))
    P1 <-->|Identity and admission| S1[(Keys, tenant roles and Redis)]
    P1 --> P2((Sharpen, route and meter))
    P2 <-->|Model call| M[Registered model server]
    P2 --> S2[(Contracts, models, requests and usage)]
    P2 --> P3((Capture snapshots and memory))
    P3 --> S3[(Artifact vault and vector projections)]
    U -->|Claim| P4((Verify and evaluate))
    S2 --> P4
    S3 --> P4
    P4 <-->|Review evidence and verdict| H[Reviewer]
    P4 --> S4[(Claims, decisions, pricing and evidence)]
    S4 --> P5((Settle and publish outcome))
    P5 <-->|Atomic postings| S5[(Wallet, reserve and audit)]
    P5 -->|Status and appeal window| U
    P5 --> P6((Aggregate outcomes and feedback))
    P6 -->|Model/task quality| P2
```

## 9. Merge plan and verification gates

| Workstream | Reuse | Port or build in Rust | Retire or limit |
| --- | --- | --- | --- |
| Public API and auth | B route contracts, protocol/error fixtures, console key lifecycle and SQL tenancy invariants | `st-gateway`, `st-auth`, `st-limits`, `st-metering` on Axum/Tower and reqwest, with streaming accounting and IP/tenant policy | Supabase edge handlers and A's separate internal egress accounting as independent production paths |
| Routing, spend and analytics | A eligibility, quota/failover and outcome fixtures; B model alias and metering behavior | `st-router`, `st-analytics`, daily reconciliation, hysteresis and OTLP | Hardcoded test routing and proprietary upstream routes in the open-weight product profile |
| Workflows, snapshots, evidence | A request schemas, project workflows, plans, checks, artifact contracts, sandbox configuration and fixtures | `st-requirements`, `st-snapshot`, `st-sandbox`, `st-eval`, `st-worker` with versioned evidence and matched workload | Retain historical rules in fixtures or migration adapters where conflicting with approved contract behavior |
| Claims and settlement | A consent, signatures, appeals, replay, retention and provider isolation patterns, H logical schema | `st-claims`, `st-ledger`, service-owned transactional posting, canonical claim state machine and double-entry migrations | Disable retired Core writes and reject production echo/demo identities |
| Context and team memory | B reuse eligibility and capture tests, A incremental lexical index and provenance | `st-memory` with local Ollama and remote embedding trait, Qdrant collections, Tree-sitter, changed-file event processing and exact cache | Replace model-independent reuse unless explicitly compatible with eligibility and contract semantics |
| Interfaces and deployment | Reuse permitted React behavior and workflows, OpenAPI contract and migration/testing fixtures | `st-api`, `st-cli`, dashboard, per-service container images, Compose, Kubernetes, Terraform skeleton and image CI | Standalone legacy app servers after cutover and reconciliation |

Phase 3 should use a new, isolated Rust workspace staging path so that the current `secure-token/` checkout remains intact. The requested destination already contains the Python Git repository. Resolve the final placement with a preserved legacy checkout or a separately rooted Rust deliverable before replacing that path. Migrate by exporting only approved test fixtures or authorized data, creating a stable source ID map, checking historical ledger sums, validating visibility policies, and cutting over the public gateway after parity tests. Redis Streams can carry evaluation, snapshot and embedding jobs from a PostgreSQL outbox using lease, retry and consumer deduplication. Postgres owns request and ledger state, S3 holds protected content-addressed payloads, and Qdrant is a rebuildable projection.

The implementation exit checks are protocol compatibility for SSE and error codes, revoked keys and tenant isolation across stores, concurrency/retry invariants for budget and ledger, contract-version and snapshot parity checks, claim evidence and solvency decision tables, exact-cache invalidation, one request-to-credit integration journey, and a reproducible overhead benchmark. Run SQLx checked-query validation, `cargo fmt`, strict Clippy, tests and builds with Postgres, Redis and Qdrant testcontainers. Run Compose smoke checks and validate Kubernetes and Terraform files without deploying. The Phase 4 README and Done/Partial/Stub traceability report should reflect the executed checks and actual functionality.
