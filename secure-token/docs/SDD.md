# Software design (SDD): Secure Token v2.0

How the system is built, with diagrams. Diagrams are Mermaid: they render on GitHub and in VS Code with a Mermaid
extension. For more detail on any part, follow the links to the topic documents.

Contents:
1. System context
2. Components
3. Processes and deployment
4. UML: key classes
5. Sequences
6. State machines
7. ER diagrams and data schema
8. Failure handling
9. Concurrency model
10. Design decisions

---

## 1. System context

```mermaid
flowchart LR
  user([Team member<br/>browser]) -->|HTTPS JSON| api
  provider([Pool provider staff<br/>browser /provider]) --> api
  subgraph ST[Secure Token]
    api[FastAPI app<br/>src/st_app/main.py]
    worker[Workers<br/>src/st_app/worker.py]
    db[(PostgreSQL<br/>Core + Pool schemas)]
    api --> db
    worker --> db
  end
  worker -->|sandboxed commands| docker[[Docker<br/>--network=none]]
  worker -->|git commit| repo[(Project's local<br/>Git clone)]
  api & worker -->|every model call via gateway| models{{Model providers<br/>Ollama local · Gemini · Groq ·<br/>OpenRouter · Mistral · others}}
  api -->|research| tavily[(Tavily search)]
  api -->|email| smtp[(SMTP or<br/>.st_mail outbox)]
```

## 2. Components

```mermaid
flowchart TB
  subgraph Web[Frontend: React + Vite, src/frontend]
    pages[Pages: Projects, Tasks, Inbox, Agents,<br/>Usage, Governance, Studio, Team, Security,<br/>Feedback, Insurance, provider portal]
    bell[NotificationBell]
  end
  subgraph API[Backend: FastAPI modular monolith]
    authz[authz.py: sessions, roles,<br/>enforce_core_access]
    routes[*_routes.py + main.py]
    intake[spec_service · intent · conversation · research]
    review[review · snapshots · artifacts]
    plan[planner · harness]
    gw[gateway · routing · model_roster ·<br/>model_quota · providers · usage]
    ctx[context_service · code_index · agent_knowledge]
    ops[role_ops · notifications · outbox · mailer]
    pool[pool/* · core_pool]
  end
  subgraph Workers[Worker processes]
    loop[worker.main loop:<br/>claim → execute → dispatch_events]
    agents[agents · tools · sandbox · git_ops · lean]
  end
  pages --> routes --> authz
  routes --> intake & review & plan & ops & pool
  intake & agents --> gw
  agents --> ctx
  loop --> plan & agents & ops
```

| Layer | Modules | Responsibility |
|---|---|---|
| HTTP | `main.py`, `*_routes.py`, `schemas.py` | Validation, error mapping (422/503), routing |
| Access | `authz.py`, `identity.py`, `rate_limit.py` | Sessions, MFA, per-route capability + actor checks, shared rate limits |
| Domain | `spec_service`, `review`, `snapshots`, `planner`, `harness`, `evaluation`, `quality`, `role_ops` | The workflow rules |
| Models | `gateway`, `routing`, `model_roster`, `model_quota`, `providers`, `usage`, `core_llm` | Every model call: route, retry, fail over, meter |
| Agents | `worker`, `agents`, `agent_catalog`, `tools`, `sandbox`, `git_ops`, `lean` | Running plan steps |
| Context | `context_service`, `code_index`, `agent_knowledge` | Small, cached context packets |
| Events | `outbox`, `notifications`, `mailer` | Reliable side effects |
| Pool | `pool/*`, `core_pool` | Simulated insurer, signed evidence, callbacks |

## 3. Processes and deployment

```mermaid
flowchart LR
  subgraph Host
    vite[npm run dev :5173] --> uv[uvicorn API :8000]
    sup[scripts/run_workers.ps1<br/>restarts crashed workers] --> w1[worker w1] & w2[worker w2] & w3[worker wN]
    uv --> pg[(PostgreSQL :5432)]
    w1 & w2 & w3 --> pg
    ol[Ollama :11434<br/>qwen3:4b]
  end
```

