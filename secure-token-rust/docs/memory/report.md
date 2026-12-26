# Collaborative memory: implementation report

26 December 2026. The feature is implemented and passes its tests on disposable PostgreSQL 16, Redis and Qdrant 1.20.0. The language model and the embedding model in those tests are small local fixtures. It has not run with the pilot's real models and has not been installed on the pilot. Those gates are listed as unknown below, so this is not a claim of completed acceptance.

## Checkout

| | |
| --- | --- |
| Selected | A fresh clone of `Secure-Token/secure-token-monorepo`, branch `feature/complete-project-implementation` from `main` at `e913e1f` |
| Why | `main` holds the merged dashboard (PR 2) and protected work (PR 3). The uploaded copy has no Git history, and the laptop folder is the working folder those changes came from |
| Left alone | The uploaded copy, the laptop's working files and the pilot |

## What was added

| Area | Files |
| --- | --- |
| Schema and backfill | `migrations/0007_scoped_memory.sql` |
| Permissions, documents, queue, sync, search | `crates/st-store/src/memory/` |
| Embedding, ranking, indexing jobs | `crates/st-memory/src/{lib,scoped,jobs}.rs` |
| Memory before every model call, API, webhook | `crates/st-gateway/src/{prepare,memory_routes,repository,lib,tasks}.rs` |
| Sync from `main` | `scripts/memory_sync.py`, `scripts/task_bridge.py` |
| Dashboard | `dashboard/app/{documents,context,memory,tasks,projects,people}.js` |
| API description | `docs/openapi.json` |
| Tests | `tests/{memory_flow,memory_benchmark,upgrade_flow}.py`, `tests/memory_walkthrough.cjs` |
| Guides | [How it works](../handbook/team-memory.md), [operations](operations.md) |

## Decisions

- **PostgreSQL decides.** One SQL function answers "may this person read this", from live memberships. Every list, search, open and send uses it. Qdrant proposes candidates only within allowed audiences, and PostgreSQL checks each again.
- **Administrators get no exception.** They can add themselves to a team, and that is audited.
- **Permission before ranking.** Text a person may not read is excluded before the nearest matches are chosen, so it cannot push out an answer.
- **One ranking across all scopes.** The first version ranked each scope separately and got 120 of the study's 128 cases right. Merging by score gives 128.
- **Project memory comes only from `main`.** After the first sync, nobody can write it by hand. A webhook only announces a commit.
- **Drafts inherit their sources.** Anything generated has the audience of everything it was built from.
- **Tasks leave personal notes out** unless the requester includes them, because others review the result. IDE requests include them.
- **Requests without a project** still work and are marked `unscoped`, so existing IDE setups keep working. `ST_REQUIRE_PROJECT=true` refuses them.

## Storage and permissions

| Data | Store | Reads | Creates | Approves | Deletes |
| --- | --- | --- | --- | --- | --- |
| Project memory | PostgreSQL, Qdrant | Project members | Administrator, by sync from `main` | Review and merge in GitHub | Replaced by the next commit |
| Team document | PostgreSQL, Qdrant | Team members | Team members except viewers | Team lead, not the author | Creator or approver |
| Group document | PostgreSQL, Qdrant | Group members | Group members except viewers | Another group member | Creator or approver |
| Personal note | PostgreSQL, Qdrant | Owner | Owner | Not needed | Owner |
| Copy for a wider audience | PostgreSQL, Qdrant | New audience, after review | Someone who can read the source | Another member of the source | Creator or approver |
| Task draft | PostgreSQL | Those who may read every source it used | Requester's run | Independent reviewer, then requester | Kept with the task |
| Summary for reviewers | PostgreSQL | The task's reviewers | Requester | Not needed | Kept with the task |
| Saved answer | PostgreSQL | Those who may read every source it used | Request owner accepts it | Request owner | Dropped when a source changes |
| Record of what a request used | PostgreSQL | The person who made it. Titles only while still readable | Service | Not needed | After 90 days, or with the task |
| Recent searches | Redis | Service only, identifiers only | Service | Not needed | After 60 seconds |

## Requirements and evidence

"Met" means a test exercised it on the real service and real stores, with fixture models. The part names are those of `tests/memory_flow.py`.

