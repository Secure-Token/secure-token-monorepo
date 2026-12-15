# Team memory, vectors, and GitHub synchronization

## Three storage roles

| Dataset | Location | How a teammate uses it |
| --- | --- | --- |
| Source, commits, branches, PR discussions | Git and GitHub | Review the original changes and resolve conflicts through the usual branch and PR workflow. |
| Redacted project text, scope, commit and hash | PostgreSQL `memory_records` | Read the human-readable matched text and correlate it with the file path and exact Git commit. |
| Embedding and filtered lookup payload | Qdrant | Find related content semantically. The vector is numeric. The API returns the authorized text, not the vector. |

`context` maps to `team_context` and carries decisions, requirements or conversation excerpts. `code` maps to `code_chunks` and requires one of `rust`, `java`, `typescript`, `tsx` or `python`. `snapshot` maps to `snapshots` and can hold searchable summaries of evidence. `model` maps to `model_registry` for searchable model notes. PostgreSQL model registration still drives routing. Snapshot evidence and its vector summary are different records. Attaching PRE/POST evidence does not automatically embed it in the pilot.

## Index and retrieve

1. Authenticate as a project member. The service loads the project's current commit. Client-supplied organization, project or Git metadata cannot bypass memberships.
2. Submit a safe excerpt, optional repository-relative path, and the collection. Files representing environment credentials, private keys or Git internals are filtered. The service redacts recognized secret shapes before hashing, indexing, or embedding. Treat the redactor as a filter for known patterns and inspect sensitive input at the source.
3. Tree-sitter splits supported source by named nodes. Plain text and large pieces split along UTF-8 boundaries. PostgreSQL stores redacted chunks and content hashes. The embedding backend projects each record to Qdrant with org, team, project, commit, time and access scope payload. A projector failure after the PostgreSQL write can leave missing vectors. Retry the same scoped content and check returned IDs through search.
4. Search limits request size and result count. Qdrant dense retrieval filters on all tenant/project keys and the exact current commit. PostgreSQL lexical retrieval uses the same scope. Reciprocal-rank fusion combines the candidate lists, and PostgreSQL rehydrates only permitted records. Scores are fused ranking values rather than calibrated confidence. A hit includes ID, text, path, commit and score.
5. A scoped generation queries code for up to three hits and context for up to two hits using the last user message. It injects excerpts as explicitly untrusted reference data when both searches succeed and at least one hit exists. Use the returned provenance to check the source. A cold or unavailable embedding backend can lead to generation without added context in the current gateway. A successful generation alone does not prove retrieval.

### Request shapes

```text
POST /api/projects/{project}/memory
{"collection":"context","path":"README.md","text":"The active implementation lives in secure-token-rust."}

POST /api/projects/{project}/memory/search
{"collection":"context","query":"Where is the active implementation?","limit":3}

PUT /api/projects/{project}/commit
{"expected":"<old full 40-character SHA>","commit":"<new full 40-character SHA>"}
```

In the current API, indexing stamps the project's **current** commit and head advancement is a compare-and-set. Existing search cannot stage a future commit or pin a caller-selected branch. For an explicit pilot update, prepare redacted input for the new commit, coordinate a short indexing window, advance with the expected old SHA, index against the new head, and verify results for the new SHA. While indexing is incomplete, the new head can have sparse context. Old records stop matching current-commit queries. This behavior does not physically delete old vectors.

## Exact response reuse

Exact request reuse lives in PostgreSQL `response_cache`. The versioned identity includes the canonical generation payload after contextualization, tenant/team/project, current commit and contract identity. Capture or reuse requests can stage cache candidates for supported complete generation shapes. The request owner explicitly accepts the response before eligible reuse via `POST /api/requests/{id}/accept`. A hit avoids the model call and has zero upstream usage. A similar vector hit only injects context and still calls the model. Claims can invalidate affected cached responses. Inspect both `x-team-memory` and usage in end-to-end tests.

## Target GitHub sync

Design the integration around an authenticated repository installation and a durable delivery inbox. Validate the webhook signature and repository mapping, deduplicate on delivery ID, and fetch only authorized content by immutable commit. Treat GitHub comments, repo text and agent summaries as untrusted data. Record paths changed, renamed and deleted. Index only changed chunks while ensuring unchanged content stays available in the new commit projection. Record model and embedding versions so re-embedding can be planned.

A staged projection needs a job state, an explicit target commit, and a readiness marker. Advance the shared head only after the projection for that commit passes freshness and access checks, using compare-and-set to handle out-of-order deliveries. Tombstone deleted paths or exclude them through the new manifest. A branch overlay should be project-scoped and visible only to authorized readers. A merge or a rebase changes the exact source revision. Never resolve conflicting code edits by modifying vector data. Use Git branches and PRs for that.

Acceptance tests should replay a GitHub delivery, test two events out of order, rename and delete a file, and validate access denial from another tenant. Pin a Cline request to the intended shared baseline or overlay once the branch mechanism is implemented. Today the pilot tracks a single current commit and requires explicit updates.
