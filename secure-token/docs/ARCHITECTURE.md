# Architecture

Secure Token is a **modular monolith**: one FastAPI application (the Core API), background worker processes, one
PostgreSQL database and a React web app. The simulated insurance provider (Pool) lives in the same codebase but is
a separate trust domain with its own API, sign-in and row-level-security-isolated tables.

## Components

```mermaid
flowchart LR
  subgraph Browser
    UI[React web app<br/>:5173  Core consoles]
    PP[Provider portal<br/>/provider]
  end
  subgraph Server
    API[Core API - FastAPI :8000<br/>authz middleware, routes]
    W[Harness worker(s)<br/>python -m src.st_app.worker]
    PW[Pool workers<br/>outbox / settle / retention]
    GW[Gateway<br/>routing, retries, metering]
    SB[Sandbox<br/>Docker --network=none]
  end
  DB[(PostgreSQL 16<br/>Core tables + Pool tables with RLS)]
  FS[(Local disk<br/>.st_repositories .st_workspaces<br/>.st_blobs .st_keys .st_mail)]
  LLM[Ollama local model]
  CLOUD[Anthropic / OpenAI / Mistral]
  TAV[Tavily web research]
  SMTP[SMTP server]

  UI -->|/api, /api/v1 cookies + CSRF| API
  PP -->|/api/provider/v1| API
  API --> DB
  W --> DB
  PW --> DB
  API --> GW
  W --> GW
  GW --> LLM
  GW -->|PUBLIC / PROJECT_SHARED data only| CLOUD
  API --> TAV
  W --> SB
  W --> FS
  API --> FS
  API --> SMTP
  PW -->|signed callbacks| API
```

## Processes

| Process | Command | Responsibility |
|---|---|---|
| Core API | `uvicorn src.st_app.main:app` (via `scripts/start.ps1`) | Every HTTP request: auth, validation, writes, enqueuing. Never runs agent work inside a request. |
| Harness worker | `python -m src.st_app.worker --worker-id w1` | Loop: recover expired leases, claim one READY plan task (`SELECT … SKIP LOCKED`), run it, verify it. Run several for parallelism. |
| Pool outbox worker | `python -m src.st_app.pool.workers outbox --loop` | Delivers signed claim-status callbacks to Core with retry/backoff. |
| Pool settle worker | `python -m src.st_app.pool.workers settle --loop` | Settles approved claims against the reserve. |
| Pool retention | `python -m src.st_app.pool.workers retention` | Purges evidence payloads 90 days after closure. |
| Web app | `npm run dev` (Vite) | React UI; proxies `/api` to the Core API. |

## Backend layers

| Layer | Modules (in `src/st_app/`) | Notes |
|---|---|---|
| HTTP | `main.py`, `*_routes.py`, `pool/routes.py` | Thin: validate input, check role, call a service. |
| Access control | `authz.py`, `identity.py` | Session cookie + CSRF on every Core route; project role check; retired routes answer 410. |
| Domain services | `services.py`, `snapshots.py`, `review.py`, `artifacts.py`, `planner.py`, `harness.py`, `agents.py`, `quality.py`, `evaluation.py`, `context_service.py`, `code_index.py`, `intent.py`, `spec_service.py`, `research.py`, `conversation.py`, `core_pool.py`, `git_ops.py`, `mailer.py` | All business rules. |
| Model access | `gateway.py`, `routing.py`, `providers.py`, `provider_catalog.py`, `core_llm.py`, `usage.py` | The only path to any model. |
| Execution safety | `tools.py`, `sandbox.py`, `agent_catalog.py`, `agent_knowledge.py` | Registered tools only; path and grant checks per call. |
| Persistence | `models.py`, `*_models.py`, `pool/models.py`, `database.py`, `migrations/` | SQLAlchemy models; Alembic is the only schema authority. |

## Key design rules

1. **Requests validate and enqueue; workers execute.** Long or model-bound work runs in the worker, recorded as
   state transitions, so a crash never loses work (expired leases are recovered).
2. **One door to models.** Nothing calls a provider directly; the gateway records a `model_call` row *before* the
   network call and the usage row after it.
3. **State machines, not flags.** Tasks, plan tasks, snapshots, requirements, artifacts and claims move only through
   allowed transitions, each recorded as an event.
4. **Append-only history.** Audit events, review decisions, task events, ledger entries and memory versions are
   never updated in place (several are enforced by database triggers).
5. **Hash binding.** Approvals name the exact hash they approve (requirement hash, snapshot root hash, artifact
   hash); if the object changes, the approval no longer applies.
6. **Server is the enforcement point.** The UI hides actions a role cannot take, but every action is re-checked by
   the API.
7. **Simulation boundary.** The Pool can never change a Core task outcome; Core and Pool trust each other only
   through Ed25519 signatures.

## Request lifecycle (Core API)

1. The browser sends a request with the session cookie and, for writes, the CSRF header.
2. `authz` middleware resolves the session (idle 30 min, absolute 12 h), rejects retired routes with 410, and
   checks CSRF.
3. The route's dependency checks the caller's project role (OWNER/ADMIN/MEMBER/VIEWER) and, for privileged
   actions, a recent step-up (password + TOTP within 5 minutes).
4. The service runs in one database transaction; slow work (model calls, cloning) happens before the short write
   transaction or is queued for a worker.
5. Errors return a stable code (`SNAPSHOT_NOT_APPROVED`, `REAUTHENTICATION_REQUIRED`, …) the UI can act on.
