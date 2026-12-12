# Data: what is collected, where it lives, how it is managed

## Where data is stored

| Store | Location | Contents |
|---|---|---|
| PostgreSQL 16 | Docker volume `postgres_data` (database `secure_token`) | All structured data: ~130 tables, Core and Pool |
| Repository clones | `.st_repositories/` (`ST_REPOSITORY_ROOT`) | Projects connected by Git URL (shallow clones); agent commits on `st/task-<id>` branches |
| Agent workspaces | `.st_workspaces/` (`ST_WORKSPACE_ROOT`) | Isolated copy of the repository per plan task, merged after review |
| Blob store | `.st_blobs/` (`ST_BLOB_ROOT`) | Content-addressed bytes of artifacts and documents (SHA-256 named, verified on every read) |
| Keys | `.st_keys/` (`ST_KEY_DIR`) | Ed25519 signing keys, generated Fernet data key |
| Mail outbox | `.st_mail/` (`ST_MAIL_OUTBOX`) | Emails as `.eml` files when SMTP is not configured |

All `.st_*` folders and `.env` are git-ignored. The schema is owned by **Alembic** (`migrations/versions/`, head
`b3e5f7a9c021`); the application never creates tables itself and refuses to start on a database that is not at
the expected revision.

## What is collected

| Data | Collected when | Why | Protection |
|---|---|---|---|
| Account: email, display name, Argon2 password hash | Invitation sign-up | Sign-in | Password never stored in clear; login attempts rate-limited and audited |
| TOTP secret | MFA enrolment | Second factor | Fernet-encrypted at rest |
| Sessions | Sign-in | Keep you signed in | Token hashed; idle 30 min, absolute 12 h |
| Project membership and role | Invitation / role change | Permissions | Changes audited; owner transfer is explicit |
| Task request text, kind and intent evidence | Task creation and analysis | The work to do and what kind it is | Stored verbatim, project-scoped |
| Attached files and @-tagged paths | You attach or tag | Context for the task | Allowlisted types, size and ZIP limits, secret scan; stored as TASK_RESTRICTED blobs (`task_input`) |
| "Not satisfied" feedback | You mark an output | Quality signal; optional claim evidence | Project-scoped; reason text sent to a provider only as a hash, and only if the filer includes it |
| Requirement versions, findings, questions, answers | Review | What was agreed | Immutable versions with canonical SHA-256 |
| Repository manifests | Snapshots | Frozen baseline / result | File hashes only; secret-bearing files flagged, contents never indexed |
| Code index (symbols, references, chunks) | Project connect / snapshot | Small, targeted context | Secret files excluded |
| Shared and private memory | Agents and users | Knowledge reuse | Versioned; private memory never leaves its owner |
| Model calls and token usage | Every model call | Exact accounting, routing quality | Prompts hashed, never stored; usage as reported by the provider |
| Tool operations and file mutations | Every agent tool call | Audit, rollback evidence | Before/after hashes; outputs redacted |
| Review decisions | Human/agent review | Accountability | Append-only, bound to object hash and sequence |
| Audit and security events | Logins, denials, grants, role changes | Security monitoring | Append-only |
| Research runs | Web research | Source audit | Queries, URLs and status |
| Claim evidence exports | Insurance claim (owner/admin) | Adjudication | Hashes, statuses and counts, plus the filer's reason, claim type and note; only the evidence categories the filer chose; never code, prompts or secrets; Ed25519-signed |
| Claim status and amounts | Provider callbacks | Show claim outcome in Core | Status, approved and settled credits, currency only; signed |

## Data classification

Every context item carries a class — PUBLIC, PROJECT_SHARED, TASK_RESTRICTED, SENSITIVE — with a reason and
provenance. The class decides which models may see it ([MODEL_ROUTING.md](MODEL_ROUTING.md)) and whether it may
enter a context packet. ACL and staleness filters run **before** retrieval ranking.

## Versioning and integrity rules

- Requirements, memory, artifacts and snapshots are versioned; an edit creates a successor, never an overwrite.
- Approvals bind to exact hashes; a changed object loses its approval (e.g. snapshot → STALE).
- Snapshot content, review decisions, task events, ledger entries and audit events are append-only (several
  enforced by database triggers).
