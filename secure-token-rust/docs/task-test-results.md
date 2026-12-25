# Verification record for the Secure-Token agent workspace

The Windows GNU debug build ran against a fresh PostgreSQL 18 cluster, Redis and Qdrant. The HTTP test fixture supplied fixed token counts, deterministic text and constant embeddings. No paid service was contacted. The task-flow tests use a separate organization from the original claim scenario.

| Check | Observed result |
|---|---|
| Locked workspace build, rustfmt and strict Clippy | Passed |
| Rust unit suite | 9 passed, 0 failed |
| Hosted Compose configuration | Validated with a placeholder database password, no container deployment |
| Dashboard and OpenAPI | HTML and new route served over HTTP, dashboard JavaScript parsed, browser interactions untested |
| Claim path | Existing duplicate claim, reviewer credit, audit, pause, resume, stream and reuse assertions passed |
| Reviewer isolation | Nonmember denied, requester self-review denied, incomplete checklist and stale artifact rejected |
| Requester decisions | Premature acceptance, reviewer acceptance and sharing on revision rejected |
| Revision | Two reported calls consumed 20 fixture tokens and 24,000 configured micro-units at rate 1,200 |
| Team handoff | Exactly one published decision, returned to the enrolled reviewer and delivered to a second alias |
| Private acceptance | No publication, 10 fixture tokens |
| Budget checks | Insufficient token and cost allowances both stopped generation before the fixture received a call |
| Owner-only reuse | Zero generation calls and zero task tokens, fresh verification required, failed review prevented acceptance |
| Commit advancement | Old task dispatch rejected, old decision excluded from search |
| Journal | 30 signed rows, net delta zero |

The task query returned the following final states, in order of recorded usage.

~~~text
state       publication  version  spent
accepted    published    2        20
accepted    private      1        10
ready       private      0         0
ready       private      0         0
revision    private      1         0
~~~

The two ready records represent a preflight denial and a stale commit. The last record is the reused artifact that failed independent review. All temporary processes were stopped by the harness.

The test covers state changes, authorization and context delivery. Both aliases use one scripted HTTP server. The amounts above are test inputs and internal accounting units. They do not measure model accuracy, satisfaction, production cost savings, hosted billing or research novelty.

See [the setup guide](agent-workspace.md) and the assertions in tests/task_flow.py, tests/e2e.py and tests/windows_integration.py.