- `scripts/start.ps1` starts PostgreSQL (Docker), runs Alembic migrations and starts the API.
- `docker compose up --build` runs everything in containers.
- The production guard (`deployment.py`) refuses to start with unsafe settings: no Docker sandbox, or local
  services enabled.

## 4. UML: key classes

```mermaid
classDiagram
  class ProviderGateway {
    +call(CallRequest) CallResult
    -_route(req, est_in, fallback_from) RouteDecision
    -_note_quota(model, exc, retry_after, req) bool
    -_check_project_budget(project_id)
  }
  class CallRequest {
    project_id; task_id; stage; task_class
    prompt; risk_class; data_class
    preferred_model_keys; excluded_model_keys; pinned_model_key
    budget; preflight; validator
  }
  class Router {
    <<module routing.py>>
    +route(db, RouteRequest) RouteDecision
    +score_candidates(models, req) list
    +record_outcome(db, model_call_id, passed)
    -_gate(model, req, policy) reason
  }
  class ModelRoster {
    <<module model_roster.py>>
    +entries() RosterEntry[]
    +ranked(task_class, configured, author_family) RosterEntry[]
    +benchmark_profile(entry) dict
  }
  class ModelQuota {
    <<module model_quota.py>>
    +admit(model_key) bool
    +available(model_key) bool
    +cool_down(model_key, seconds)
    +out_of_credit(db, provider)
  }
  class ProviderAdapter {
    <<abstract>>
    +infer(prompt, model, timeout, max_output_tokens) dict
  }
  class Harness {
    <<module harness.py>>
    +claim_next(db, worker_id, project_id) PlanTask
    +transition(db, task, to_state, actor_type, actor_id)
  }
  class Worker {
    <<module worker.py>>
    +run_once(worker_id, project_id)
    +execute(db, task, worker_id)
    -_keep_alive(plan_task_id, agent_run_id, worker_id, max_seconds)
    -_close_open_runs(db, task, status, reason)
  }
  class Outbox {
    <<module outbox.py>>
    +emit(db, event_type, project_id, payload)
    +dispatch_once(db)
  }
  ProviderGateway --> Router
  ProviderGateway --> ModelQuota
  ProviderGateway --> ProviderAdapter
  Router --> ModelQuota
  ModelQuota --> ModelRoster
  ProviderAdapter <|-- OllamaAdapter
  ProviderAdapter <|-- GeminiAdapter
  ProviderAdapter <|-- GroqAdapter
  ProviderAdapter <|-- OpenRouterAdapter
  ProviderAdapter <|-- MistralAdapter
  ProviderAdapter <|-- AnthropicAdapter
  Worker --> Harness
  Worker --> ProviderGateway
  Worker --> Outbox
  Harness --> Outbox
```

## 5. Sequences

### 5.1 A task from request to merge

```mermaid
sequenceDiagram
  actor U as Member
  participant API
  participant M as Model (gateway)
  participant DB
  participant W as Worker
  U->>API: POST /api/tasks (request)
  API->>M: classify intent, write spec (REQUIREMENT_ANALYSIS)
  API->>DB: requirement_version R1/R2, findings, questions
  U->>API: answer questions, approve R2
  U->>API: approve PRE snapshot (root hash)
  API->>DB: execution_plan + plan_tasks (DAG)
  loop until plan done
    W->>DB: claim ready plan_task (FOR UPDATE SKIP LOCKED, lease)
    W->>M: agent steps (CODE / DIAGNOSE / ...) under grant + budget
    W->>W: tools in workspace; commands in Docker sandbox
    W->>DB: change manifest, tool evidence, usage
  end
  W->>DB: POST snapshot, evaluation (hard gate)
  U->>API: review diff (hash-bound decision)
  API->>DB: merge_record; git commit to st/task-<id>
  API-->>U: notification (review.decided)
```

### 5.2 A model call with specialist routing and failover

