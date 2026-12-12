# Decisions

- PostgreSQL is the only supported application and test database.
- Docker is the preferred sandbox; restricted process is a documented fallback.
- Experimental routing and compensation parameters are configurable and not validated.
- The pool is always marked simulated and cannot mutate Core task outcomes.

## Phase 0.5 decisions

- SQLAlchemy `create_all()` is removed from application startup; Alembic is the schema authority.
- Development startup applies migrations explicitly before Uvicorn starts.
- Runtime startup verifies migrated tables and fails clearly if required tables or Alembic state are missing.
- Existing owner IDs provide the available relationship authorization boundary; no fake authentication provider is introduced.
- Pool settlement requires a 64-character evidence hash tied to the task, approved R2 requirement, and pre snapshot.

## Phase 1 decisions

- Stable requirement identity and immutable version identity are separate entities.
- Readiness is computed from unresolved findings and open clarification questions.
- Any modification to an approved or rejected version requires a new PENDING successor.
- Context classifications require a persisted reason and provenance.
- Post snapshots compare root manifests and represent deleted files explicitly.
- Historical memory conflicts are rejected from active precedence when they contradict an approved R2 requirement.

## Phase 1.1 decisions

- Contradiction and assumption detection is heuristic and explicitly documented.
- A resolved fact finding does not create an open clarification question.
- Snapshot and evidence lookup selects the newest approved R2 requirement version.
- Superseded: files with secret assignment patterns are flagged, and their real bytes are hashed so changes stay detectable.
- Symlinks are represented as EXCLUDED context entries rather than silently omitted.

## Spec 16 (Insurance Pool) decisions — 2026-12-09

- **D-POOL-01** Pool tenancy uses PostgreSQL RLS with `FORCE` on all 30 provider tables. Every transaction runs `SET LOCAL ROLE st_pool_rls` (NOLOGIN, NOBYPASSRLS, NOINHERIT) and sets `app.provider_org_id` transaction-locally. When no tenant is set, the policy matches no rows: it fails closed.
- **D-POOL-02** Two narrow non-tenant policy modes exist. `app.provider_auth_lookup` allows SELECT on user, credential and session only, to resolve a login. `app.provider_discovery` allows SELECT on organization only, for workers. Neither grants writes.
- **D-POOL-03** Claim routing is a pure function (`pool/rules.py`): score, gates, reserve ratio and quorum. No LLM call exists on any approval, settlement or authorization path.
- **D-POOL-04** Settlement is all-or-nothing under the lock order claim → reserve → ledger. Deterministic idempotency keys make a duplicate settle a no-op.
- **D-POOL-05** Core and provider trust only signatures: Ed25519 over canonical JSON in both directions. Callbacks are deduplicated by event id, and projections only advance on a higher `state_version`.
- **D-POOL-06** Claimant binding uses `sha256(claim_token)` inside the signed export. The raw token is returned once and never stored.
- **D-POOL-07** The legacy in-Core claim engine is retired. Its mutations return 410 and point to `/api/provider/v1`. Its read-only history remains.

## 2026-12-09 — specs 05, 06, 07, 10, 12

