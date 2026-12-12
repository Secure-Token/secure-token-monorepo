# Status: specs, limitations and deviations

As of 2026-12-10. **Implemented** = in the code and covered by automated tests. **Partial** = the core works but
named parts are missing. **Open** = not done.

## Spec by spec (`st-specs/00`–`16`)

| Spec | Subject | Status | Evidence | Missing |
|---|---|---|---|---|
| 00 | Execution log | Partial | git history, this document | A per-phase `LOG-YYYYMMDD-NNN` execution log |
| 01 | Scope, baseline, decisions | Implemented | [DECISIONS.md](DECISIONS.md) | — |
| 02 | Identity, auth, permissions | Implemented | `identity*.py`, `authz.py` (`CAPABILITIES`); role-matrix, membership and mail-failure tests; MFA, step-up, add existing members, invitations with resend, password reset, email that never raises | RLS on Core tables |
| 03 | Versioned data, memory, retrieval | Implemented | `context_service.py`, `code_index.py`, `agent_knowledge.py` | Retention/expiry job and project-deletion tombstones |
| 04 | Intake and requirement contract | Implemented (most) | intent-aware intake (FIX/CHANGE/BUILD/RESEARCH/QUESTION), fix and change specs, requirement versions, R0/R1/R2, chat vs task, file uploads with safety checks, @-tagged files | Link (URL) inputs; clarification ranking |
| 05 | PRE/POST snapshots | Implemented | `snapshots.py`; idempotent capture; newest-only decision | Per-file entry and check-result tables; snapshot outbox event |
| 06 | Review and diffs | Implemented | `review.py`; hash- and sequence-bound decisions; notifications on decisions | Requirement approval still uses `/approve` rather than `review.decide()` |
| 07 | Selective artifacts | Implemented | `artifacts.py` (deterministic selection and templates) | Model-assisted classification for ambiguous requests |
| 08 | Decomposition and harness | Implemented | `planner.py`, `harness.py`, `worker.py`; DEBUG/CHANGE/BUILD templates | — |
| 09 | Agent roles and concurrency | Implemented | `agent_catalog.py`, `agents.py`; harness-chosen roster, grants, shared memory | — |
| 10 | Evaluation, diagnosis, budgets | Implemented, benchmark not run | `quality.py`, `evaluation.py` | A real 30-case baseline-vs-optimised benchmark run, so the token-reduction claim is **unproven** |
| 11 | Simulated Insurance Pool workflow | Implemented | superseded by spec 16 | — |
| 12 | UI journeys and feedback | Implemented (most) | role consoles, live agent feed, "Not satisfied" feedback with a Feedback page, claim preview, Playwright journeys | Context inspection page; benchmark view |
| 13 | Canonical schema and migrations | Partial | Alembic head `b3e5f7a9c021` (outbox and notifications; plan templates; escalations, budgets, archive and review comments; shared rate limit, org owner; earlier: threads, custom agents, project services, `task_input`, feedback, claim amounts) | Several spec tables: KPI definitions/observations, evaluator runs, human adjudication, revision tables |
| 14 | End-to-end workflow and routing | Partial | gateway, gated + scored routing with learning from evaluations, specialist free-model roster with quota-aware failover ([MODEL_SELECTION.md](MODEL_SELECTION.md)), research on demand | Full `/api/v1` task and requirement routes (older `/api` routes still used) |
| 15 | Architecture and engineering | Implemented (most) | modular monolith, workers, transactional `core_outbox`, worker supervisor (`run_workers.ps1`) | Container-level worker supervision in production |
| 16 | External provider, RBAC, Pool | Implemented | `pool/*`, `core_pool.py`; owner/admin filing, exact payload preview, chosen evidence, amounts in callbacks, claim detail on both sides, role responsibility panels | Policy form editor (raw JSON today); 365-day metadata deletion (DEV-POOL-04) |

## Known limitations

- **Token-reduction claim unproven**: the benchmark has been run live but has no valid measurement yet (see
  [TOKEN_BENCHMARK.md](TOKEN_BENCHMARK.md); the DeepSeek account returned 402, so that run is marked invalid).
