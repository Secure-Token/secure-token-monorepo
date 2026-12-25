# Requirement contracts and execution evidence

## Contract and execution lifecycle

Requirements capture the original work and agreed criteria. Draft with `POST /api/contracts` using `project_id`, nonempty `requirements`, and an array of 1–30 nonempty `criteria`. Review the returned `id`, `version` and `body_hash`. The author approves using `POST /api/contracts/{id}/{version}/approve` with `{"hash":"<body_hash>"}`. The Rust schema supports versioned contracts. Today the draft endpoint creates a new ID at version 1 and has no revision endpoint for an existing ID. Authenticated approval records the author, hash and version. A separate e-signature product, an automated requirement refinement UI, and full legacy task parity remain open.

Send the approved contract version and project headers on the covered model request. Preserve the response request ID and the Git branch where work is applied. Model inference alone cannot see later IDE edits or test output. An IDE bridge, a pipeline, a runner, or a developer must capture execution results explicitly.

## Snapshot V1

| Field group | Values |
| --- | --- |
| Identity | `schema_version: 1`, `commit_sha`, `captured_at` in UTC, and `artifact_hash` |
| Reproduction | `environment_hash` and `workload_hash` identify the same image/dependencies/toolchain and the same verification workload/fixtures on both sides |
| Outcomes | `build_passed` is true, false or null. `tests_passed` and `tests_total` are nonnegative counts. |
| Trace | `log_signatures` and `changed_paths` are arrays. Preserve source links and references to protected full logs and diffs when present. |
| Measurements | `cpu_millis`, `peak_memory_bytes`, and `latency_micros` are optional. Null means missing. Zero means measured zero. |

PRE is the base state before applying the proposed change. POST is the resulting state after applying it. Use pinned full commit IDs and equivalent test selections, inputs and execution limits. Keep a failed baseline as evidence. If no baseline exists, record the reason and handle the case through the coverage policy rather than creating a synthetic passing baseline.

The comparator requires schema version 1 on both sides, exact environment and workload hash matches, and equal test totals. It reports new build failure, lost test passes, newly seen log signatures, and signed POST-minus-PRE CPU, peak-memory and latency changes when both values exist. A mismatch makes this pair incomparable. In the reviewer path a comparable POST can override the submitted test fraction and assert the build-failed gate. Payable model/platform allegations without comparable evidence have confidence capped below the automatic decision threshold.

## Current evidence paths

| Path | Use and limits |
| --- | --- |
| `PUT /api/requests/{request}/snapshots/pre` and `/post` | The request owner attaches `SnapshotV1` JSON to a covered call. PostgreSQL stores one record of each kind. A repeat upload conflicts. A request with an external snapshot job cannot take this manual path. Submitted evidence should carry provenance and does not acquire trusted-executor status through upload. |
| `POST /api/requests/{request}/snapshot-jobs` | Requires `ST_SANDBOX_ENABLED=true` and a covered request. Send full commits as `before`, `after`, plus an approved `profile`. The API persists the job. The worker sends its structured spec to a configured HTTPS endpoint. |
| `PUT /api/requests/{request}/artifacts/{kind}` | With archive configured, store protected redacted JSON in `pre`, `post`, `response`, `diff` or `logs`. It returns the hash. This alone does not attach an authoritative comparable pair. |
| `POST /api/projects/{project}/memory` | Index a redacted readable evidence summary in the optional `snapshot` collection. Store the snapshot and source commit references alongside the summary. |

The worker holds a time-limited snapshot lease and allows up to three attempts. It sends the request ID as an idempotency key. It checks the approved commits and the returned pair's comparability before storing the evidence. A runner exists in [deploy/runner](../../deploy/runner/runner.py). Its deployment is unproven, and automatically generated vector summaries are pending. See the [external runner contract](../sandbox-runner.md) and [job storage](../../crates/st-store/src/snapshot_jobs.rs).

## Target verified capture and diagnostics

Use an independent isolated executor that resolves project IDs to approved repositories and profiles. It obtains only the scoped inputs needed for that run. Evidence includes commit IDs, image/workload digests, output hashes, start/completion status, and capture identity. Make raw logs available to authorized reviewers with redaction and bounded retention. Worker and model requests do not accept unrestricted execution instructions as evidence authority.

The evaluator should retrieve the approved contract, relevant observed changes, scoped usage, and matching snapshots. Run the pinned test workload and examine regressions against PRE, record changed-line static findings, compare behavior with the agreed criteria, and record semantic judgments with evidence citations and disagreement. Keep score, evidence completeness and cause as separate values. Missing artifacts, inconsistent signatures, absence of a baseline, conflicting findings and changed requirements require review. The current code prepares stored evidence and scores reviewer-supplied signals. Automated test/static/judge aggregation and automatic approval require this pipeline.