- **D-SNAP-01** Only an `APPROVED` PRE snapshot authorizes harness planning and retrieval. It must also be current: its bound requirement is still the latest approved one and its manifest still hashes to its recorded `manifest_hash`. Approval names the exact root hash and re-captures the workspace; any byte change makes the snapshot `STALE`. Legacy snapshots are migrated as `CAPTURED`, so none authorizes execution until an owner approves it.
- **D-SNAP-02** Snapshot content is immutable (DB trigger). An approved snapshot can only become `STALE` or `CORRUPT`, never reopen.
- **D-REV-01** Review decisions are append-only rows bound to `(object_type, object_id, object_hash)`. Each carries a per-object sequence. The caller submits the sequence it saw, so the first commit wins and the second gets `STALE_REVIEW_STATE`.
- **D-REV-02** Accepting a plan task goes through `review.decide()`. The merge runs in the same transaction, before the decision row is inserted, so the row is never updated afterwards. The older harness review route now requires `object_hash` and `expected_sequence`.
- **D-REV-03** `WAIVE` is OWNER/ADMIN only and needs a reason, a scope and an expiry of at most 90 days. It is refused for MANDATORY/CRITICAL ACs and for the AUTH, AUTHORIZATION, SECRET_HANDLING, SNAPSHOT_INTEGRITY, DETERMINISTIC_SAFETY, TENANT_ISOLATION and SECURITY classes.
- **D-ART-01 (ART-01/04)** Artifact selection is a deterministic classifier with a fixed matrix (`artifacts.select_artifacts`). Explicit structured flags win over keyword hints. No model decides whether a document is needed. Generation uses deterministic templates over the accepted contract (ART-04), so artifacts record 0 central tokens. A section with no source is marked `UNRESOLVED`; nothing is invented.
- **D-ART-02 (ART-02)** The canonical artifact format is Markdown.
- **D-ART-03 (ART-03)** ADR, DATA_CONTRACT and SECURITY_DECISION need OWNER/ADMIN acceptance; other artifacts need any writer. SECURITY_DECISION, API_CONTRACT, DATA_CONTRACT and TEST_PLAN are mandatory when selected (DB check).
- **D-ART-04 (ART-05)** Staleness is scoped per artifact type through a source fingerprint over the contract fields that type reads. Section-level reuse is not implemented; the whole artifact is regenerated as a new version.
- **D-ART-05** `harness.create_plan` requires an accepted manifest for the current requirement, with every selected artifact accepted and not stale.
- **D-QUAL-01** The semantic judge is advisory and can never PASS a MANDATORY/CRITICAL criterion. Corrections are capped at 2 per lineage and stop when the same failure signature repeats.
- **D-UI-01** The governance drawer reuses existing CSS classes only, with no new styles. Every view distinguishes LOADING, EMPTY, READY, FORBIDDEN, NOT_FOUND and ERROR. Missing usage is displayed as MISSING, never as zero.
- **D-PLAN-01** The auto-planner (`planner.py`) picks DEBUG or BUILD deterministically: an explicit `task_category` wins over keyword hints. DEBUG is discover (read-only) → fix (localized write paths) → verify. BUILD is research → design → one implementation task per module → tests → verify. A model may propose modules and write paths. The proposal is input only: paths are normalized, the DAG, budget, artifact and baseline gates decide, and an invalid proposal falls back to the template with the rejection reasons returned.
- **D-PLAN-02** DEBUG localization: explicit spec paths win. Otherwise the planner scores snapshot source files by identifiers from the request found in their content, plus path words. A zero-score file is never chosen while any file scores.
- **D-PLAN-03** BUILD module tasks verify with a read-only import (`python -B -c "import …"`) because the sandbox mounts the workspace read-only. A compile check is not evidence for an acceptance criterion, so module tasks carry no criteria; the tests and verify tasks do.
- **D-AGENT-01** Within one run, the agent sees bounded, secret-redacted tool output on its next step. Persisted audit and events still hold hashes only. Findings reach dependent tasks only through hash-checked handoffs; a failed handoff is recorded as `HANDOFF_FAILED`.
- **D-AGENT-02** `create_file` may create missing parent directories, but only after the target resolves inside the workspace, and never under `.git` or excluded directories.
- **D-AGENT-03** `ST_AGENT_MODEL` pins agent calls to an operator-chosen model (`PINNED_BY_CONFIG`). Grants (now including model class, checked against the routed locality on every call), budgets and preflight still apply.
- **D-UI-02** Pages are switched from the sidebar (Workspace, Projects, Team, Governance, Insurance) and ordered per role. `rbac.capabilities(role)` is the one map of which actions the UI offers. It mirrors the server guards; the server remains the enforcement point.
- **D-UI-03** Privileged actions answered `REAUTHENTICATION_REQUIRED` open a step-up prompt and are retried once. MFA enrollment is in Settings. `ST_REAUTH_WINDOW_SECONDS` can only shorten the 5-minute window.

## 2026-12-09 — intake, agents, routing, data

- **D-INT-01** Workspace messages are routed before any task exists: conversational input (greetings, status
  questions, short questions) gets a chat reply grounded in project status and the code index; planning, build,
  fix and debug requests start a task. Rule-based (`intent.is_conversational`), so routing costs no tokens.
- **D-INT-02** Intent kinds FIX, CHANGE, BUILD, RESEARCH, QUESTION (`intent.classify_intake`) choose the spec a
  user relies on: a fix spec or change spec instead of a PRD for code changes (wired into intake; see D-INT-02 update).
