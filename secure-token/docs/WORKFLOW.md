# Workflow: the life of a request

This document follows one user message from the moment it is typed until the change is merged, evaluated and,
if it failed, claimed. Each stage names the code that implements it and the state it leaves behind.

```mermaid
flowchart TD
  M[User message in Agent workspace] --> C{Casual or question?}
  C -- yes --> CH[Chat reply<br/>conversation.py]
  C -- no --> T[Task created<br/>POST /api/tasks]
  T --> RV[Requirement review<br/>analyze-review]
  RV --> Q{R2 and approved?}
  Q -- questions / edits --> RV
  Q -- approved --> D[Documents<br/>generate-documents]
  D --> H[Accept & send to harness<br/>handoff]
  H --> S[PRE snapshot approved<br/>exact root hash]
  S --> A[Artifact manifest accepted]
  A --> P[Auto plan: DAG of plan tasks]
  P --> W[Workers run agents<br/>under grants and budgets]
  W --> V[Deterministic verification]
  V --> R[Human review of the diff]
  R --> G[Merge into local clone<br/>commit on st/task-id]
  G --> E[Evaluation, POST snapshot, usage]
  E --> I[Optional: insurance claim]
```

## 1. Chat or task

Every message is **stored first** in your workspace thread for the project (`POST /api/v1/projects/{id}/messages`,
tables `conversation` and `conversation_message`), so nothing disappears on reload. Then
`intent.is_conversational` decides:

- **Conversational** (greetings, "how…", "what's the progress", short questions ending in `?`, no planning
  words): `conversation.respond` answers like a normal assistant. It uses the project's task and plan status and
  code-index hits as context, and calls the model through the gateway (stage INTAKE). If the model is unavailable
  it falls back to a factual status summary. No documents are produced.
