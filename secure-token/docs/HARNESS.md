# The harness: how agent work actually runs

The **harness** is the part of Secure Token that runs agents safely. It turns an approved plan into steps, gives
each step to one agent, limits what that agent may touch, records everything it does, checks the result, and puts
the change into your repository. Agents never run "loose": every file write, command and model call goes through
the harness. The code is in `harness.py` (rules and state), `worker.py` (the loop that runs steps), `agents.py`
(roles and grants), `quality.py` (review and evaluation) and `git_ops.py` (branches and commits).

## The pieces

| Piece | What it is | Where |
|---|---|---|
| **Plan** | The approved list of steps for a task, built from the spec. Each step has a role, an objective, allowed tools, write paths and dependencies | `execution_plan`, `plan_task` |
| **Queue** | Steps in state READY, ordered by plan and position. Workers take the next ready step | `plan_task.state` |
| **Worker** | A process (`python -m st_app.worker`) that claims steps and runs them. You can run several | `worker.py` |
| **Lease** | A claim on a step that lasts 60 s and is renewed by a heartbeat every 20 s (10 s between steps). If a worker dies, the lease expires and the step is recovered | `plan_task.lease_*` |
| **Agent** | A registered identity with a role (implementer, tester, reviewer, …) and a **grant** listing its tools, paths and model class | `agent_identity`, `agent_grant` |
| **Workspace** | A private copy of the repository for that step. The agent edits the copy, never your files directly | `.st_workspaces/`, `task_workspace` |
| **Locks** | Each write path is locked for the step (10-minute lease) with a **fencing token**, so two agents never write the same file | `resource_lock` |
| **Budget** | Limits per step: 30,000 central tokens, 15,000 local tokens, 20 model calls, 100 tool calls, 30 minutes. 20% is held back for evaluation, diagnosis and correction | columns on `execution_plan` and `plan_task` |
| **Events** | Every state change, tool call and agent step, with evidence | `task_event`, `tool_operation_audit` |

## A step, from start to finish

```
READY ─claim─▶ CLAIMED ─▶ RUNNING ─▶ VERIFYING ─▶ REVIEW_REQUIRED ─▶ SUCCEEDED ─▶ merged + committed
                              │            │               │
                              ├─▶ WAITING_INPUT (needs you) ├─▶ RETRY_WAIT (another attempt)
                              ├─▶ BLOCKED (missing grant, lock, approval)
                              ├─▶ BUDGET_EXHAUSTED          └─▶ FAILED
                              └─▶ RECOVERY_REQUIRED (worker lost its lease)
```

1. **Claim.** A worker takes the next READY step whose dependencies have succeeded. It records a lease and starts
   an `agent_run` for the agent that owns the step.
2. **Context.** The worker builds the step's context packet once (see [CONTEXT.md](CONTEXT.md)) and locks the step's
   write paths.
3. **Agent loop** (at most 6 rounds per attempt):
   - The model gets the packet, the objective, its tools and their arguments, its write paths, findings handed over
     by earlier steps, and the last tool results.
   - It answers with JSON: a list of actions (`{"tool", "arguments"}`), a short summary and `done`.
   - The harness runs each action **through the grant**: unknown tools, paths outside the write scope, commands not
     on the allowlist, secrets and network access are refused. Refusals are recorded and sent back to the model,
     never silently retried.
   - Each round is saved as an `AGENT_STEP` event: the summary, each action's tool and target, its status and a
     redacted one-line result. That is what the **live agent feed** in the workspace shows.
   - Between rounds the worker checks for cancellation and renews its lease. The database lock is released before
     each model call, so a slow local model never blocks other work.
4. **Verify.** When the agent says it is done, the harness runs the step's checks in the workspace (tests, lint,
   build: whatever the plan named), with a time limit and no network.
5. **Review and evaluate.** Each acceptance criterion is evaluated as PASS, FAIL or REVIEW. Changes outside the
   write scope fail the step. A reviewer agent (or you) can approve or ask for changes. The result also updates
   the routing quality score of the models used (see [MODEL_ROUTING.md](MODEL_ROUTING.md)).
6. **Merge.** Approved changes are applied from the workspace to your repository, provided the files still match
   what the step started from (stale changes are refused). They are committed on a branch named `st/task-<id>`
   with a message naming the task and step. Nothing is pushed. If you have uncommitted work, the harness commits
   on your current branch instead of switching.
7. **Next.** Steps that depended on this one become READY. When every step has succeeded, the task completes and a
   POST snapshot is taken.

## How an agent actually edits your code

An agent never types into a terminal and never writes into your repository directly. For "build authentication"
or "fix the licence text" the path is always the same:

1. **Its own copy.** The step gets a private workspace: a copy of the repository at the approved PRE snapshot
   (`ST_WORKSPACE_ROOT`).