- **Live providers** are exercised only manually (`scripts/capability_run.py`); automated tests stub the gateway.
- **Docker isolation** must be verified on each host; without Docker, commands are refused unless the unsafe
  opt-in is set.
- **Local services** run as plain processes on the host (no container); they are off unless the operator sets
  `ST_ALLOW_LOCAL_SERVICES=true`, and a server restart forgets running handles (status shows STOPPED).
- **Free-tier providers** are rate-limited and their model lists change. On 2026-12-10 none of the configured keys
  worked (Gemini 429, Mistral 402); Groq and OpenRouter need keys. Check with `scripts/check_providers.py --ping`.
- **Model quota counters** are kept per process. Two workers can each use a model's full RPM; the extra calls get a 429,
  which is handled by failover.
- **Context packets** are rebuilt per agent run (reused across its steps); later steps resend the packet rather
  than a delta, relying on provider prompt caching.
- **Rate limiting** is shared through PostgreSQL (login counts failed attempts; the Pool uses `rate_limit_hit`).
- **Workers** run as CLI loops; `scripts/run_workers.ps1` runs N of them and restarts any that exit.
- **Symlink tests** are skipped on Windows without the privilege.

## Deliberate deviations from the specs

| ID | Spec says | Implementation | Why |
|---|---|---|---|
| DEV-POOL-01 | Tables `claim` / `appeal` | `pool_claim` / `pool_claim_appeal` | Names were taken by the legacy Core schema |
| DEV-POOL-02 | One adjudication path | Legacy in-Core claim writes return 410 | The legacy engine used model-assisted decisions in the same tenant |
| DEV-POOL-03 | No export lifetime | 48 h export TTL | Avoid unbounded validity |
| DEV-POOL-04 | Delete metadata after 365 days | Payloads purged at 90 days; metadata kept | Append-only ledger and audit integrity |
| DEV-ART-01 | Artifact selection before PRE snapshot | Enforced at plan creation | Older intake flows capture the snapshot first |
| DEV-ART-02 | Local model classifies ambiguous requests | Deterministic only | User may add artifacts before accepting |
| DEV-PLAN-01 | Planner agent decomposes work | Deterministic templates; model may only propose | Predictable, gate-checked plans |
| DEV-UI-01 | Separate per-role dashboard routes | One app, per-role consoles and navigation | Same enforcement, simpler routing |
| DEV-RES-01 | Spec 14: no web research by default | Research when it helps | Better-grounded recommendations; see DECISIONS |
| DEV-POOL-05 | Claimant and project owner both consent | The OWNER or ADMIN filing consents for the project | Claims are filed on behalf of the project, by the people accountable for it |
| DEV-ROUTE-01 | Lexicographic model ranking | Weighted score after the same hard gates | Lets quality, cost and latency trade off; every component is recorded |
| DEV-DOC-01 | Model-written documents | PRD/Architecture/SDD from deterministic templates | No invented decisions, no model failures at this step |

## Hardening log 2026-12-10 (load, concurrency, security)

Found by new tests and fixed. Each has a regression test.

| Problem | Effect before | Fix | Test |
|---|---|---|---|
| Auth check ran blocking DB work on the event loop | With 50 concurrent users the API froze; requests failed with 500 after 30 s | Checks run in the thread pool; pool 10 + 20 | `tests/load/test_concurrent_users.py` |
| Failed model call left its agent run open | Retries filled the project's agent slots: task failed as `AGENT_CONCURRENCY_CAP`, other tasks blocked | Open runs are ended with the real cause | `test_worker_concurrency.py::test_provider_error_…` |
| Lease renewal had no limit | A hung model call held its task forever | `ST_MAX_CALL_SECONDS` (900) | `tests/unit/test_keep_alive.py` |
| Lease thread died on a DB error | Unhandled thread exception; lease lapsed mid-call | Retries at the next beat | `tests/unit/test_keep_alive.py` |
| `GET /api/insurance/wallet/{user_id}` | Any signed-in user could read any wallet | Actor check covers path parameters | `test_idor_sweep.py` |
| Resolve and reject on one escalation at once | Both applied; role could be granted on a rejected request | Row lock | `test_escalation_race.py` |
| NUL byte in an id or body | 500 | 422 `INVALID_VALUE` | `test_failure_injection.py` |
| Lone surrogate in a JSON body | The 422 response could not be encoded: 500 | Safe validation handler | `test_failure_injection.py` |
| Database down or pool exhausted | Bare 500 | 503 `DATABASE_UNAVAILABLE` + `Retry-After`; `/api/health/ready` | `test_failure_injection.py` |
| Memory write wiped every cached packet in the project | Lost cache across parallel tasks; lock contention | Only packets that contain the entry | `test_context_retrieval.py` |