```mermaid
sequenceDiagram
  participant C as core_llm.generate
  participant G as ProviderGateway
  participant R as Router
  participant Q as model_quota
  participant P1 as Best specialist
  participant P2 as Next specialist
  C->>C: model_chain(task_class): roster order, skip cooling / at-limit
  C->>G: call(preferred=[m1,m2,...], excluded=[])
  G->>R: route() — hard gates, then score
  R->>Q: available(m)?
  R-->>G: m1 (decision recorded)
  G->>P1: infer
  P1-->>G: 429 Retry-After 120
  G->>Q: cool_down(m1, 120)
  G-->>C: GatewayError MODEL_RATE_LIMIT (no sleep: others can serve)
  C->>G: call(preferred=[m2,...], excluded=[m1])
  G->>R: route()
  R-->>G: m2
  G->>P2: infer
  P2-->>G: 200 + usage
  G-->>C: CallResult (model_call + token_usage_snapshot rows)
```

A 402 (Payment Required) marks every model of that provider `UNAVAILABLE` in `model_registry` until an operator
re-enables it. A 429 with **no** other candidate is retried in place: backoff 1 s then 4 s, ±20% jitter, never
shorter than `Retry-After`.

### 5.3 Transactional events

```mermaid
sequenceDiagram
  participant D as Domain code
  participant DB
  participant W as Worker loop
  D->>DB: business change + core_outbox row (same transaction)
  W->>DB: dispatch_once: SELECT ... FOR UPDATE SKIP LOCKED
  W->>DB: handler inserts notification (ON CONFLICT DO NOTHING)
  alt handler fails
    W->>DB: attempts+1, available_at = now + 2^attempts s (≤ 1 h); dead_at after 10
  end
```

## 6. State machines

Plan task (every step an agent runs). The states and transitions below are `harness.TRANSITIONS`, exactly. The
terminal states are SUCCEEDED, FAILED, CANCELLED, SKIPPED and SUPERSEDED. Most states can also go to BLOCKED and
CANCELLED; those edges are left out here for readability.

```mermaid
stateDiagram-v2
  [*] --> PLANNED
  PLANNED --> READY
  PLANNED --> WAITING_DEPENDENCY
  WAITING_DEPENDENCY --> READY
  READY --> CLAIMED: worker claim (SKIP LOCKED + lease)
  CLAIMED --> RUNNING
  CLAIMED --> READY: lease lost (agents.time_out_expired_runs)
  RUNNING --> VERIFYING
  RUNNING --> WAITING_INPUT
  RUNNING --> RETRY_WAIT
  RUNNING --> RECOVERY_REQUIRED
  RUNNING --> FAILED
  RUNNING --> BUDGET_EXHAUSTED
  WAITING_INPUT --> READY
  RETRY_WAIT --> READY
  RETRY_WAIT --> FAILED
  RECOVERY_REQUIRED --> READY
  RECOVERY_REQUIRED --> FAILED
  VERIFYING --> REVIEW_REQUIRED
  VERIFYING --> RETRY_WAIT
  VERIFYING --> FAILED
  VERIFYING --> BUDGET_EXHAUSTED
  REVIEW_REQUIRED --> SUCCEEDED
  REVIEW_REQUIRED --> RETRY_WAIT
  REVIEW_REQUIRED --> FAILED
  BLOCKED --> READY
  BUDGET_EXHAUSTED --> SUPERSEDED
  BUDGET_EXHAUSTED --> FAILED
  SUCCEEDED --> [*]
  FAILED --> [*]
  SUPERSEDED --> [*]
```

The Core task and requirement life cycle (R0 → R1 → R2 → approved; PRE snapshot approval; review; merge) is
described step by step in [WORKFLOW.md](WORKFLOW.md).

## 7. ER diagrams and data schema

There are about 150 tables in total. PostgreSQL is the only database, and Alembic owns the schema; the head is
`b3e5f7a9c021`. Every table, with what it stores and how long it is kept, is listed in [DATA.md](DATA.md). The
diagrams below show the core of each area, with foreign keys taken from the ORM models.

### 7.1 Work: project → task → requirement → plan → agents

