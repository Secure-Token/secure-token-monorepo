# Agents

Users never pick or configure agents. The **harness** decides which agent does each step, gives it exactly the
permissions that step needs, and records everything it does. Code: `agent_catalog.py` (roles and selection),
`agents.py` (runtime), `worker.py` (execution loop), `agent_knowledge.py` (memory and index tools), `tools.py`
(tool registry).

## The roster

Every project automatically gets one ACTIVE agent per role (`ensure_project_roster`).

| Role | Purpose | Tools beyond read tools | May write to shared memory |
|---|---|---|---|
| COORDINATOR | Owns a plan run: sequencing, escalations, handoffs. The escalation target for blockers. | `remember` | DECISION, SUMMARY |
| REQUIREMENT_ANALYST | Classifies intake, asks ranked clarifications, writes fix/change/requirement specs. | `remember` | PROJECT_FACT, DECISION |
| CONTEXT_CURATOR | Queries the code index and research, reproduces defects, records project facts. | `remember` | PROJECT_FACT, SEMANTIC, EPISODIC |
| PLANNER | Splits approved work into modules, interfaces and a test plan. | `remember` | DECISION, PROCEDURAL |
| IMPLEMENTER | **The only role that changes code**, inside its granted paths. | `create_file`, `modify_file`, `apply_patch`, `run_tests`, `remember` | EPISODIC, PROCEDURAL |
| TESTER | Runs verification commands and reports evidence per criterion. | `run_tests`, `run_command`, `remember` | EPISODIC |
| REVIEWER | Reviews merged changes against the spec before a human decides; flags unmapped changes. | `remember` | DECISION, EPISODIC |
| DOC_GENERATOR | Writes the documents the artifact manifest selects. | `remember` | SUMMARY |

**Read tools** (every role): `read_file`, `list_directory`, `search_code`, `inspect_diff`, `find_symbol`,
`find_references`, `index_search`, `recall`.

COORDINATOR and DOC_GENERATOR do not get their own plan-task nodes (an empty coordinator step would only waste a
model call); they act on escalation and document generation.

## How an agent is chosen

1. The planner gives each plan task a role (e.g. the "fix" step is IMPLEMENTER).
2. `select_agent` picks the agent for that role: a **custom agent** of that role if the project has one (owners and
   admins create these on the Agents page with written or uploaded `.md` instructions), otherwise the
   **least-busy** active agent of that role, within the cap of at most 3 concurrent runs per project. The agent's
   role description and custom instructions go at the top of its prompt; instructions can shape how it works but
   can never add tools, paths or model classes, and are refused if they contain a secret.
3. `issue_task_grant` issues a **task-scoped grant** and writes an audit event. Authorisation comes from the human
   who approved the plan.

## Grants (least privilege)

| Limit | Default |
|---|---|
| Tools | the plan task's tools, intersected with the role's ceiling |
| Paths | the plan task's write paths only |
| Model calls | 20 |
| Tool calls | 100 |
| Central (cloud) tokens | 30,000 |
| Local tokens | 15,000 |
| Model classes | LOCAL and/or CENTRAL, checked against the routed model on every call |
| Lifetime | at most 2 hours; renewed for the same task when the worker claims work; a **revoked** grant is never renewed |

Owners and admins can also create and revoke grants manually in **Agents** (privileged: needs step-up).

## The execution loop (`worker.py`)

```
recover expired leases → claim one READY task → start agent_run → up to 6 steps:
    build bounded context (task, spec, previous tool output, memory hint)
    model returns {"actions":[{"tool","arguments"}...], "summary", "done"}
    each action → harness.run_tool (grant, path, lock, fence, budget re-checked)
→ verification command in the sandbox → REVIEW_REQUIRED
→ the run summary is saved as EPISODIC memory → agent_run ended
```

- Invalid JSON gets one repair attempt; tool argument errors are fed back to the model instead of crashing.
- Heartbeats every 20 s keep the 60-second lease alive during slow local-model calls (timeout 600 s).
- Agents never see raw secrets: tool output is redacted and bounded (3,000 characters per excerpt); persisted
  audit holds hashes only.
- Results pass between agents only through hash-checked **handoffs** (`agent_handoff`); a failed handoff is
  recorded as `HANDOFF_FAILED`.

### Watching an agent think

Each step is saved as an `AGENT_STEP` event: the agent's own summary of what it is doing (redacted, up to 2,000
characters), and for every action the tool, its target (a path, query or command, never file contents), the result
status and a short redacted result line. The workspace shows this live in the **agent activity** panel above the
chat (`GET /api/v1/tasks/{id}/agent-feed`, streamed over server-sent events with a polling fallback):

- a progress bar (steps done out of steps planned) and an elapsed timer;
- per step: the role, the model used and its token count, a collapsible "thinking" block with the summary, and one
  line per tool call (🔧 `read_file shop/cart.py` ✓);
- verification results and the merge (branch and commit);
- a **Not satisfied** button on every step, which records feedback with your reason.

The model's private reasoning (for example `<think>` blocks) is never stored or shown: what you see is the agent's
stated summary and its actual actions.

### Asking an agent directly

`@agent:<ROLE> <instruction>` in the composer runs one step for that role on the active task, and `/tool <name>
{json}` runs a single tool. Both go through the same grants, locks and budgets. See [HARNESS.md](HARNESS.md).

## Shared memory

Agents of a project share a **versioned memory** (`memory_entry` + `memory_version`):

- `remember(kind, text, source_refs)` writes a memory, allowed only for the kinds the role may write (table above).
- `recall(query)` searches it.
- Kinds: PROJECT_FACT, DECISION, PROCEDURAL, SEMANTIC, EPISODIC, SUMMARY (and PRIVATE_USER for a person's own notes,
  never visible to agents or other projects).
- History is never rewritten: a revision appends a version. When two entries about the same subject disagree,
  **both** become CONFLICTING until a human resolves it — the newest is not assumed correct.
- Every context packet (`build_context_packet`) includes relevant shared memory, so one agent's findings reach the
  others.

## Code index

`code_index.py` indexes the project repository when it is connected and on snapshots, incrementally by file hash:

- **Symbols**: Python via the `ast` module (classes, functions, methods, imports, calls); TypeScript/JavaScript,
  Go, Rust, Java and Markdown via patterns.
- **References**: a definition → usage graph (`code_symbol`, `code_reference` tables).
- **Chunks**: source split into searchable chunks (`context_chunk`) with full-text search.
- Secret-bearing files are never indexed or chunked.

Agent tools: `find_symbol(name)`, `find_references(symbol)`, `index_search(query)`. The index also powers
`locate` (stack-trace paths, named symbols, text search) and `impact` (what depends on a file), used by intake,
planning and the workspace chat.