2. **Tool calls, not a shell.** The model asks for tools by name with JSON arguments: `read_file`, `search_code`,
   `index_search` to look; `create_file` and `apply_patch` (a unified diff) to change files; `run_tests` and
   `run_command` for an allowlisted program (python, pytest, ruff, node, npm test, read-only git) with no shell, no
   inline code, no package installs and no network, inside the Docker sandbox. Each call is checked against the
   step's grant and write paths before it runs.
3. **Shown as it happens.** Each round appears in the task's agent feed: the agent's reasoning summary, then rows
   such as `apply_patch src/auth/login.py: +42 -3` and `run_tests pytest -q: exit 0`. Rows name targets, never file
   contents.
4. **Checked.** The harness runs the step's verification, evaluates every acceptance criterion internally, and an
   independent reviewer (agent or person) approves the change set.
5. **Merged and committed.** Only then are the changed files copied into the project's local clone (refused if
   those files changed since the snapshot), and committed on `st/task-<id>` with a message naming the step. Nothing
   is pushed; you review the branch in your own editor or with `git log`. Set `ST_GIT_AUTOCOMMIT=false` to skip
   the commit.

`tests/integration/test_journeys.py::test_uc3_debug_journey_fixes_a_real_failing_test` proves this end to end on a
fixture repository: the failing test passes afterwards, the branch is `st/task-…`, the commit touches only the
fixed file, the working tree is clean, and the feed shows `apply_patch src/pager.py`.

## When the result is not good enough (internal evaluation and retries)

Evaluation is internal: it measures whether the result meets the requirement and is visible only to owners and
admins (Approvals > Quality), so they can investigate a task before filing an insurance claim. Members and
viewers see the outcome, not the scores.

1. Attempt 1 fails evaluation → the step runs again with the **same model** (with the failure as feedback).
2. Attempt 2 fails → it runs with the **next best model**, chosen by the routing score with the failed model
   excluded.
3. Attempt 3 fails → the task stops and the task's thread asks you, in the normal chat input, for what is missing
   (an example of the expected behaviour, the exact error, the file to change).

Each attempt's model is recorded on the step (`attempt_model_keys`).

## Safety rules the harness enforces

- **Least privilege.** An agent may only use the tools in its grant, write only its step's paths, and use only the
  model class its grant allows (for example local-only).
- **No silent retries.** A refused action is evidence. An attempt that fails goes to RETRY_WAIT with its reason,
  and the number of attempts is limited.
- **Fencing.** Every write carries the lock's fencing token. If a lease expired and another worker took over, the
  old worker's writes are rejected.
- **Crash recovery.** A step whose lease expired is moved to RECOVERY_REQUIRED, its locks are released, and it is
  re-queued or failed with the evidence kept. Model calls are recorded before they are sent, so a crash never loses
  a paid call.
- **Budgets.** Tokens are reserved before a call and settled with the provider's real count afterwards. A step that
  runs out stops as BUDGET_EXHAUSTED instead of overspending.
- **Approvals.** Nothing runs without an approved requirement and an approved PRE snapshot. Write steps
  (IMPLEMENTER) need the plan to be approved too.

## Asking one agent directly

In the workspace you can type `@agent:REVIEWER check the error handling in checkout` (or another role). This
creates a one-step plan for that role on the active task, and the result streams into the agent feed. Read-only
roles can run once the PRE snapshot is approved; an IMPLEMENTER needs @-tagged files to know what it may change.
`@agent:<name>` asks one of your custom agents by name. `/tool read_file {"path": "README.md"}` runs a single
tool under the same grant rules; type `#` to pick a tool and get its arguments filled in. `/help` lists the
commands.

## Local services

Owners and admins can register a project service (for example `npm run dev` or `python -m http.server`) with a
name, a working folder inside the repository and a port, then start, stop and read its logs from the workspace
(`/service start web`). This is off unless the operator sets `ST_ALLOW_LOCAL_SERVICES=true`, because it runs a
real process on the machine. The command is checked like an agent command (allowlisted program, no shell, no inline
code, no installs) and the process gets a minimal environment: none of the server's API keys or database settings.
Agents cannot register or start services.

## Where to look when something stops

| You see | Meaning | What to do |
|---|---|---|
| BLOCKED · AGENT_GRANT_MISSING | No active grant for the step's agent | Owner/admin: Agents > grant the role |
| BLOCKED · a lock reason | Another step holds the file | Wait, or cancel the other step |
| WAITING_INPUT | The agent needs an answer | Answer in the task |
| RECOVERY_REQUIRED | A worker stopped mid-step | It is re-queued automatically; check that a worker is running |
| BUDGET_EXHAUSTED | The step used its budget | Approve a larger budget or narrow the step |
| FAILED | Checks or evaluation failed after the allowed attempts | Read the feed and the evaluation; give feedback or file a claim |