```mermaid
erDiagram
  user_account ||--o{ project : owns
  project ||--o{ project_membership : has
  user_account ||--o{ project_membership : "member of"
  project ||--o{ task : contains
  task ||--|| requirement : has
  requirement ||--o{ requirement_version : "versioned as"
  requirement_version ||--o{ acceptance_criterion : defines
  task ||--o{ project_snapshot : "PRE/POST"
  project_snapshot ||--o{ change_manifest : "diffed by"
  task ||--o{ workflow_execution : runs
  workflow_execution }o--|| requirement_version : "bound to"
  task ||--o{ execution_plan : plans
  execution_plan ||--o{ plan_task : contains
  plan_task ||--o{ plan_task_dependency : "depends on"
  plan_task ||--o{ agent_run : "executed by"
  agent_grant ||--o{ agent_run : authorises
  plan_task ||--o| task_workspace : "isolated in"
  task_workspace ||--o{ merge_record : "merged via"
  task ||--o{ review_decision : reviewed
  workflow_execution ||--o{ evaluation_run : evaluated
  evaluation_run ||--o{ criterion_evaluation : "per criterion"
  acceptance_criterion ||--o{ criterion_evaluation : judged
```

### 7.2 Models and tokens

```mermaid
erDiagram
  model_registry ||--o{ route_decision : selected
  route_decision ||--o{ route_decision : "fallback from"
  route_decision ||--o{ model_call : "used by"
  agent_run ||--o{ model_call : makes
  task ||--o{ model_call : "attributed to"
  model_call ||--o{ model_call : "retry of"
  model_call ||--|| token_usage_snapshot : metered
  routing_policy ||--o{ route_decision : "version used"
```

### 7.3 Context, memory and events

```mermaid
erDiagram
  project ||--o{ memory_entry : remembers
  memory_entry ||--o{ memory_version : revisions
  project ||--o{ context_packet : builds
  context_packet ||--o{ context_packet_item : contains
  context_packet ||--o{ retrieval_cache : cached
  project ||--o{ core_outbox : emits
  core_outbox ||--o{ notification : "delivered as"
  user_account ||--o{ notification : receives
  project ||--o{ escalation : raises
  escalation ||--o{ escalation_event : history
```

### 7.4 Key columns

| Table | Key columns | Notes |
|---|---|---|
| `requirement_version` | `version_no`, `readiness_state` (R0/R1/R2), `approval_state`, `formal_spec_json`, `requirement_hash`, `supersedes_version_id` | Immutable. `formal_spec_json.evaluation_checks` is part of the hash |
| `project_snapshot` | `snapshot_kind` (PRE/POST), `snapshot_hash`, `manifest_hash`, `status`, `git_head` | Approved by exact root hash; STALE when any byte changes |
| `plan_task` | `state`, `write_paths`, `lease_owner`, `lease_expires_at`, dependencies in `plan_task_dependency` | Claimed with `SKIP LOCKED` |
| `model_registry` | `provider`, `model_key`, `locality`, `data_class_allowlist`, `benchmark_profile` (JSON per task class), `availability_state` | Roster priors seed `benchmark_profile`; 402 sets `UNAVAILABLE` |
| `route_decision` | `task_class`, `ranking`, `rejected_candidates`, `rationale`, `fallback_from_decision_id` | Every selection and refusal is recorded |
| `model_call` | `model_id`, `attempt_no`, `parent_call_id`, `status`, `error_class`, `latency_ms`, `prompt_hash` | The row is written before the network call; prompts are never stored |
| `token_usage_snapshot` | `input_tokens`, `output_tokens`, `cached_input_tokens`, `reasoning_tokens`, `usage_status` | Provider-reported, or labelled ESTIMATED |
| `core_outbox` | `event_type`, `payload`, `available_at`, `attempts`, `dispatched_at`, `dead_at`, `last_error` | Pending until `dispatched_at`; `dead_at` after 10 failures |
| `notification` | `recipient_id`, `event_id`, `kind`, `title`, `link`, `read_at` | Unique (`event_id`, `recipient_id`) |

## 8. Failure handling

