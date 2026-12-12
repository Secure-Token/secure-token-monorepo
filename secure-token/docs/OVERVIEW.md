# Overview

## What Secure Token is

Secure Token (ST) is a team platform for doing software work with AI agents **safely, verifiably and with as few
model tokens as possible**. A user describes what they want ("fix the payment timeout", "add role-based access
control for a 50-person team"). The platform turns the request into an approved, versioned requirement, freezes
the state of the repository, plans the work as small steps, runs specialised agents on those steps inside
permission and token budgets, checks the results with real evidence (tests, file hashes), asks a human to review,
and only then writes the change into the project's local Git clone.

Everything that happens is recorded: who asked, what was approved, which model was called with how many tokens,
which files changed and why the result passed or failed. If an AI-driven task fails, the user can file a claim
with a **simulated** insurance provider, using signed evidence from those records.

## The problem it addresses

Coding agents are expensive and hard to trust:

- They re-read whole repositories and resend huge prompts, so token spend is high and unpredictable.
- They start from vague requests, so they build the wrong thing.
- They change code without a frozen "before" state, so changes cannot be audited or rolled back cleanly.
- Their own claims of success are taken at face value.
- Nobody can say afterwards who authorised what.

ST's answers:

| Problem | ST mechanism |
|---|---|
| Token waste | A code index and versioned shared memory give agents small, targeted context packets; per-task and per-agent token budgets; exact token accounting from provider-reported usage. |
| Wrong requirement | A requirement review with findings and clarifying questions; nothing executes until an R2 requirement version is approved by a person. |
| No baseline | PRE snapshot of every file hash, approved by exact root hash; any later byte change makes it STALE. |
| Unverified success | Deterministic evidence (test commands, file checks) decides pass/fail; models only advise; a hard gate on mandatory and critical criteria. |
| No accountability | Append-only audit and security events, hash-bound review decisions, per-call model metering. |
| Unsafe agents | Least-privilege, time-boxed grants; write paths per task; sandboxed commands; isolated workspaces merged only after review. |

## Who uses it

Two separate audiences, each with its own sign-in:

**Core (the main app)**, per project:

| Role | In one line |
|---|---|
| OWNER | Runs the project: people, agents, approvals, spend, security and insurance claims. Exactly one per project. |
| ADMIN | Runs day-to-day operations: team, agents, approvals; cannot touch the owner or create other admins. |
| MEMBER | Does the work: creates tasks, reviews, accepts documents and plans for their own tasks. |
| VIEWER | Read-only reports. |

**Provider portal (`/provider`)**, per insurance-provider organisation: org owner, pool admin, policy author,
policy approver, claim reviewer, senior reviewer, auditor and claimant, plus two service roles. See
[INSURANCE.md](INSURANCE.md).

## Core ideas in one page

1. **Chat or work.** Casual messages and questions get a normal chat reply. Requests to plan, build, fix or debug
   start a task. ([WORKFLOW.md](WORKFLOW.md))
2. **Approve before execute.** A task needs an approved R2 requirement version and an approved PRE snapshot before
   any agent may change code.
3. **Only what is needed.** Documents (PRD, architecture, SDD, contracts) are produced only when the requirement
   calls for them; security, API, data and test contracts are mandatory when selected.
4. **The harness picks the agents.** Users never choose agents. Each project has one agent per role; the harness
   assigns plan steps to the least-busy agent of the right role and issues it a short-lived, task-scoped grant.
   ([AGENTS.md](AGENTS.md))
5. **One door to models.** Every model call goes through the gateway: routed by policy, limited by data class
   (sensitive data never leaves the machine), retried within bounds, and metered with provider-reported token
   counts. ([MODEL_ROUTING.md](MODEL_ROUTING.md))
6. **Evidence decides.** Test commands and file hashes decide outcomes; a model's opinion can never pass a
   mandatory or critical criterion.
7. **Humans sign off.** Every merge is reviewed and recorded against the exact version hash; the merged change is
   committed to a `st/task-<id>` branch in the local clone so the user keeps normal Git control.
8. **Everything is versioned and auditable.** Requirements, memory, snapshots, artifacts, decisions and usage are
   append-only or versioned with hashes. ([DATA.md](DATA.md))

## Technology

| Layer | Technology |
|---|---|
| Backend | Python 3.11, FastAPI, SQLAlchemy 2, Alembic, Pydantic |
| Database | PostgreSQL 16 (the only supported database), with row-level security for the Pool |
| Frontend | React 19 + TypeScript, built with Vite; Vitest for unit tests, Playwright for browser journeys |
| Models | Local: Ollama (default `qwen3:4b`). Central: Anthropic, OpenAI, Mistral (optional, by API key) |
| Web research | Tavily (optional, by API key) |
| Sandbox | Docker (`--network=none`, read-only mount); restricted local process only by explicit opt-in |
| Crypto | Argon2 passwords, Fernet for stored secrets, Ed25519 signatures for Core ↔ Pool evidence, HMAC tokens |
| Email | Python `smtplib` (any SMTP server), with a file outbox for development |
