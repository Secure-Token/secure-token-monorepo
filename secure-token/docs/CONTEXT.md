# Context: how it is stored and retrieved

Models only see what goes into the prompt, and every token sent to a cloud model is paid for. Secure Token never
sends a whole repository. Instead it stores the project as small, versioned, searchable pieces. For each model call
it builds a **context packet**: the few pieces that matter for this step, within a fixed token budget. This page
explains what is stored, how a packet is built, and why it is efficient. The code is in `context_service.py`,
`code_index.py` and `memory.py`.

## What is stored

| Store | What it holds | Table(s) | Written when |
|---|---|---|---|
| Content blobs | Exact bytes of files, documents and uploads, named by their SHA-256 | `.st_blobs/` on disk, `artifact_blob` | A file is indexed, uploaded or produced |
| File index | One row per tracked file: path, language, size, hash, commit | `repository_index_file` | Project connected; each snapshot (incremental) |
| Chunks | Files split into ~60-line pieces at symbol boundaries, each with its own hash and token count | `context_chunk` | With the file index |
| Symbols and references | Functions, classes and methods, and what imports or calls what | `code_symbol`, `code_reference` | With the file index |
| Shared memory | Facts, decisions and procedures agents and people recorded, each with versions and a data class | `memory_entry`, `memory_version` | An agent or person calls `remember` |
| Requirements and decisions | The approved spec, acceptance criteria, answered questions | `requirement_version`, `acceptance_criterion`, … | Intake and review |
| Task inputs | Attached files and @-tagged paths | `task_input` | You attach or tag |
| Packets | Which pieces were sent to which call, with their hashes | `context_packet`, `context_packet_item` | Each packet build |
| Retrieval log and cache | Every candidate, its score and why it was kept or dropped; a 24-hour cache of finished packets | `retrieval_run`, `retrieval_item`, `retrieval_cache` | Each packet build |

The index is **incremental**: a file whose path and hash are unchanged keeps its rows and chunks. Only changed
files are re-chunked, and deleted files are marked superseded (never silently removed). Files over 512 KB, binary
files, secret files (`.env`, keys) and build output (`node_modules`, `dist`, `.venv`, …) are not indexed.

## How a packet is built

```
request (task, step, query, tagged paths, model locality and window)
   │
   ├─ 1. Access filters ─ membership/agent grant, data class vs. model locality, stale or superseded items
   ├─ 2. Candidates ───── tagged paths, files located by the spec, symbol and path matches, lexical (full-text)
   │                      matches, requirement/AC/decision items, memory entries, task inputs
   ├─ 3. Rank ─────────── score = 0.35·path_symbol + 0.25·lexical + 0.20·authority_freshness
   │                              + 0.10·dependency + 0.10·usefulness
   ├─ 4. Deduplicate ──── one copy per content hash; the most authoritative source wins
   ├─ 5. Budget ───────── packet cap, then a share per section; weak source chunks dropped
   └─ 6. Pack ─────────── fixed section order, each item cited as [ref] with path, revision and hash
```

1. **Access first.** Filters run before ranking, so an item you may not see is never even scored. Restricted and
   sensitive items never go to a cloud model; they are only used with the local model.
2. **Candidates.** Paths you @-tag, and files the spec located (for example the file in a stack trace), are always
   candidates. The rest come from symbol and path matches against the query, PostgreSQL full-text search over
   chunks, and the dependency graph (files that import or are imported by the located files).
3. **Ranking.** Each candidate gets five features between 0 and 1:
   - **path_symbol**: the path or a symbol name matches what the step is about;
   - **lexical**: full-text relevance;
   - **authority_freshness**: an approved requirement beats a draft, and the current revision beats an old one;
   - **dependency**: it is directly connected to a located file;
   - **usefulness**: it was actually used in earlier successful steps.
4. **Deduplication.** The same content reached two ways (say a chunk and a memory that quotes it) is kept once.
5. **Budget.** The packet cap depends on the model:

   | Model | Cap | Also limited to |
   |---|---|---|
   | Local | 4,000 tokens | 15% of its context window |
   | Cloud | 8,000 tokens (12,000 when the planner justifies a complex step) | 20% of its context window |

   The cap is then shared by section: **requirements 20%, decisions 10%, source code 50%, dependencies 10%, task
   state 10%**. Unused share flows to items that only missed their section budget. Source chunks whose score is
   below 0.04 are dropped even if there is room, because weak context costs tokens and distracts the model.
6. **Packing.** Sections are written in a fixed order, each item with a citation the model can refer to. The packet
   is stored with every item's hash, so you can later see exactly what a model was shown.

Every candidate, kept or dropped, is logged in `retrieval_item` with its score and the reason (for example
`OVER_SECTION_BUDGET`, `TOKEN_BUDGET`, `DATA_CLASS`, `STALE`).

## Why this keeps token use low

- **Only relevant pieces travel.** A FIX step typically sends the located function, its callers and the acceptance
  criteria: a few thousand tokens, not the repository.
- **Symbol-level chunks.** Chunks follow function and class boundaries, so a hit brings the whole function and
  nothing around it.
- **One packet per agent run.** The worker builds the packet once and reuses it for every step of that run. It is
  placed first in the prompt and never changes during the run, so providers' prompt caches (Anthropic, OpenAI and
  Ollama's KV cache) can reuse it. Only the short, changing tail (the latest tool results) is new on each step.
- **Tools instead of dumps.** Agents are told to use `find_symbol`, `index_search` and `recall` before reading whole
  files, and tool output shown back to the model is redacted and truncated.
- **Cache.** An identical request (same task, requirement hash, snapshot hash and query) within 24 hours reuses the
  finished packet (`CACHE_HIT`), provided none of its source hashes changed.
- **Shared memory.** What one agent learns ("the price comes from the API as a string") is stored once with
  `remember`. Later agents `recall` it instead of re-reading the files to rediscover it.

The **Usage & spend** page shows the exact tokens each call used, as reported by the provider. Estimates are only
used to size a packet before the call; they are never shown as usage.