- Blobs are deduplicated only within one project/user and class scope, and every read re-verifies the hash and
  records an access event.

## Retention

| Data | Rule |
|---|---|
| Context packets and retrieval cache | Invalidated when the project changes; expiry job planned (spec 03) |
| Pool claim evidence payloads | Purged 90 days after the claim closes; an active appeal pauses this |
| Pool metadata (transitions, ledger, audit) | Kept (append-only) — see DEV-POOL-04 in [STATUS.md](STATUS.md) |
| Demo accounts | Delete before production (`USERS_INFO.md`) |

## Table catalogue (by domain)

**Conversations and services**: `conversation` (one workspace thread per person per project, one per task),
`conversation_message`, `project_service`.

**Identity and access**: `user_account`, `auth_credential`, `auth_session`, `auth_login_event`,
`project_membership`, `project_invitation`, `agent_identity`, `agent_grant`, `security_event`, `audit_event`.

**Projects and tasks**: `project`, `project_revision`, `project_document`, `project_context_item`, `task`,
`workflow_execution`, `execution_event`.

**Requirements**: `requirement`, `requirement_version`, `requirement_finding`, `requirement_transition`,
`requirement_source_snapshot`, `requirement_post_snapshot`, `requirements_review`, `acceptance_criterion`,
`clarification_question`, `clarification_answer`.

**Snapshots and context**: `project_snapshot`, `context_snapshot`, `context_snapshot_item`, `change_manifest`,
`change_manifest_entry`, `repository_index_file`, `context_chunk`, `code_symbol`, `code_reference`,
`context_packet`, `context_packet_item`, `retrieval_run`, `retrieval_item`, `retrieval_cache`, `memory_entry`,
`memory_version`, `artifact_registry`, `artifact_blob`, `artifact_access_event`, `research_run`.

**Artifacts and review**: `artifact_decision_manifest`, `artifact_decision_item`, `generated_artifact`,
`review_decision`, `harness_handoff`.

**Harness and agents**: `execution_plan`, `plan_task`, `plan_task_dependency`, `task_event`, `task_workspace`,
`merge_record`, `resource_lock`, `agent_run`, `agent_handoff`, `tool_operation_audit`, `tool_mutation`.

**Models and usage**: `model_registry`, `routing_policy`, `route_decision`, `model_call`, `token_usage_snapshot`.

**Quality**: `evaluation_run`, `criterion_evaluation`, `criterion_result`, `evaluation_dimension_result`,
`plan_evaluation`, `evidence_artifact`, `failure_event`, `failure_investigation`, `failure_cause`,
`diagnosis_hypothesis`, `correction_plan`, `correction_attempt`, `benchmark_suite`, `benchmark_case`,
`benchmark_run`, `benchmark_result`, `finding`, `investigation`.

**Core ↔ Pool bridge**: `core_pool_integration`, `core_signing_key`, `export_consent`, `core_evidence_export`
(with `claim_context`), `core_evidence_export_item`, `pool_callback_inbox`, `pool_claim_status_projection` (with
`credit_quantity`, `settled_credits`, `currency`, `reason_code`).

**Workspace inputs and feedback**: `task_input`, `feedback_event`, `feedback_resolution`.

**Pool (provider tenants, RLS-forced)**: `provider_organization`, `provider_user`, `provider_credential`,
`provider_session`, `provider_membership`, `provider_role_grant`, `provider_integration`, `provider_signing_key`,
`provider_policy`, `provider_policy_version`, `provider_outbox_event`, `provider_idempotency_record`,
`provider_audit_event`, `callback_delivery`, `evidence_export`, `pool_claim`, `pool_claim_evidence`,
`pool_claim_transition`, `pool_claim_appeal`, `claim_assignment`, `claim_decision`, `claim_evaluation`,
`claim_finding`, `claim_interaction`, `claim_investigation`, `claim_calculation`, `claim_calculation_line`,
`pool_reserve`, `pool_ledger_entry`, `claimant_credit_account`.

**Retired legacy insurance (read-only history)**: `claim`, `claim_appeal`, `appeal_decision`, `insurance_pool`,
`policy_rule`, `policy_version`, `pricing_schedule`, `pricing_rate`, `calculation`, `calculation_line`, `wallet`,
`wallet_ledger_entry`, `simulated_ledger_entry`.