Added: transactional outbox and in-app notifications (API + top-bar bell), worker supervisor, production refusal
of `ST_ALLOW_LOCAL_SERVICES`, cross-project sweep over every id-bearing route, 50-user load tests.

## Specialist routing and merge, 2026-12-10

| Problem | Effect before | Fix | Test |
|---|---|---|---|
| Replies from Groq, Cerebras, OpenRouter, GitHub and Hugging Face parsed as empty | Those providers could never succeed | Any OpenAI-shaped reply is parsed | `tests/unit/test_usage.py` |
| A failed model was only de-preferred | The router could pick the same failing model again | Failed models are excluded | `test_specialist_failover.py` |
| A 429 meant sleeping and retrying the same model | Tasks stalled on free-tier limits | Cool-down and immediate hand-over to the next specialist | `test_specialist_failover.py` |
| A 402 was retried on every task | Wasted calls; misleading errors | Provider marked `UNAVAILABLE` | `test_specialist_failover.py` |
| One model per provider, every model at quality 0.5 | No basis for picking a coder vs a designer | Roster with per-task-class priors | `tests/unit/test_model_roster.py` |

Merged `feat/sandbox-image-and-checks` (collaborator): the sandbox image and declarable evaluation checks
([EVALUATION.md](EVALUATION.md)), adapted to model-written criteria. All branches were merged into `main`.

## Manual test round 1, 2026-12-11

About 30 faults reported from manual testing were fixed on `fix/manual-test-round-1`:
- **Threads:** per-task state (no stale "Agents are working", no data from the previous thread); chat questions
  show no document or handoff panels; the sidebar scrolls; Feedback and Inbox "Open the task" opens it; Refresh
  reloads the open task, notifications and the page; the dark-mode notification panel is readable.
- **Documents:** model-written per kind, validated, labelled when they are template drafts, downloadable as
  Markdown or PDF, plus task and project reports; uploaded PDF, DOCX and text files are read into the analysis.
- **Chat and tools:** greetings and questions stay chat; `/tool` accepts Windows paths and a short form; `.env` and
  key files can never be read; `@agent` in the workspace starts the work; `/design` makes a design in the thread;
  a Stop button per task; sign-out stops your plans after a warning.
- **Workflow:** handoff captures a missing PRE snapshot; stale snapshots can be recaptured; declared checks can be
  run; one clean error line per model.
- **Roles:** viewers read and download only; searchable dropdowns for adding members and transferring ownership;
  custom agents can be deleted.
- **Insurance:** two roles (owner, claimant); one-click demo connect; Create integration in the portal; every connect
  field says where its value comes from; claim token copy and next steps.
- **Email:** clear SMTP warnings, sender falls back to `SMTP_USERNAME`, demo addresses never hit SMTP, verified
  email change.
- **Found by the new adversarial browser suite and fixed:** duplicate concurrent document generation; sign-out
  stopping a teammate's plan on your task.
- **Found in manual testing and fixed:** Gemini replies failed to save their token usage (37-character label in a
  32-character column); widened by migration `e8a2c4f6b913`, the current head.
- **Results:** 423 integration, 248 unit, 97 Vitest and 20 Playwright tests pass; lint, types and build are clean.
- **Still open:** the browser Back button leaves the single-page app (no URL routing); the generation guard is per
  process; real email needs your Gmail App Password; real documents need a reachable model.

