# Secure Token documentation

Start here. These documents describe the system **as it is built today** (10 December 2026). They are written for
someone who has never seen the project: read them in the order below and you will know what the product does, how
it is designed, what data it collects and where that data lives, how requests and model calls are routed, how the
agents work, and how to run, test and operate it.

The original design specifications (17 chapters, `00`–`16`) are kept privately (`st-specs/`, not in this repository). The docs here
explain how those specs were implemented and where the implementation differs; [STATUS.md](STATUS.md) maps every
spec to its state.

## Reading order

**In a hurry?** Read 1 (PRD), 2 (SDD) and 17 (STATUS). Together they cover what the product is, how it is built
and what is not done.

| # | Document | Read it to learn |
|---|---|---|
| 1 | [PRD.md](PRD.md) | **Product requirements:** problem, users, goals and metrics with today's results, every feature and its status, non-functional requirements, risks |
| 2 | [SDD.md](SDD.md) | **Software design:** context, component, deployment, UML class, sequence and state diagrams; ER diagrams and key columns; failure handling; concurrency |
| 3 | [OVERVIEW.md](OVERVIEW.md) | What Secure Token is, the problem it solves, who uses it, the core ideas |
| 4 | [GETTING_STARTED.md](GETTING_STARTED.md) | Install, start, sign in with the demo users, run your first task |
| 5 | [ARCHITECTURE.md](ARCHITECTURE.md) | The parts of the system, the processes that run, and how they talk |
| 6 | [WORKFLOW.md](WORKFLOW.md) | The full life of a request: chat or task, review, snapshot, documents, plan, agents, verification, review, merge |
| 7 | [AGENTS.md](AGENTS.md) | The eight agent roles, how the harness picks them, their tools, shared memory and the code index |
| 8 | [HARNESS.md](HARNESS.md) | How agent work runs: queue, leases, workspaces, locks, budgets, the agent loop, verification, merge, recovery |
| 9 | [MODEL_ROUTING.md](MODEL_ROUTING.md) | How the model is chosen (specialist list, gates, score), data classes, budgets, token accounting, research |
| 10 | [MODEL_SELECTION.md](MODEL_SELECTION.md) | Which free model handles which kind of work and why (sources), free-tier limits, the live provider check |
| 11 | [CONTEXT.md](CONTEXT.md) | How project knowledge is stored and how each context packet is retrieved, ranked and budgeted |
| 12 | [EVALUATION.md](EVALUATION.md) | How success is decided: declared checks, the sandbox image, the hard gate, what the model may and may not decide |
| 13 | [DATA.md](DATA.md) | Every kind of data collected, where it is stored, versioning, retention and protection; the table catalogue |
| 14 | [SECURITY.md](SECURITY.md) | Sign-in, sessions, MFA/TOTP, email, roles and permissions, sandboxing, secrets, audit |
| 15 | [INSURANCE.md](INSURANCE.md) | The simulated Insurance Pool: claims, provider roles, signatures, settlement |
| 16 | [TESTING.md](TESTING.md) | Test strategy and the decisions behind it, how to run the checks, latest results |
| 17 | [STATUS.md](STATUS.md) | Spec-by-spec status, known limitations, deviations, the hardening log |
| — | [DECISIONS.md](DECISIONS.md) | Every design decision (ADR) and why it was made |
| — | [UI_GUIDE.md](UI_GUIDE.md) · [API_REFERENCE.md](API_REFERENCE.md) · [CONFIGURATION.md](CONFIGURATION.md) · [PROJECT_STRUCTURE.md](PROJECT_STRUCTURE.md) | Reference: pages, endpoints, environment variables, code layout |
| — | [TOKEN_STRATEGY.md](TOKEN_STRATEGY.md) · [TOKEN_BENCHMARK.md](TOKEN_BENCHMARK.md) · [CAPABILITY_RESULTS.md](CAPABILITY_RESULTS.md) | How tokens are saved, and benchmark/live-run results (no valid benchmark yet) |
| — | [ROADMAP_SPEC.md](ROADMAP_SPEC.md) | Planned work not yet built, with design and implementation plan |
| — | [POOL_OPERATIONS.md](POOL_OPERATIONS.md) · [USERS_INFO.md](USERS_INFO.md) | Pool runbook; demo accounts (development only) |

## Glossary

| Term | Meaning |
|---|---|
| **Core** | The main Secure Token application: projects, tasks, requirements, agents, governance. |
| **Pool / Provider** | The separate, simulated insurance provider that adjudicates claims about failed tasks. It shares the database server but is isolated by row-level security. |
| **Project** | A team workspace bound to one code repository (a local folder or a cloned public Git repository). |
| **Task** | One user request inside a project ("fix the login timeout", "add RBAC"). |
| **Requirement version** | An immutable, hashed statement of what the task must do, with acceptance criteria. Each edit creates a new version. |
| **R0 / R1 / R2** | Readiness of a requirement: R0 not ready, R1 open questions remain, R2 ready to approve. Only an approved R2 version can drive work. |
| **Acceptance criterion (AC)** | A checkable condition of the requirement, marked MANDATORY, CRITICAL or optional. |
| **Snapshot (PRE / POST)** | A hashed manifest of every file in the repository, taken before (PRE) and after (POST) the work. An approved PRE snapshot is required before agents run. |
| **Artifact** | A generated document (PRD, architecture, SDD, API contract, test plan...) selected only when the requirement needs it. |
| **Plan / plan task** | A dependency graph (DAG) of steps the agents execute; each step is a plan task with a role, tools, write paths and a budget. |
| **Harness** | The durable execution engine: queue, leases, state machine, budgets, locks, merges. |
| **Worker** | A background process that claims ready plan tasks and runs them. |
| **Agent / agent run** | An AI worker of a given role, executing one plan task under a grant. |
| **Grant** | Least-privilege permission for an agent: which tools, which paths, how many calls and tokens, for how long. |
| **Gateway** | The single module through which every model call passes: routing, retries, metering, attribution. |
| **Data class** | How sensitive a piece of data is: PUBLIC, PROJECT_SHARED, TASK_RESTRICTED, SENSITIVE. Decides whether it may leave the machine. |
| **TOTP** | Time-based one-time password: the 6-digit code from an authenticator app, used as the second sign-in factor (MFA). |
| **Step-up** | Re-entering your password (and TOTP) before a privileged action such as inviting an admin. |
| **RLS** | PostgreSQL row-level security; used to keep provider tenants apart. |