| | Requirement | State | Evidence |
| --- | --- | --- | --- |
| 1 | Two teams in one project stay separate | Met | separation |
| 2 | Removal takes effect at once, also during a stream | Met | revocation; browser |
| 3 | Private memory is private, also from administrators | Met | privacy; browser |
| 4 | Documents exist and are found before any task | Met | separation; browser |
| 5 | Preparation happens first, in order, and is traceable | Met | memory_first, tasks; browser |
| 6 | Closer but forbidden or obsolete text never hides the answer | Met | ranking, eligibility |
| 7 | Answers cite the exact commit | Met | main_sync. Citing depends on the real model: unknown |
| 8 | One acceptance saves each outcome once | Met | tasks |
| 9 | Sync survives late, repeated, lost and forged events, renames, squashes and rewrites | Met | main_sync |
| 10 | Restarts, repeated jobs, a lost vector store and a changed embedding model settle correctly | Met | recovery, main_sync |
| 11 | Corrections and deletions reach copies, vectors and saved answers | Met | lifecycle |
| 12 | No leaks, spoofed scopes or obeyed instructions from stored text | Met for the service | tasks, failures. How a real model treats hostile text: unknown |
| 13 | Outages are shown and degrade as designed | Met | failures; browser |
| 14 | Every route that generates text prepares memory | Met | memory_first, tasks. Requests without a project are marked, or refused by setting |
| 15 | Complete walkthrough in a browser, desktop and phone | Met | 7 journeys in Chromium |

Not yet shown:

| Gate | State | What is needed |
| --- | --- | --- |
| Answer quality with the pilot's Ollama model and real embeddings | Unknown | A trial on the pilot |
| Cline in VS Code, and a second device over Tailscale | Unknown | The pilot and a second device |
| Docker images build with this change | Unknown | A Docker engine. The Dockerfiles did not change |
| Upgrade of the pilot's own data | Unknown | A rehearsal on a copy of its backup. The rehearsal here used data written by the previous version |
| These tests in GitHub Actions | Unmet | CI runs lint, unit tests and `e2e.py`. The memory suite is not wired in |

## The 128 cases

`experiments.py` from the research documents was run unchanged. Filtering by permission and version before choosing the nearest match answers 128 of 128; filtering afterwards misses 46. The same 128 cases were then loaded into this service: 128 correct, 0 private texts disclosed, 0 obsolete texts used, 0 answers missed. The cases are synthetic. They show that the rule is applied, not how good a real embedding model is.

## Benchmark

`tests/memory_benchmark.py`, release build, generated data: 410 documents in 460 versions, of which the asker may read 210. 200 questions have an answer and 40 do not. For every answerable question another team holds a rival statement. One machine with 4 virtual CPUs at 2.3 GHz ran everything. Embeddings are hashed words with 256 dimensions; context budget 4096 bytes. Fixture models answer almost instantly, so real preparation takes longer by the time of one embedding call.

| Measure | Result |
| --- | --- |
| Correct text among the first 1, 5 and 10 results | 200 of 200 each. Easy for word matching, so not a quality claim |
| Results with another team's or superseded text | 0 |
| Choosing the nearest first and filtering afterwards | Would miss 134 of 200 |
| Correct text present in what the model received | 100 of 100 |
| Unanswerable questions for which no evidence was sent | 0 of 40. The nearest text is always included, so abstaining is left to the model |
| Context sent | Median 3451 bytes, about 863 tokens; largest 3596 bytes |
| Embedding calls | 100 for 100 new requests, 0 for the same requests within a minute |
| Preparation time, one request at a time | 24.0 ms median, 25.8 ms at the 95th percentile, 200 samples |
| Preparation time, eight at a time | 69.1 ms median, 86.5 ms at the 95th percentile, 200 samples |
| New document searchable by meaning | 1005 ms median, 1027 ms at the 95th percentile, 10 samples |
| Requests allowed after removal | 0 of 20. Refused in 1.8 ms median |

Not measured: whether a real model's answers are supported by their sources, and how often it says it does not know. That needs a real model.

The benchmark ran before the last fix, which only changes what is queued when the service starts.

## Real repository

The sync was run on this repository at `e913e1f` against a disposable service. It indexed 103 files, left out 11 and switched after 6.6 seconds. Searches for "one hour acceptance window" and `verify_audit` returned the right files with their commit.

## Checks run on the final code

| Command | Result |
| --- | --- |
| `cargo fmt --all --check`; Clippy with warnings denied | Passed |
| `cargo test --locked --workspace` | 35 passed |
| `tsc` strict check of the dashboard | Passed |
| `tests/memory_flow.py`, in two parts | All parts passed |
| `tests/memory_flow.py --browser` | 7 journeys passed |
| `tests/browser_flow.py` | 10 passed |
| `tests/e2e.py`, `console_flow.py`, `work_flow.py` | 6, 10 and 6 passed |
| `tests/upgrade_flow.py` | 3 passed. Migration and first start took 0.5 s. The previous version refuses the new schema and works on the restored backup |

`console_flow.py` failed once because the service did not start within 20 seconds while four suites started together. The cause was not found. It passed on every later run, including four copies at once.

## Problems the tests found, now fixed

- Decision notes carried over from the previous version could not be searched.
- A weaker project result could outrank a better team note.
- After losing the vector store or changing the embedding model, synced files and personal notes were not indexed again.
