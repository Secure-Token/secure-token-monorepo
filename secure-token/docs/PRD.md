# Product requirements (PRD): Secure Token v2.0

Status as of 2026-12-10. "Built" means the feature is in the code and covered by automated tests. "Partial" and
"Not built" are stated plainly; see [STATUS.md](STATUS.md) for evidence per spec.

## 1. Problem

Teams want AI coding agents to do real work on their repositories. Today those agents:

- burn tokens by re-reading whole repositories;
- build the wrong thing from vague requests;
- change code with no frozen "before" state;
- report their own success unchecked;
- leave no record of who authorised what.

## 2. Product

Secure Token (ST) turns a request into an approved, versioned requirement. It then:

1. freezes the repository in a snapshot;
2. plans the work as small steps;
3. runs specialised agents under least-privilege grants and token budgets;
4. decides success from real evidence (tests, file hashes), not from the model;
5. requires a person to review every change before it is committed.

Every model call is metered. A simulated insurance provider can adjudicate claims about failed tasks from signed
evidence.

## 3. Users and roles

| Role | Wants to | Can |
|---|---|---|
| Organization owner | Run the workspace | Create projects, everything an ADMIN can |
| Project OWNER / ADMIN | Govern a project | Invite members, approve requirements and snapshots, set budgets, file claims |
| MEMBER (developer) | Get work done | Create tasks, chat, review agent output |
| REVIEWER | Check changes | Approve or reject diffs, comment inline |
| VIEWER | Follow progress | Read only; export usage CSV |
| Provider roles (Pool) | Adjudicate claims | Review evidence, decide, appeal, settle (separate portal and tenant) |

## 4. Goals and success metrics

| Goal | Metric | Target | Result today |
|---|---|---|---|
| G1 Cheaper agent work | Provider tokens per passing benchmark case vs a naive single-agent baseline | ≤ 70% of baseline, pass rate ≥ baseline | **Not measured.** No usable model: DeepSeek 402, Gemini 429, no Groq/OpenRouter key |
| G2 Safe multi-tenant use | Cross-project access that succeeds | 0 | 0 in a sweep of 100+ routes. Enforced in the app; Core RLS not built |
| G3 Reliable runs | Tasks stuck with no lease holder; events lost on restart | 0 | Leases with time limits and a transactional outbox, both tested |
| G4 Team awareness | Review requests seen within 1 h | ≥ 90% | In-app notifications + email built; not measured in use |
| G5 Concurrency | Users at once with no errors | 50 | 50-user load test passes (no 5xx, no lost writes, no cross-user leaks) |

## 5. Features

| # | Feature | What the user gets | Status |
|---|---|---|---|
| 1 | Sign-in and roles | Password + TOTP MFA, step-up for privileged actions, invitations, password reset, per-project roles | Built |
| 2 | Chat and task intake | Chat answers questions and small talk. A task is classified FIX / CHANGE / BUILD / RESEARCH / QUESTION; uploaded PDF, DOCX and text files are read; `@file`, `@agent`, `/tool` (Windows paths too) and `/design` | Built (URL inputs not built) |
| 3 | Requirement review | Model-written spec with findings and questions; versions R0/R1/R2; only an approved R2 drives work | Built |
| 4 | Evaluation checks | Each criterion declares how it is verified (test command, file exists/changed/unchanged) | Built ([EVALUATION.md](EVALUATION.md)) |
| 5 | PRE/POST snapshots | Hashed manifest of every file; approval by exact root hash; any change makes it STALE | Built |
| 6 | Documents and reports | Model-written PRD / Architecture / SDD (BUILD) or fix/change spec, validated against the criteria; labelled template when no model is reachable; Markdown/PDF download; task and project reports | Built |
| 7 | Planning | DAG of plan tasks from templates (DEBUG / CHANGE / BUILD); saved plan templates | Built |
| 8 | Agent harness | Workers claim steps with leases; isolated workspaces; least-privilege grants; budgets; sandboxed commands; stop and resume | Built |
| 9 | Specialist model routing | Each task class goes to the best free model for it; rate-limited models are skipped at once; out-of-credit providers are switched off | Built ([MODEL_SELECTION.md](MODEL_SELECTION.md)) |
| 10 | Review and merge | Diff review bound to a hash; inline comments; merge into a `st/task-<id>` branch of the local clone | Built (push/PR to GitHub not built) |
| 11 | Evaluation and correction | Hard gate on mandatory/critical criteria; diagnosis and correction attempts | Built |
| 12 | Usage and budgets | Provider-reported tokens per call/agent/task; monthly project budget with 80% alert | Built (pre-run cost estimate not built) |
| 13 | Notifications | Bell with unread count; escalations, budget alerts, failures, review decisions; email | Built |
| 14 | Escalations | Members request roles or budget; chain to admins/owner; resolve or reject (race-safe) | Built |
| 15 | Generation studio | SVG/raster images, design and template generation | Built |
| 16 | Simulated Insurance Pool | Claims from signed evidence; two roles (owner, claimant); one-click demo connect; appeals; ledger; RLS-isolated tenant | Built (policy form editor, 365-day deletion not built) |
| 17 | Feedback | "Not satisfied" on any result, tracked to resolution | Built |
| 17a | Account and email | Verified email change; SMTP problems explained in Settings; demo addresses kept in the outbox | Built |
| 17b | Stop and sign-out | Stop any task; sign-out stops the plans you started, after a warning | Built |
| 18 | Token benchmark | 30 frozen cases, baseline vs ST vs ST+lean | Built, **never validly run** |
| — | Memory digest, prompt-cache tiers, Core RLS, context inspection page, `/api/v1` completion, retention job, SSO | — | Not built (plan in [ROADMAP_SPEC.md](ROADMAP_SPEC.md)) |

Feature workflows are in [WORKFLOW.md](WORKFLOW.md) (step by step) and [SDD.md](SDD.md) (sequence diagrams).

## 6. Non-functional requirements

| Area | Requirement | How it is met |
|---|---|---|
| Concurrency | 50 users and many tasks at once | Sync DB work off the event loop; pool 10 + 20 overflow; `SKIP LOCKED` claims; per-project agent cap; load tests |
| Security | No cross-tenant reads; least privilege; no secrets in prompts | Per-route actor checks + IDOR sweep; Pool RLS; grants; secret redaction; data classes keep TASK_RESTRICTED/SENSITIVE local |
| Reliability | No stuck tasks, no lost events | Leases with renewal limit; outbox; worker supervisor; 503 + `Retry-After` when the DB is down |
| Auditability | Every decision traceable | Append-only audit, route decisions, model calls, hash-bound reviews |
| Cost | Free models first | Specialist roster with free-tier quotas; local Ollama model |

## 7. Out of scope (this release)

SSO/OIDC, pushing to remote Git hosts, real insurance money, and multi-region deployment.

## 8. Open risks

1. **G1 is unproven.** The product's main cost claim needs a working model key and a benchmark run.
2. **Free-tier churn.** Providers have been dropping free tiers through 2026. The roster must be re-checked with
   `scripts/check_providers.py`.
3. **App-level isolation only for Core.** A query bug could leak across projects until Core RLS is built.