- **Work** (plan, build, fix, debug, execute, implement, integrate, deploy…): the server creates a task, starts
  its analysis in the background and posts a **task card** into your thread. A list of requests ("a: build
  authentication, b: create test cases, c: implement RBAC…") becomes one task per item, each with its own card.

Cards show live progress (analysis, spec waiting, approved, agents running with steps done/total, finished, needs
you, failed) and several run side by side; the thread notifies you when one needs input, finishes or fails. Each
task also has **its own thread** (`/api/v1/tasks/{id}/messages`): the spec and questions are posted there, you
answer in the normal input (numbered or one per line), and follow-ups stay with that task. Open it from the card
or the Task board.

**Commands in the composer** (they skip intake):

| Type | Does |
|---|---|
| `/help` | Lists what you can type |
| `@path/to/file.py` | Points the new task at that file (autocompletes from the code index: files and symbols) |
| `#tool` | Autocompletes a tool and writes its `/tool` command with the required arguments |
| `"quoted text"` | Kept word for word as an explicit requirement |
| `/service [list|start|stop|logs] <name>` | Local services (owners and admins start and stop) |
| `/tool <name> {json}` | Runs one tool on the active task under your grants, e.g. `/tool read_file {"path": "README.md"}` |
| `@agent:<ROLE> <instruction>` | Asks one agent role to do one thing on the active task (see [HARNESS.md](HARNESS.md)) |
| 📎 Attach | Adds files to the new task: text, code, PDF, DOCX, images, ZIP (25 MB each, 100 MB and 20 files per task) |

Attachments are checked before they are stored (`POST /api/v1/tasks/{id}/inputs`): an extension and content-type
allowlist, a secret scan, and for ZIPs at most 2,000 entries, 100 MB expanded, depth 5, and no absolute paths,
`..` or links. Accepted files are stored as TASK_RESTRICTED content and become context items. Rejected files are
listed with the reason. @-tagged paths are recorded as inputs too, and the spec lists them first under
"located code".

## 2. Task creation

`POST /api/tasks` stores the request verbatim (`task.raw_request`) and links it to the project and the user. Any
OWNER, ADMIN or MEMBER can create tasks; a MEMBER works only on their own tasks; a REVIEWER or VIEWER cannot
create any (a reviewer answers questions and approves in task threads).

## 3. Analysis: what kind of work is this? (`POST /api/tasks/{id}/analyze-review`)

Not every request needs design documents. Intake first classifies the request (`spec_service.analyze`, using
`intent.classify_intake` plus the model) and produces the spec that kind of work needs:

| Kind | Example | You get | Documents |
|---|---|---|---|
| **FIX** | "fix my code: TypeError in cart.py" | A **fix spec**: the problem, located code (tagged files first, then files named in errors or found in the code index), likely cause, impact map, acceptance criteria and the **agent workflow**: which agents will do what, in which order | Fix spec + workflow |
| **CHANGE** | "add a SAVE20 coupon" | A **change spec**: what changes, where, impact, criteria, workflow | Change spec + workflow |
| **BUILD** | "build a checkout page" | A full requirement, with web research when it helps | PRD, Architecture, SDD |
| **RESEARCH** | "compare payment providers for us" | An answer with sources | None |
| **QUESTION** | "how does checkout apply coupons?" | A direct answer | None |

The kind, its confidence and the evidence for it are saved on the task (`task_kind`, `intent_confidence`,
`intent_evidence`) and shown as a badge on the spec. RESEARCH and QUESTION end there (state `ANSWERED`, no snapshot
or plan). For FIX, CHANGE and BUILD:

1. **Repository analysis**: branch, commit, dirty flag, file tree hash, the code index, and the located files.
2. **PRE snapshot candidate**: the tree is hashed with the same rules as later snapshots. Re-analysing an
   unchanged tree reuses the existing snapshot instead of creating another.
3. **Requirement version**: a new immutable `requirement_version` with its SHA-256 hash, the spec in
   `formal_spec`, acceptance criteria taken from the spec (AC-01, AC-02, …), findings (facts, assumptions,
   ambiguities, contradictions) and clarifying questions. Readiness: **R0** not ready, **R1** open questions
   remain, **R2** ready.

You answer questions (`/api/requirements/questions/{id}/answers`), edit and re-evaluate (`/review/reevaluate`,
which creates a successor version, keeps the kind and criteria, and never rewrites history), then **approve** or
**reject** the R2 version. Only the latest approved R2 version can drive work. Anyone in the project can mark the
spec "Not satisfied" with a reason.

## 4. Documents (`POST /api/tasks/{id}/generate-documents`)

Documents are made only when the kind needs them (`doc_service.DOCS_FOR_KIND`): BUILD gets PRD, Architecture and
SDD; FIX and CHANGE get the fix or change spec; questions and research get none (409, they are answered in the
thread). Each document is **written by a model** from the approved requirement, its acceptance criteria, the
repository findings, the answers given and any uploaded documents (PDF, DOCX, Markdown, text). The output is
checked: every required section must be present and every acceptance-criterion code referenced, or the next model
is tried. If no model is reachable, the document is a template **clearly labelled "Template draft: no model was
reachable"**. Only one generation runs per task at a time (a second click gets 409). Every document downloads as
Markdown or PDF (`GET /api/tasks/{id}/documents/{name}/download?format=md|pdf`), and each task and project has a
report (`/api/tasks/{id}/report`, `/api/v1/projects/{pid}/report`).

## 5. Handoff (`POST /api/tasks/{id}/handoff`)

If no PRE snapshot exists yet, handoff captures one automatically. Accepting the documents locks the task row, records a `requirement_source_snapshot` (the exact input that was
approved, reused if identical), and moves the task to the harness.

## 6. PRE snapshot approval

A snapshot is a manifest of every file's SHA-256 plus Git HEAD and dirty state. Life cycle:
`CAPTURED → AWAITING_APPROVAL → APPROVED`, or `REJECTED`, `STALE`, `CORRUPT`.

- Only the **newest** pending PRE snapshot can be decided; a new capture marks older pending ones STALE.
- Approval names the exact root hash and **re-captures** the workspace: if any byte changed, the snapshot becomes
  STALE and a new capture is needed.
- Optionally run **baseline health** (tests) on the snapshot before approving.
- Only an APPROVED, current PRE snapshot bound to the current approved requirement authorises planning.

## 7. Artifact manifest (spec 07)

`artifacts.select_artifacts` decides deterministically which documents the requirement needs (PRD, ADR,
architecture, API contract, data contract, security decision, UI spec, test plan…). Security, API, data and test
contracts are mandatory when selected. The user may request more; then accepts the manifest and each artifact.
ADR, data contract and security decision need OWNER/ADMIN acceptance. A later requirement change marks only the
affected artifacts STALE.

## 8. Planning (`POST /api/v1/tasks/{id}/plans/auto`)

`planner.py` builds a validated DAG:

| Mode | Chosen when | Steps |
|---|---|---|
| DEBUG | the request is a fix or defect | discover (read-only) → fix (only the located files are writable) → review → verify |
| CHANGE | a modification of existing behaviour | same shape as DEBUG, write paths from the impact of the change |
| BUILD | new functionality | research → design → one implementation task per module → tests → review → verify |

Each plan task has a role, allowed tools, write paths, verification command, budget and priority. A model may
propose modules ("Auto plan with model proposal"), but the DAG, budget, artifact and baseline gates decide; an
invalid proposal falls back to the template and the reasons are shown. Planning requires the approved PRE snapshot
and accepted artifacts (otherwise `SNAPSHOT_NOT_APPROVED` / artifact errors). The harness then ensures the project's
agent roster and issues grants ([AGENTS.md](AGENTS.md)).

## 9. Execution (worker)

Plan-task states:

```
PLANNED → READY → CLAIMED → RUNNING → VERIFYING → REVIEW_REQUIRED → SUCCEEDED
            ↑       (WAITING_DEPENDENCY, WAITING_INPUT, RETRY_WAIT, RECOVERY_REQUIRED, BLOCKED,
            └──────  BUDGET_EXHAUSTED, FAILED, CANCELLED, SKIPPED, SUPERSEDED)
```

The worker claims a READY task with a lease (heartbeats keep it; an expired lease is recovered), copies the
repository into an isolated workspace (`.st_workspaces/`), and runs either:

- a **deterministic executor** (test tasks: just the verification command), or
- the **agent loop**: up to 6 steps; each step the agent receives a bounded, secret-redacted context and returns a
  JSON list of tool actions; every action goes through `harness.run_tool`, which re-checks the grant, path, lock,
  fence and budget.

Then the verification command runs in the sandbox. Model output never decides success.

## 10. Review and merge

At REVIEW_REQUIRED the reviewer (REVIEWER agent pre-check, then a human OWNER/ADMIN/MEMBER) opens the review
packet: per-file diff, classification (code, test, migration, config…), and mapping to acceptance criteria.
Decisions are append-only and bound to the object hash and a sequence number (a stale decision is refused).

Approval merges the workspace into the project folder:

- every changed file must be inside the task's write paths and unchanged since the workspace was created —
  otherwise a **conflict task** is created for a human, never last-write-wins;
- the merge is serialised per project;
- the changed files are **committed on branch `st/task-<id>`** in the local clone (`git_ops.py`, never pushed). If
  the user has uncommitted work the branch is not switched. `ST_GIT_AUTOCOMMIT=false` disables commits.

The plan view lists the changed files, branch and commit.

## 11. Evaluation and correction (spec 10)

- Checks are declared per acceptance criterion (`command`, `file_exists`, `file_changed`, `file_unchanged`).
- Results: exit 0 → PASS; non-zero → FAIL; contradictory output → CONFLICTING; timeout / no tests / files changed
  outside tools → INCONCLUSIVE; never run → NOT_ASSESSED.
- **Hard gate** on MANDATORY and CRITICAL criteria: any FAIL → FAIL; anything not PASS → INCONCLUSIVE; all PASS → PASS.
- A semantic judge (model) is advisory only and can never PASS a mandatory/critical criterion.
- Failures are diagnosed into a taxonomy; at most 2 corrections per lineage; stop on a repeated failure signature,
  budget exhaustion, stale baseline or security issue.
- A POST snapshot records the final state and its diff against PRE.
- Evaluation is **internal**: results are visible only to owners and admins. A failed attempt is retried with the
  same model, then with the next best model; after that the task asks you in its thread (see
  [HARNESS.md](HARNESS.md#when-the-result-is-not-good-enough-internal-evaluation-and-retries)).

## 12. Usage and claims

Every model call is visible in **Usage & spend** with provider-reported tokens. If a finished task failed, its
user can file a claim with the simulated insurance provider from **Insurance** — see [INSURANCE.md](INSURANCE.md).
