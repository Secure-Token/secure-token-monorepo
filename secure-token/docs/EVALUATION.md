# Task evaluation

> Merged from `feat/sandbox-image-and-checks` (2026-12-10) and adapted to model-written criteria.

Deterministic evidence decides measurable outcomes, the model only advises, and the backend hard gate decides the result.

## Declaring checks

Checks live in the requirement's `formal_spec_json`, keyed by criterion code, so approving the requirement approves how it is verified:

```json
{"evaluation_checks": {"AC-01": [
  {"type": "command", "tool_name": "run_tests", "arguments": {"arguments": ["-q"]}},
  {"type": "file_exists", "path": "src/app.py"}
]}}
```

- `command`: matched to a recorded `/api/tools/execute` call with the same tool and arguments (including any non-default timeout or working directory). The latest matching call counts.
- `file_exists`, `file_changed`, `file_unchanged`: read from the PRE/POST change manifest.

Every check on a criterion must pass for the criterion to pass.

Reviews saved through `POST /api/tasks/{id}/review/reevaluate` can set checks with an optional `evaluation_checks` field (same shape as above). The model rewrites the spec on every reevaluation, so its criterion codes can change: keys must be criterion codes of the **new** version, otherwise the request returns 422 naming the valid codes. Omitted or `null` keeps the previous version's checks for criteria that still exist, `{}` removes them, anything else replaces them. Malformed checks return 422. The saved checks are returned in `formal_spec_json.evaluation_checks` and are part of the requirement hash.

In the UI, the requirements review page has an "Evaluation checks" editor below the Markdown. Each check is one of Run tests, Run command, File exists, File changed or File unchanged. Run tests and Run command take an executable (optional for Run tests), arguments, an optional working directory and an optional timeout (1 to 900 seconds). The editor starts from the viewed version's checks. "Save edits and reevaluate" always sends the full `evaluation_checks` object, and sends `{}` when every check has been removed. Invalid checks block the save. Once the version is approved, its checks are shown read-only.

## Sandbox image

Commands run in Docker with `--network=none` and the workspace mounted read-only, using the image named by `ST_SANDBOX_IMAGE` (default `secure-token-sandbox:latest`). Build it with `docker build -t secure-token-sandbox:latest -f sandbox/Dockerfile .`; it adds the project's requirements (including pytest) to `python:3.11-slim`. If the image is not present, or `docker image inspect` fails, the sandbox falls back to `python:3.11-slim`. `run_sandbox` reports the image it used as `image` (not yet copied into tool output or audit rows).

## Order of work

Approve the requirement, take the pre-snapshot (`POST /api/tasks/{id}/snapshot`), change files through the tools, run the declared commands, then take the post-snapshot (`POST /api/tasks/{id}/snapshots/post`).

## Command results

| Observation | Criterion result |
|---|---|
| Exit 0 | `PASS` |
| Non-zero exit | `FAIL` |
| Exit 0 but the output summary reports failures | `CONFLICTING` |
| Timeout, command could not start, missing module, no tests collected | `INCONCLUSIVE` |
| Files changed after the run, or changed outside recorded tools | `INCONCLUSIVE` |
| Declared command never run | `NOT_ASSESSED` |

## Hard gate (mandatory and critical criteria only)

- Any `FAIL`: `FAIL`.
- Otherwise anything other than `PASS`, including a missing result: `INCONCLUSIVE`.
- All `PASS`: `PASS`.
- No evaluation rows, or no mandatory or critical criteria: `NOT_ASSESSED`.

## Model and manual input

- Qwen can never produce `PASS`. Without a declared check, its `PASS` or `FAIL` is recorded as advice and the criterion is `INCONCLUSIVE`.
- A response with a missing, repeated or unknown criterion, or one that breaks the schema, is rejected whole.
- `POST /api/evaluations` treats submitted statuses as claims: a reported `FAIL` is honoured, an unverified `PASS` becomes `INCONCLUSIVE`. Submitting `{}` re-evaluates from stored evidence.

## Audit

Each run adds new `evaluation_run` and `criterion_evaluation` rows and an `EVALUATION_COMPLETED` execution event (snapshots, manifest hash, tool operations, mutations, model, usage, errors). History: `GET /api/tasks/{id}/evaluations?user_id=...`.

## Known limitations

- A criterion with no declared checks can never `PASS`, so a review saved without checks evaluates as `INCONCLUSIVE` or `NOT_ASSESSED`.
- Reviews accepted through `POST /api/requirements/reviews/{id}/accept` do not carry checks; the version it creates has none, so checks must be added with a later reevaluation.
- If the sandbox image has not been built, the fallback `python:3.11-slim` lacks pytest and project dependencies, so test commands come out `INCONCLUSIVE`. The workspace is always mounted read-only.
- Changes made outside the tools make command results inconclusive.
- Secret redaction is pattern based.
- The model sees the change manifest and tool output, not file contents.
