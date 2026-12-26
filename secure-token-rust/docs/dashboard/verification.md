# Verification

This page records the dashboard as first delivered. Results for collaborative memory, including a new run of these suites, are in the [memory report](../memory/report.md).

Run on 25 December 2026 on Linux with disposable PostgreSQL 16, Redis 7 and Qdrant 1.20.0. The model and embedding servers were local fixtures, so nothing here measures a real model.

| Check | Result |
| --- | --- |
| `cargo fmt`, Clippy with warnings denied, locked build | Passed |
| `cargo test --locked --workspace` | 14 passed (11 before this change) |
| `tests/e2e.py`, which includes `task_flow.py` | Passed. One assertion now reads the old console at `/classic`. One run failed with 429, because the test polled a claim fast enough to use up its own key's 30 requests a minute. It now polls once a second. The limit was not changed |
| `tests/console_flow.py` | 10 groups passed |
| `tests/browser_flow.py`, Chromium, three signed-in people | 9 journeys passed, with no script errors |
| Type check of the dashboard modules | Passed |
| Upgrade of a database written by the previous binary | Every existing row and column unchanged, checksums of migrations 1 to 4 unchanged, second start clean |
| Previous binary on the upgraded database | Refuses to start |
| Previous binary after restoring the earlier dump | Starts, and the ledger rows are present |

## Acceptance gates

| Gate | State |
| --- | --- |
| Existing data survives the migration | Passed on a database written by the previous binary. Pending on the pilot's own data |
| Two people are attributed separately | Passed |
| Cross-organization, cross-project and revoked access is denied | Passed |
| Invitations expire, work once and cannot create an administrator | Passed, including a six-way race |
| Keys are shown once, stored hashed and stop at once when revoked | Passed |
| IDE setup | Gateway side passed. Cline in VS Code pending |
| Generation, streaming and tool calls | Passed through the gateway with a fixture. Pending with the pilot's model |
| Concurrent reservations stay within limits | Passed with eight at once |
| Usage totals agree with the ledger | Passed in eight groupings |
| Private and group notes stay private, also from administrators | Passed |
| No keys or upstream addresses in pages, storage or member responses | Passed for the cases tested |
| Outages are shown as outages | Passed for the gateway and embeddings |
| Conflicting task versions are refused | Passed |
| Claim rules and a single settlement | Passed, including a five-way race |
| Git metadata is not presented as executed tests | Passed. Real execution is pending a runner |
| Docker images build with this change | Pending. No Docker engine was available |
| A second physical device over Tailscale | Pending |

## Run it again

Use empty, disposable services. Never point these at the pilot database.

```text
cargo build --locked --workspace
ST_TEST_DATABASE_URL=... ST_TEST_REDIS_URL=... ST_TEST_QDRANT_URL=... python tests/console_flow.py
ST_TEST_DATABASE_URL=... ST_TEST_REDIS_URL=... ST_TEST_QDRANT_URL=... python tests/work_flow.py
ST_TEST_DATABASE_URL=... ST_TEST_REDIS_URL=... ST_TEST_QDRANT_URL=... python tests/browser_flow.py
tsc --noEmit --checkJs --allowJs --strict --noImplicitAny false --target es2022 --module es2022 --lib es2022,dom,dom.iterable dashboard/app/main.js
```

Each suite needs its own empty database, and `psql` on the path. The browser suite also needs Node with Playwright and Chromium.
