# How Secure Token keeps model tokens down

This answers three questions: where snapshots, memory and caches live; how large repositories and documents
are read without pasting them into prompts; and what each task actually sends to a model. Measured results are in
[TOKEN_BENCHMARK.md](TOKEN_BENCHMARK.md).

## 1. What is stored, and in what form

| What | Where | Form |
|---|---|---|
| File contents | `.st_blobs/<sha256>` | Content-addressed blobs, stored once per distinct content (deduplicated per project and data class). |
| Snapshots | `project_snapshot.manifest_json` | A path → sha256 list plus a root hash. A snapshot points at blobs; it never copies file bytes. |
| Code index | `index_file`, `index_chunk`, symbols, references | Files are split into chunks of about 60 lines at symbol boundaries, with Postgres full-text search. Indexing is incremental: an unchanged (path, sha) keeps its chunks, and only changed files are re-chunked. |
| Shared memory | `memory_entry` + `memory_version` | Versioned facts, decisions and run summaries; history is never rewritten. Same-subject disagreements become CONFLICTING and are left out of packets until resolved. |
| Context packets | `context_packet` (+ blob) | The rendered context for one step, with a manifest of every item and why it was chosen. |
| Packet cache | `retrieval_cache` | Keyed by every input version (requirement, snapshot, index and policy versions, ACL, model, stage, query). Valid for 24 h. |

The packet cache **validates itself**: every lookup recomputes a hash over the sources that are eligible *now*
(memory included), and a cached packet is used only if that hash still matches. A memory write therefore never
serves stale context, even without the project-wide wipe that memory writes also trigger. That wipe costs only
database work, not model tokens: a cache hit saves building the packet, not sending it.

## 2. Reading large repositories and documents

A model never receives "the repository". Each step gets one **context packet**, built by ranking chunks
(lexical relevance, explicit paths, symbol names, dependencies, past usefulness) and filling a hard budget:

- **Budget:** 4,000 tokens for a local model, 8,000 for a cloud model (12,000 with a planner justification).
- **Sections:** the budget is split as Requirement 20%, Decisions 10%, Source 50%, Dependencies 10% and
  Task state 10%.

Memory therefore **cannot grow a prompt**: however much a project has remembered, it competes for at most its
section's share, and superseded or conflicting entries are excluded. An agent that needs more reads it on
demand with `read_file`, `find_symbol`, `find_references`, `index_search` or `recall`. Each tool result shown to
the next step is capped at 3,000 characters, and only the last three results are kept.

## 3. What each step costs (lean execution)

Measuring the live pipeline showed that most tokens went to steps whose work needs no model. Lean execution
(`src/st_app/lean.py`, on by default; `ST_LEAN_EXECUTION=false` restores the old behaviour for A/B runs) changes
this:

| Step | Before | Now |
|---|---|---|
| Discover / research | A read-only agent loop (up to 6 calls, each resending the packet) | **No model call.** The real test command reproduces the failure; the failing tests, assertion messages, project frames and the files the planner localized go to the implementer as a structured handoff (at most 6 short lines). |
| Implement | Agent loop; the agent had to run the tests itself and then say "done" | Agent loop, but after any edit the step's own check runs at once. A pass ends the loop, so there are no "run the tests" or "I'm done" turns. A fail is shown to the agent in the same attempt instead of a retry that rebuilds the context. The passing run is reused as the verification evidence. |
| Review | An agent loop with the full packet | **One compact call:** the merged diffs and the acceptance criteria. |
| Verify | An agent loop | **No model call.** The verification command runs, and its evidence is recorded. |

Unchanged:
- Every step still gets an agent run, a grant check, audit events, handoffs and verification.
- Model output still never decides success: tests and review do.

Each agent step's audit event now records `prompt_layers`: the estimated tokens in its persona, packet, task and
tools, handoffs, history and latest tool output, so you can see where tokens go.

## 4. Across steps and tasks

- **Handoffs, not transcripts:** a step passes on short structured findings (at most 64 KB, at most 3 hops), never
  its conversation.
- **Prompt order is cache-friendly:** the stable parts (persona, packet, task, tools) come first and the changing
  parts (history, latest output) last.
  - Ollama keeps the model loaded between steps (`OLLAMA_KEEP_ALIVE`, default 30 minutes), so the shared prefix
    stays in its KV cache.
  - Providers with automatic prefix caching (DeepSeek, Gemini, OpenAI) bill that prefix at a discount. Cached
    input tokens are recorded separately (`cached_input_tokens`, including DeepSeek's `prompt_cache_hit_tokens`).
- **Thinking models:** with `OLLAMA_THINK=true`, structured calls now get `OLLAMA_THINK_TOKENS` (default 4,096) on
  top of the answer budget. Before, qwen3's reasoning used up the whole budget and every JSON reply was cut off.
  Thinking multiplies output tokens; leave it off unless you need it.
