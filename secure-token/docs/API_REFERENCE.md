# API reference

Base URL `http://127.0.0.1:8000`. Interactive docs: `/docs` (Swagger) and `/redoc`.

**Conventions**
- Core endpoints use the session cookie from `/api/v1/auth/login`; writes need the `X-CSRF-Token` header.
- Errors return a stable code, e.g. `{"detail": "SNAPSHOT_NOT_APPROVED: …"}`. 401 = not signed in,
  403 = role or step-up missing (`REAUTHENTICATION_REQUIRED`, `MFA_ENROLLMENT_REQUIRED`), 409 = state conflict,
  410 = retired route.
- Roles: OWNER / ADMIN / MEMBER / VIEWER per project ([SECURITY.md](SECURITY.md)).
- 422 validation errors: `{"detail": [{"loc", "msg", "type"}], "code": "VALIDATION_FAILED", "message": "name: Field required"}`
  (the raw input is never echoed). A value the database cannot hold is `422 INVALID_VALUE`.
- 503 `DATABASE_UNAVAILABLE` with `Retry-After: 5` when the database is down or every connection is busy.
- A path, query or body `user_id` (or other actor field) naming someone other than the signed-in user is
  `403 ACTOR_MISMATCH`.

## Health

| Method | Path | Notes |
|---|---|---|
| GET | `/api/health` | Liveness; no database access |
| GET | `/api/health/ready` | Readiness: 200 when the database answers, else 503 |

## Notifications — `/api/v1/notifications`

In-app notifications for the signed-in user, fed by the transactional outbox (delivered by the worker).
Kinds: `escalation.raised`, `escalation.changed`, `budget.alert`, `task.failed`, `review.decided`.

| Method | Path | Notes |
|---|---|---|
| GET | `/api/v1/notifications?unread_only=&limit=` | `{"unread": n, "items": [...]}`, newest first, limit ≤ 200 |
| POST | `/api/v1/notifications/{id}/read` | Mark one read; another user's id is 404 |
| POST | `/api/v1/notifications/read-all` | `{"marked": n}` |

## Identity, team and agents — `/api/v1`

| Method | Path | Purpose |
|---|---|---|
| POST | `/auth/login`, `/auth/logout` | Sign in / out (sign-out stops the plans you started) |
| GET | `/me/running-work` | How many tasks have agent steps running in plans you started |
| POST | `/me/email`; `/auth/email-change/confirm` | Change your email (password required; confirmed from the new inbox) |
| GET | `/email-status` | Email delivery mode, sender and configuration problems |
| DELETE | `/projects/{id}/agents/{agent_id}` | Retire a custom agent (owner/admin; history kept) |
| GET | `/projects/{id}/report?format=md\|pdf` | Project report (all roles) |
| GET | `/projects/{id}/model-status` | Which task types have a working model |
| POST | `/auth/register` | Create an account from an invitation token |
| POST | `/auth/invitations/accept` | Join a project |
| POST | `/auth/password/change` | Change password |
| POST | `/auth/password-reset/request`, `/auth/password-reset/confirm` | Email reset link / set new password |
| POST | `/auth/reauthenticate` | Step-up (password + TOTP) |
| POST | `/auth/totp/enroll`, `/auth/totp/confirm` | MFA setup |
| GET | `/me` | Current user; per project: role, `capabilities` (what the role may do) and `navigation` |
| GET, POST | `/projects` | List / create projects |
| GET | `/projects/{id}/dashboard` | Role dashboard data |
| GET | `/projects/{id}/members` | Members (members see names and roles only) |
| POST | `/projects/{id}/members` (body `email`, `role`) | Add a person: an existing account is added at once (`ADDED`), otherwise an invitation is sent (`INVITED`, with delivery status and link). Owner/admin, step-up |
| PATCH, DELETE | `/projects/{id}/members/{membership_id}` | Change role / remove (step-up) |
| GET, POST | `/projects/{id}/invitations` | List / invite (step-up; emails the link) |
| POST | `/projects/{id}/invitations/{invitation_id}/resend` | Revoke and re-issue with a new link |
| POST | `/projects/{id}/invitations/{invitation_id}/revoke` | Revoke invitation |
| POST | `/projects/{id}/ownership-transfer` | Transfer ownership (owner, step-up) |
| GET, POST | `/projects/{id}/agents` | Agent roster |
| GET, POST | `/projects/{id}/agent-grants` | Grants (step-up to create) |
| POST | `/projects/{id}/agent-grants/{grant_id}/revoke` | Revoke grant |
| GET | `/projects/{id}/security-events` | Security log (owner/admin) |
| POST | `/projects/{id}/conversation` | Workspace message: chat reply (with `model_call_id`) or `{"mode":"task"}` |

## Workspace: files, tags, agents, feed and feedback — `/api/v1`