- **D-RES-01 (spec 14 amendment)** Web research runs *when it helps* (BUILD, new dependencies, research questions,
  low-confidence intake) rather than never by default. Sources are untrusted, citation-checked and stored in
  `research_run`.
- **D-AGENT-04** Users never choose agents. Each project has one agent per role; the harness assigns plan tasks to
  the least-busy agent of the role and issues a task-scoped grant (≤ 2 h, renewed per claim, never after
  revocation), authorised by the plan approver and audited.
- **D-AGENT-05** Agents share versioned project memory through `remember`/`recall`, restricted to the kinds each
  role may write; each run's summary is saved as EPISODIC memory.
- **D-GIT-01** Reviewed merges are committed on `st/task-<id>` in the project's local clone and never pushed. The
  user's uncommitted work is never carried across a checkout. `ST_GIT_AUTOCOMMIT=false` disables commits.
- **D-ROUTE-01** Providers are tried in the operator's order (`ST_LLM_PROVIDER`, `ST_LLM_FALLBACKS`); central
  providers receive PUBLIC and PROJECT_SHARED data only.
- **D-USAGE-01** Spend totals use provider-reported tokens only; calls without reported usage are counted and shown
  separately, never estimated into totals.
- **D-DOC-01** PRD/Architecture/SDD at handoff come from deterministic templates over the approved requirement, so
  the step cannot fail on a model timeout and never invents decisions.
- **D-SNAP-03** PRE capture is idempotent for an unchanged tree; a new capture marks older pending captures STALE,
  so there is only ever one snapshot decision to make.
- **D-MAIL-01** Email goes through any SMTP server; without one, messages are written to `.st_mail/` and the link is
  logged (development only). Password reset tokens are stateless HMACs bound to the current password hash.
- **D-CLAIM-01** A claim is filed by picking a task; Core captures claimant, task, outcome, claim type, failure
  and token evidence automatically, and the user writes only the reason (recorded in the audit log).

## 2026-12-09 — roles, claims, routing score, intake by kind

- **D-INT-02 (update)** Intake now uses the request's kind: FIX and CHANGE get a fix or change spec with an agent
  workflow, only BUILD gets PRD/Architecture/SDD, and RESEARCH/QUESTION are answered directly (state `ANSWERED`).
  The duplicate legacy review pipeline was removed.
- **D-CLAIM-02** Claims are filed by a project OWNER or ADMIN on behalf of the project; filing records their consent
  (the task user's separate consent is no longer needed: DEV-POOL-05). The filer sees the exact payload before
  signing, chooses the optional evidence, and their reason, claim type and note are signed into `claim_context`.
  Provider callbacks carry approved and settled credits so both sides show amounts.
- **D-ROUTE-02** Among models that pass every hard gate, the router picks by
  `0.40·Q + 0.25·E + 0.20·L + 0.10·A + 0.05·F` plus a small bonus for the operator's provider order (which is now a
  preference, not a fixed sequence). Evaluation outcomes update Q, L and E. Every component is stored with the
  decision (DEV-ROUTE-01).
- **D-RBAC-02** `authz.CAPABILITIES` is the single role contract, served per project by `/api/v1/me`. Anyone signed
  in can create a project. Owners and admins add existing accounts directly; others are invited.
- **D-FB-01** Every member, viewers included, can mark any agent output "Not satisfied" with a reason. Owners and
  admins resolve it; it can be attached to a claim as evidence (reason hashed).
- **D-MAIL-02** Mail never raises; the action succeeds and reports delivery `FAILED`. MFA notices are sent after
  the enrolment is committed.


## 2026-12-10: load, reliability, specialist routing, final merge

Each entry: context → decision → consequence.

- **ADR-C1 Blocking DB work leaves the event loop.** *Context:* at 50 users the async auth dependency starved the
  loop and drained the pool. *Decision:* sync DB work runs via `run_in_threadpool` (or in plain `def` handlers);
  the pool is 10 + 20. *Consequence:* the 50-user load test passes. Each process can use up to 30 connections, so
  size `max_connections` for the number of processes.
- **ADR-E1 Transactional outbox.** *Context:* emails and notifications sent inline were lost when the transaction
  rolled back or the process died. *Decision:* domain code writes a `core_outbox` row in the same transaction; a
  worker loop dispatches with `SKIP LOCKED`, backoff 2^n s (≤ 1 h), dead after 10; handlers are idempotent.
  *Consequence:* events are at least once, and a notification is created exactly once per event and recipient.