| Failure | Detection | Behaviour | Tested in |
|---|---|---|---|
| Model rate limit (429) | HTTP status | Cool the model down (honours `Retry-After`), hand over to the next specialist immediately; retry in place only when it is the only model | `test_specialist_failover.py`, `test_gateway.py` |
| Out of credit (402) | HTTP status | Provider marked `UNAVAILABLE`; the task goes to another provider | `test_specialist_failover.py` |
| Provider 5xx / timeout | HTTP status / timeout | Two retries with backoff, then one routed fallback | `test_gateway.py` |
| Invalid model output | Schema / validator | One repair prompt, then `OUTPUT_SCHEMA_INVALID` | `test_gateway.py` |
| Every model failed | All candidates tried | Clear error listing each model's failure; the step fails with the real cause, and agent slots are released | `test_worker_concurrency.py` |
| Budget exhausted | Reservation before each call | Step stops with `BUDGET_EXHAUSTED`; 80% alert notification | `test_role_operations.py` |
| Hung model call | Lease renewal deadline (`ST_MAX_CALL_SECONDS`, 900) | Lease lapses; the step is reclaimed | `test_keep_alive.py` |
| Worker crash | Lease expiry | `agents.time_out_expired_runs` frees the step; the supervisor restarts the worker | `test_harness.py` |
| Database down / pool exhausted | `OperationalError` / pool timeout | 503 `DATABASE_UNAVAILABLE` with `Retry-After: 5`; `/api/health/ready` is false | `test_failure_injection.py` |
| Bad input (NUL, lone surrogate, bad types) | Validation | 422 with a readable message; never 500 | `test_failure_injection.py` |
| Two people acting at once | Row locks / hash + sequence checks | One wins; the other gets `STALE_REVIEW_STATE` or a conflict | `test_review.py`, `test_escalation_race.py` |
| Event handler fails | Exception in dispatch | Backoff 2^n s (≤ 1 h), DEAD after 10 attempts; the business change is never lost | `test_notifications.py` |
| No Docker | Probe | Commands refused unless the unsafe opt-in is set (refused in production) | `test_sandbox.py`, `test_deployment_guard.py` |
| User stop | Cancel check before every call | `CANCELLED`; open agent runs are closed | `test_stop_and_reevaluate.py` |
| User signs out | Logout | Plans the user started are cancelled (database flag, all workers); teammates' plans continue | `test_round1_controls.py` |
| Second "Generate" while one runs | In-process guard per task | 409; no duplicate model spend | `test_documents_and_downloads.py`, `e2e/adversarial.spec.ts` |
| No model reachable for documents | Every writer failed | Template marked "Template draft: no model was reachable" | `test_documents_and_downloads.py` |
| Handoff without PRE snapshot | Snapshot lookup | Captured automatically, then approval as usual | `test_round1_controls.py` |
| SMTP misconfigured / demo address | Startup check / address pattern | One warning (also in Settings); demo mail goes to the outbox | `test_email_settings.py` |

## 9. Concurrency model

- **API.** Async FastAPI. All blocking database work runs in the thread pool, because doing it on the event loop
  froze the server at 50 users. The pool is 10 connections plus 20 overflow.
- **Workers.** Any number of processes. `FOR UPDATE SKIP LOCKED` claims ensure no step is claimed twice. A
  `pg_advisory_xact_lock` enforces the per-project agent cap (`max_concurrency`, default 3).
- **Rate limits.** User rate limits are shared through PostgreSQL (`rate_limit_hit`). Model free-tier counters are
  kept per process: the cost of a miss is one 429, which is handled.
- **Proven by:** `tests/load/test_concurrent_users.py` (50 users; 20 writers on one project; 100 parallel failed
  logins) and `test_worker_concurrency.py` (10 workers racing).

## 10. Design decisions

All ADRs are in [DECISIONS.md](DECISIONS.md). The ones that shape this design most:
- one modular monolith plus workers;
- deterministic evidence decides success, and models only advise;
- data classes keep sensitive data local;
- weighted routing after hard gates;
- specialist free-model routing with public-benchmark priors (ADR-R2);
- transactional outbox (ADR-E1).