| Method | Path | Purpose |
|---|---|---|
| POST | `/tasks/{id}/inputs` (multipart `files`) | Attach files; each is checked and returned as ACCEPTED or REJECTED with a reason |
| POST | `/tasks/{id}/inputs/tagged` (body `paths`) | Record @-tagged repository paths |
| GET | `/tasks/{id}/inputs` | The task's attachments and tags |
| GET | `/projects/{id}/files?q=` | File and symbol search for `@` autocomplete |
| POST | `/tasks/{id}/agent-runs` (body `role` or `agent_name`, `instruction`) | One step by one agent role or custom agent |
| GET, POST | `/projects/{id}/messages` | Your workspace thread; POST stores the message, replies or starts tasks (cards) |
| GET, POST | `/tasks/{id}/messages` | A task's own thread (answers, approvals, follow-ups) |
| GET, POST | `/projects/{id}/services`; POST `/services/{name}/start`, `/stop`; GET `/logs`; DELETE | Local services (owner/admin manage; members see status) |
| GET | `/tasks/{id}/agent-feed?after=` | Agent steps, tool calls, verification and merge events since a cursor |
| GET | `/tasks/{id}/agent-feed/stream` | The same, as server-sent events |
| POST | `/tasks/{id}/feedback` | "Not satisfied" on a spec, document, plan task or agent step (any member, viewers included) |
| POST | `/projects/{id}/conversation-feedback` | "Not satisfied" on a chat reply |
| GET | `/projects/{id}/feedback` | Feedback (owners/admins: all; others: their own) |
| POST | `/projects/{id}/feedback/{feedback_id}/resolve` (body `disposition`) | Accept, mark fixed or reject (owner/admin) |

## Tasks, requirements and documents — `/api`

| Method | Path | Purpose |
|---|---|---|
| GET, POST | `/api/projects` | List / create project (with repository path or Git URL) |
| GET, POST | `/api/tasks` | List / create tasks |
| POST | `/api/tasks/{id}/analyze-review` | Repository analysis + requirement review (`?allow_no_repo=true`) |
| POST | `/api/tasks/{id}/review/reevaluate` | Re-evaluate after edits (new version) |
| GET | `/api/tasks/{id}/requirement-versions` | Version history |
| POST | `/api/requirements/{version_id}/approve`, `/reject`, `/successor` | Decide or supersede a version |
| GET, POST | `/api/requirements/{version_id}/findings`, `/questions` | Findings and clarifying questions |
| GET, POST | `/api/requirements/questions/{question_id}/answers` | Answers |
| POST | `/api/tasks/{id}/generate-documents` | Model-written documents for the task's kind (BUILD: PRD/Architecture/SDD; FIX/CHANGE: spec; 409 for questions, or while a generation for the task is running) |
| GET | `/api/tasks/{id}/documents/{name}/download?format=md\|pdf` | Download one document |
| GET | `/api/tasks/{id}/report?format=md\|pdf` | Task report: requirement, documents, plan, evaluation, usage (all roles) |
| POST | `/api/tasks/{id}/checks/run` | Run the approved requirement's declared command checks (sandboxed) |
| POST | `/api/tasks/{id}/handoff` | Accept documents and hand off to the harness (captures a PRE snapshot if none exists) |
| GET | `/api/tasks/{id}/documents`, `/harness/handoff` | Read documents / handoff record |
| POST | `/api/tasks/{id}/snapshot`, `/snapshots/post` | Capture PRE / POST snapshot (idempotent for an unchanged tree) |
| GET | `/api/tasks/{id}/snapshots`, `/context-reconstruction`, `/evidence-hash` | Snapshot history and evidence |
| GET, POST | `/api/tasks/{id}/evaluations`, `/api/evaluations` | Evaluation runs |
| GET | `/api/tools/registry`; POST `/api/tools/execute` | Tool registry / audited tool call |
| GET | `/api/tasks/{id}/tool-operations` | Tool audit |
| POST | `/api/routing/decide` | Routing decision preview |
| POST | `/api/projects/{id}/memory`, `/memory/{memory_id}/conflict` | Legacy memory endpoints |
| GET | `/api/health` | Liveness |

The older duplicate review pipeline (`/api/tasks/{id}/requirements/reviews*`, `/api/requirements/reviews/*`,
`/api/tasks/{id}/requirements/document`, `/api/tasks/{id}/chat-response`, `/api/tasks/{id}/documents/accept`, POST
`/api/tasks/{id}/harness/handoff`) has been removed. Use `analyze-review`, `generate-documents` and `handoff`.

## Context, memory and index — `/api/v1`

| Method | Path | Purpose |
|---|---|---|
| POST | `/projects/{id}/index` | (Re)index the repository |
| GET, POST | `/projects/{id}/memories`; POST `/memories/{memory_id}/revisions`, `/projects/{id}/memories/resolve-conflict` | Shared memory |
| GET, POST | `/me/memories`; POST `/me/memories/{id}/revisions` | Private memory |
| GET, POST | `/tasks/{id}/context-packets`, `/tasks/{id}/context-packets/{packet_id}` | Context packets |
| GET | `/projects/{id}/retrieval-metrics` | Retrieval KPIs |

## Snapshots, review, artifacts — `/api/v1/tasks/{task_id}`

