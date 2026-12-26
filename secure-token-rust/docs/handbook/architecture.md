# Architecture and data model

## Boundaries

```mermaid
flowchart LR
  D[VS Code Cline or CLI] -->|HTTPS and virtual key| A[Rust API and gateway]
  H[GitHub commits and pull requests] -. planned ingestion .-> A
  A -->|OpenAI-compatible requests| O[Ollama coding model]
  A -->|Embeddings| O
  A --> Q[(Qdrant project index)]
  A --> P[(PostgreSQL authoritative state)]
  A --> R[(Redis admission and wake events)]
  W[Claim and snapshot worker] --> P
  W --> R
  W -. configured external service .-> X[Isolated evidence runner]
  A -. optional archive .-> S[Private S3-compatible storage]
  U[Dashboard or reviewer] --> A
```

Git and GitHub own source state, branches and reviews. The Rust project record names one current Git commit. PostgreSQL owns authorization, canonical evidence records, redacted memory text, requests, acceptance, settlement and audit. Qdrant is a search projection. It returns candidates whose IDs resolve to authorized PostgreSQL records. Redis supplies rate counters and worker wakeups. PostgreSQL persists jobs and recovery state. The optional object archive stores protected content keyed by hash. Ollama handles model inference and embedding behind the local gateway. A remote model behind an approved authenticated origin is an alternative deployment.

## Lifecycle

1. Establish organization, project, current commit and membership. Choose an approved upstream origin and register a model alias.
2. For covered work, draft requirements and observable acceptance criteria, approve that immutable version and bind its ID and version to generation calls. PRE refers to the base repository state.
3. Authenticate the model request, validate its project scope, check limits, and obtain authorized project records. Try accepted exact reuse if requested. Otherwise reserve spend, choose an upstream, relay the output and finalize metering.
4. Apply or review the change in a branch. POST records the resulting repository state. Compare equivalent workloads. Accept successful output explicitly when eligible for reuse.
5. For a disputed covered request, file a claim. The worker prepares evidence. An independent reviewer records findings and causal attribution. The platform scores, checks caps and reserve, then records the decision and any atomic simulated credit.
6. Record a reasoned appeal when eligible. Surface spend, claims, memory provenance and reserve health in the console. The [memory sync](../memory/operations.md) promotes newly indexed commits of `main` as the shared baseline.

## Source map

| Component | Responsibility and code |
| --- | --- |
| API and dashboard | [st-api](../../crates/st-api/src/main.rs) wires REST, auth, archive, optional memory and settings. [Static dashboard](../../dashboard/index.html) shows usage, analytics, claims and project context search. |
| Gateway and protocols | [st-gateway](../../crates/st-gateway/src/lib.rs) handles compatible routes, limits, context, reservations, routing, attempts and SSE. [protocol.rs](../../crates/st-gateway/src/protocol.rs) converts request and response shapes. |
| Domain rules | [st-core](../../crates/st-core/src/lib.rs) contains IDs, principal, usage, redaction, snapshot types and hash helpers. [quality.rs](../../crates/st-core/src/quality.rs) scores and decides credits. [routing.rs](../../crates/st-core/src/routing.rs) handles hysteresis and solvency. |
| Persistence | [st-store](../../crates/st-store/src/lib.rs), [workspace](../../crates/st-store/src/workspace.rs), [claims](../../crates/st-store/src/claims.rs), and [snapshot jobs](../../crates/st-store/src/snapshot_jobs.rs). |
| Async work | [st-worker](../../crates/st-worker/src/main.rs) drains durable jobs. [st-sandbox](../../crates/st-sandbox/src/lib.rs) calls and validates the external snapshot service. |
| Integrations | [st-memory](../../crates/st-memory/src/lib.rs), [st-artifacts](../../crates/st-artifacts/src/lib.rs), [st-cli](../../crates/st-cli/src/main.rs), and [st-telemetry](../../crates/st-telemetry/src/lib.rs). |

## PostgreSQL data map

The [migration](../../migrations/0001_core.sql) is the definitive schema. Organization-qualified relations and actor checks carry tenant boundaries throughout the service. Full row-level security parity with the legacy systems and a unified identity migration are future work.

| Tables | Meaning and invariants |
| --- | --- |
| `organizations`, `memberships`, `api_keys`, `oauth_identities` | Tenant policy and scoped principals. Virtual keys are hashed and revocable. Management OAuth is optional and maps configured issuer and subject to a member. |
| `projects`, `project_members`, `contracts` | A project belongs to an organization and team UUID, tracks a full current commit, and grants explicit user access. Contracts are versioned and associated with a project. |
| `model_servers`, `models`, `route_sessions` | Approved upstream origin, version/name, alias, tags, cost, quality and priority. Session records support routing dwell and reload estimates. |
| `requests`, `model_attempts`, `paused_threads` | Track the actor, key, scope, session, approved contract, reservation, usage basis, upstream outcome and any spend pause. Claim and cache decisions reference the request, preserving provenance. |
| `accounts`, `journal`, `ledger_entries` view | Funding, usage, wallet and reserve accounts, and paired debit/credit postings. The journal event key is scoped to an organization. The transfer function checks amount, deduplicates and updates balances within the transaction. |
| `claims`, `claim_jobs`, `execution_evidence`, `snapshot_jobs` | A request can have one insurance claim. PRE/POST are typed evidence persisted as JSON. Jobs have durable state. A successful external pair is tied to the pinned commits and matched workload. |
| `audit_heads`, `audit_events` | Tenant-scoped chained events and the latest sequence/hash. The verifier recomputes the chain and detects changes against its recorded head. |
| `memory_documents`, `memory_versions`, `memory_jobs` | Team, group and personal documents, their versions, and the indexing queue. |
| `project_projections`, `projection_files` | The indexed content of each integrated commit, one of them active. |
| `context_manifests` | Which documents, versions and commit each request was given. |
| `memory_records`, `response_cache` | Redacted searchable records with scope and commit, and exact accepted response reuse with source request, commit and invalidation state. |

## API processes and failure boundaries

The API resolves membership on reads and writes. A caller-provided UUID is a selector. It earns access only when the authenticated actor is authorized. Model origins are allowlisted, redirects disabled, and upstream credentials resolved by configured secret name. Never expose the model runtime, Redis, PostgreSQL or Qdrant directly to teammate clients.

A wake signal lost in Redis leaves the PostgreSQL job available to the worker. If an upstream fails after streaming content, the partial response has already crossed the network. Treat it as an interrupted attempt and preserve its accounting state. If a vector upsert fails after a database write, an authorized retry can repair the projection. Verify search before declaring a commit indexed. Identity exposure, tenant boundaries, request replays, and operator recovery belong in feature verification.