- **ADR-W1 Lease renewal has a deadline.** *Decision:* `ST_MAX_CALL_SECONDS` (900) caps how long one call may
  keep a lease alive. *Consequence:* a hung provider call cannot hold a step forever.
- **ADR-W2 Failed calls close their agent runs.** *Context:* a provider failure left runs RUNNING, so the
  per-project cap reported `AGENT_CONCURRENCY_CAP` instead of the real cause. *Decision:* every failure branch
  closes open runs with the real reason.
- **ADR-S1 Actor checks cover path, query and body.** *Context:* the wallet route read `user_id` from the path,
  which was not checked. *Decision:* one check over all three, plus a test that sweeps every id-bearing route.
- **ADR-R2 Specialist routing across free models.** *Context:* one-provider setups failed outright (DeepSeek
  402, Gemini 429), and every model started at the same quality score. *Decision:* a roster
  (`model_roster.py`) gives each model a quality prior per task class from public leaderboards. The prior seeds
  `benchmark_profile`, and real outcomes take over through `record_outcome`. For each task class, the chain is the
  roster order filtered by configured keys and quota. Judges (EVALUATE/REVIEW) never share the author's model
  family. *Consequence:* routing is sensible from day one; priors are provisional and documented with sources in
  `MODEL_SELECTION.md`.
- **ADR-R3 Quota-aware failover.** *Decision:* per-model RPM/RPD counters (per process). A 429 cools the model down
  (`Retry-After`) and the task moves to the next model **without sleeping** whenever another candidate is
  available. A 402 marks the provider `UNAVAILABLE` until an operator re-enables it. Models that are cooling or at
  their limit fail the router's hard gate. *Consequence:* a free-tier limit no longer stalls a task. Counters are
  not shared between processes; the cost of a miss is one 429.
- **ADR-R4 Failed models are excluded, not just de-preferred.** *Context:* `generate()` removed a failed model
  from the preferred list, but the router could still pick it on score. *Decision:* failed models are passed as
  `excluded_model_keys`.
- **ADR-R5 Any OpenAI-shaped reply is parsed.** *Context:* replies from Groq, Cerebras, OpenRouter, GitHub and
  Hugging Face were read as empty, so those providers never succeeded. *Decision:* `usage.OPENAI_SHAPED`, plus a
  `choices` fallback for unknown providers.
- **ADR-M1 One branch.** All work is merged into `main`, including the collaborator's
  `feat/sandbox-image-and-checks`. Its evaluation checks were adapted: since the model now writes the criteria,
  check keys are validated against the new version's criterion codes rather than a fixed `AC-01`, and checks for
  criteria that still exist carry over.

### Test strategy decisions

- **Real PostgreSQL, isolated schema per run.** No SQLite: locking, RLS and `SKIP LOCKED` behave differently.
- **Stub the providers, not the gateway.** Tests replace adapters (`ScriptedAdapter`), so routing, retries,
  metering and failover run for real.
- **Each bug gets a regression test that fails without the fix**, for example the orphan agent runs and the
  wallet IDOR.
- **Load tests run against a real uvicorn server** (not `TestClient`), because event-loop starvation only shows
  there.
- **Live providers are checked by script** (`check_providers.py --ping`, `capability_run.py`), not in CI, because
  they cost quota and are nondeterministic.

## 2026-12-11: manual test round 1

- **Two provider roles.** The pool has an owner (every pool duty, one decision per claim and per appeal) and
  claimants. The separation-of-duty rules between authors, approvers, reviewers and seniors were removed as asked;
  the audit log still records who did what, and a claimant can never decide their own claim or appeal.
  Migration `d5c7e9a1b246` converts old grants to owner and revokes auditor grants.
- **Documents are model-written with a labelled fallback**, and generated only for the kinds that need them.
  A template is never shown as if a model wrote it.
- **Viewer = read and download.** Viewers see specs, documents and reports, and download them; every mutating
  control is hidden (the server already refused them).
- **Sign-out stops the plans you started**, not plans teammates started on your task. The cancel flag is in the
  database so workers in other processes stop too; the UI warns first.
- **One document generation per task at a time** (in-process guard; a multi-instance deployment would need a
  database lock).
- **Demo connect is development only.** `POST …/pool-integrations/demo` is refused when `ST_ENV=production`.
- **Email confirms the new address** with a signed link bound to the current address (single use, 24 hours).