| Method | Path | Purpose |
|---|---|---|
| GET | `/snapshots` | Snapshot list |
| POST | `/snapshots/{id}/baseline-health`, `/approve` (body `root_hash`), `/reject` (body `reason`) | Snapshot decisions |
| GET | `/plan-tasks/{id}/review-packet`, `/review-items/{type}/{id}` | Review material |
| GET, POST | `/review-decisions` | Hash- and sequence-bound decisions |
| GET | `/usage-by-stage` | Tokens by stage |
| GET, POST | `/artifact-manifests`; POST `/artifact-manifests/{id}/items`, `/accept`, `/generate` | Artifact selection |
| GET | `/artifacts`, `/artifacts/{id}`; POST `/artifacts/{id}/accept`, `/regenerate` | Artifacts |

## Harness, quality, telemetry — `/api/v1`

| Method | Path | Purpose |
|---|---|---|
| POST | `/tasks/{id}/plans` (manual), `/plans/auto` (body `use_model`) | Create a plan |
| GET | `/tasks/{id}/plans`; POST `/plans/{id}/activate` | Plans |
| POST | `/tasks/{id}/plan-tasks/{id}/cancel`, `/recover`, `/review`, `/successor` | Plan-task control |
| GET | `/tasks/{id}/plan-tasks/{id}/events` | State history |
| GET | `/tasks/{id}/plans/{id}/activity` | Agent runs, handoffs, merges (files, git branch and commit) |
| GET | `/projects/{id}/agent-metrics` | Agent KPIs |
| POST | `/tasks/{id}/plan-tasks/{id}/evaluations` | Evaluate a plan task |
| GET | `/tasks/{id}/evaluations`, `/tasks/{id}/failures` | Results and diagnoses |
| POST | `/tasks/{id}/corrections/{id}/approve` | Approve a correction |
| GET | `/projects/{id}/quality` | Quality KPIs |
| GET, POST | `/benchmarks`; POST `/benchmarks/{id}/runs`; GET `/benchmarks/{id}/report` | Benchmarks |
| GET | `/projects/{id}/usage`, `/tasks/{id}/usage`, `/tasks/{id}/route-decisions`, `/model-registry` | Usage and routing |
| GET | `/projects/{id}/model-calls?locality=LOCAL\|CENTRAL&status=failed` | Model calls, filterable (Usage tiles) |

## Core side of the Pool — `/api/v1`

| Method | Path | Purpose |
|---|---|---|
| GET | `/pool/core-signing-key` | Core's export public key |
| GET, POST | `/projects/{id}/pool-integrations` | Provider connections (list: owner/admin/member; connect: owner) |
| POST | `/projects/{id}/pool-integrations/demo` | Development only: connect the simulated provider in one step (owner) |
| GET | `/projects/{id}/tasks/{task}/pool-consents`; POST `/projects/{id}/pool-consents/{id}/withdraw` | Consents (recorded when filing) and withdrawal |
| GET | `/projects/{id}/tasks/{task}/pool-claim-preview` | Auto-captured claim details, eligibility, claim types and evidence categories |
| POST | `/projects/{id}/tasks/{task}/pool-claim-draft` | The exact payload that filing with these options would sign (nothing stored) |
| POST | `/projects/{id}/tasks/{task}/pool-exports` | File: sign and send (owner/admin). Body: `integration_id`, `reason` (required), `claim_type`, `categories`, `model_calls` (`ALL`/`LINKED`), `note` |
| GET | `/projects/{id}/pool-balance` | Pool balance last reported by the provider, credits requested/approved/settled (owner/admin) |
| GET | `/projects/{id}/pool-claims` | Claims: status, type, reason, approved and settled credits |
| GET | `/projects/{id}/pool-claims/{claim}` | One claim: what was sent, payload hash, status history, amounts |
| POST | `/core/v1/pool-callbacks/claim-status` | Signed provider callback (no session) |

## Provider API — `/api/provider/v1`

`POST /auth/login`, `/auth/logout`, `GET /me`; users and roles (`POST /users`, `POST /users/{id}/roles`,
`DELETE /users/{id}/roles/{role}`); integrations (`POST /integrations`, `/{id}/confirm`, `/{id}/revoke`); exports
(`POST /exports/verify`, `/exports/{id}/revoke`); claims (`GET, POST /claims`, `GET /claims/{id}`, `POST /claims/{id}/
assign`, `/request-information`, `/respond-information`, `/decision`, `/withdraw`, `/settle`, `/appeals`); appeals
(`POST /appeals/{id}/votes`); reserves (`GET, POST /reserves`, `/reserves/{id}/fund`, `/reserves/{id}/replenish`, `GET /reserves/{client_ref}/
summary`); `GET /users`, `GET /integrations`; `GET /ledger`, `/reconciliation`, `/audit/events`; policies (`GET, POST /policies`,
`POST /policies/{version_id}/{action}`); `POST /callbacks/replay/{event_id}`.

## Retired

Legacy insurance writes (`/api/claims…`, `/api/insurance/…`) and `POST /api/users` return `410 Gone`; legacy
insurance reads serve history.
