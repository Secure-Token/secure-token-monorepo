# Project structure

```
.
├── src/
│   ├── st_app/              Backend (FastAPI)
│   │   ├── pool/            Simulated insurance provider (separate trust domain)
│   │   └── …                see table below
│   └── frontend/            React web app
│       ├── pages/           One file per console page
│       ├── components/      Shared components (AuthGate, Sidebar, CopilotStream, WorkflowPanel, PoolClaimPanel…)
│       ├── provider/        Provider portal (/provider)
│       ├── ui/              Console building blocks (PageHeader, StatCard, Section…)
│       ├── rbac.ts          Role → console, navigation and capabilities
│       └── api.ts           HTTP client (CSRF, step-up retry)
├── migrations/versions/     Alembic revisions (schema authority)
├── tests/                   unit/ and integration/ (pytest, real PostgreSQL)
├── e2e/                     Playwright browser journeys
├── scripts/                 start, check, seed, reset, capability run
├── schemas/                 JSON schemas for structured model output
├── contracts/               JSON task contract
├── st-specs/                The 17 original design specifications (local only, git-ignored)
├── docs/                    This documentation
├── docker-compose.yml       postgres, api, worker, pool-outbox
├── sandbox/Dockerfile       image for sandboxed commands (ST_SANDBOX_IMAGE)
└── Dockerfile
```

## Backend modules (`src/st_app/`)

| Area | Module | Responsibility |
|---|---|---|
| App | `main.py` | FastAPI app, task/requirement/document/snapshot routes, router wiring |
| | `database.py`, `dotenv.py`, `migration_ddl.py` | DB engine and sessions, `.env` loading, idempotent DDL for migrations |
| Identity | `identity.py`, `identity_routes.py`, `identity_models.py`, `authz.py`, `crypto_primitives.py`, `mailer.py`, `bootstrap.py` | Accounts, sessions, MFA, invitations, roles, grants, middleware, crypto, email, first-user CLI |
| Intake | `intent.py`, `conversation.py`, `spec_service.py`, `research.py`, `repo_analysis.py`, `services.py`, `core_llm.py` | Chat vs task, intent classification, specs, research, repository analysis, requirement rules |
| Snapshots and review | `snapshots.py`, `snapshot_routes.py`, `review.py`, `review_routes.py`, `review_models.py` | PRE/POST life cycle, hash-bound decisions |
| Artifacts | `artifacts.py`, `artifact_routes.py`, `artifact_models.py` | Selective document generation |
| Context | `context_service.py`, `context_routes.py`, `context_models.py`, `code_index.py` | Blobs, index, memory, context packets |
| Harness and agents | `planner.py`, `harness.py`, `harness_routes.py`, `harness_models.py`, `agents.py`, `agent_catalog.py`, `agent_knowledge.py`, `worker.py`, `tools.py`, `sandbox.py`, `git_ops.py` | Planning, queue and state machine, agent runtime, tools, sandbox, Git commits |
| Models | `gateway.py`, `routing.py`, `model_roster.py`, `model_quota.py`, `providers.py`, `provider_catalog.py`, `core_llm.py`, `usage.py`, `telemetry_routes.py`, `telemetry_models.py`, `metrics.py` | Model access, specialist roster and free-tier quotas, routing, usage, KPIs |
| Events | `outbox.py`, `notifications.py`, `notification_models.py`, `mailer.py` | Transactional outbox, in-app notifications, email |
| Quality | `evaluation.py`, `quality.py`, `quality_routes.py`, `quality_models.py` | Evaluation, diagnosis, corrections, benchmarks |
| Pool bridge | `core_pool.py`, `core_pool_models.py` | Consent, signed exports, claim preview, callbacks |
| Pool | `pool/auth.py`, `pool/db.py`, `pool/models.py`, `pool/routes.py`, `pool/rules.py`, `pool/service.py`, `pool/workers.py`, `pool/fixtures.py` | Provider identity, RLS sessions, rules engine, services, workers |
| Dev | `dev_db.py` | Throwaway schemas for browser journeys and capability runs |
| API models | `schemas.py`, `review_service.py` | Pydantic request/response models; model-drafted requirement review used by `analyze-review` |
| Legacy | `claim_engine.py`, `policy_registry.py` | Retired in-Core insurance engine, kept for read-only history and ledger reconciliation |

## Scripts

| Script | Purpose |
|---|---|
| `scripts/start.ps1 [-Seed]` | Start PostgreSQL, migrate, optionally seed demo users, verify, start the API |
| `scripts/seed_demo.py` | Idempotent demo users and provider tenant; writes `docs/USERS_INFO.md` |
| `scripts/reset_dev_db.ps1 -Confirm` | Drop and recreate the development database |
| `scripts/check.ps1` / `check.sh` | Full quality gate (ruff, mypy, pytest, tsc, eslint, vitest, build; Playwright with `ST_RUN_E2E=1`) |
| `scripts/check_providers.py [--ping]` | Which model keys work, the live model lists, and the best working model per task class |
| `scripts/run_workers.ps1 -Count N` | Run N workers and restart any that exit |
| `scripts/benchmark.py`, `scripts/bench/` | Token benchmark: 30 frozen cases, baseline vs ST vs ST+lean |
| `scripts/capability_run.py` | Live capability run against a real model; appends `docs/CAPABILITY_RESULTS.md` |
| `scripts/capability_run.py` | Live end-to-end run against a real model in a throwaway schema |
