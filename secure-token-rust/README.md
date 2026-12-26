# Secure-Token Rust workspace

## Default input compression

The Windows check script and Linux API image package [RTK OSS 1.4.0](https://github.com/rtk-ai/rtk/releases/tag/v1.4.0) alongside the API. For a manual Windows x64 Cargo build, run `./scripts/install_rtk.ps1` (add `-ProfileName release` for release builds). Keep the helper and its Apache license with the API executable. Cargo alone builds the fallback without downloading binaries.

All aliases share a gateway pass before reservation and dispatch, including streamed requests. Tool results of at least 256 bytes go through RTK pipe with command detection or automatic filtering. Valid JSON objects and arrays, user prompts, tool arguments and approved requirements are preserved. Summaries are lossy. Keep original tool logs for exact inspection. The gateway never executes command strings. Four concurrent filters and a 750 ms request deadline limit work. Without the helper, repeated adjacent lines can still be collapsed. A timeout leaves unfinished results intact.

The CLI and `X-Estimated-Input-Tokens-Saved` response header show the approximate reduction after memory insertion (serialized bytes divided by four). Provider usage remains authoritative. A short or plain prompt can save zero tokens.

When project memory is configured, chat and tasks select current-commit records under a default 4096-byte serialized record budget, excluding duplicate text from the same path. Tasks can set `memory_bytes` from 1024 to 32768. It cannot be turned off. Without the embedding provider or Qdrant, retrieval uses word search. See [collaborative memory](docs/handbook/team-memory.md). Sharing and response reuse remain opt-in. No global shell hooks, hosted RTK services or BUSL pipeline engine are installed.

The gateway serves the dashboard at `/`. See [features, access and limits](docs/dashboard/README.md), [operations](docs/dashboard/operations.md) and [walkthroughs](docs/dashboard/walkthroughs.md). The earlier console is at `/classic`.

Start with the [agent workspace and hosted deployment guide](docs/agent-workspace.md). The console now supports versioned artifacts, independent criterion review, requester feedback, cost limits and opt-in team publication. The no-charge integration suite uses HTTP fixtures.

Secure-Token proxies requests to registered open-weight model servers, meters usage, and supports contract-bound claims on a simulated token reserve. This workspace stages the Rust migration beside the original Python and TypeScript projects.

## Local development

Copy `.env.example` to `.env`, choose a local PostgreSQL password, and run `docker compose up --build`. Local Compose binds the console and gateway on `http://127.0.0.1:8080`.

See the [Windows pilot runbook](docs/windows-pilot.md) for the laptop deployment and VS Code setup.

Create the first organization with `docker compose exec api st-cli bootstrap --organization "Development"`. The command emits an organization ID, user ID, and a developer key once. Hold the key in a secret store or session environment. It grants that user organization admin access. Funding in this environment consists of simulated units.

Set `ST_MODEL_ORIGINS` to a JSON map from approved server origins to an environment secret name or `null`, for example `{"http://host.docker.internal:11434":null}` for a private local model adapter. Set a named secret as an environment injection for the API when an origin requires one. Register the server via `POST /api/admin/models` with its exact upstream model ID, alias, approved origin plus `/v1`, model quality and priority. OpenAI and Anthropic compatibility endpoints are mounted under both `/v1` and `/api/public/v1`.

For local CLI use, set `ST_API_KEY` and run `cargo run -p st-cli -- chat "Explain this diff" --model your-alias`. Use the same key in the console. The FAQ and setup behavior from the original gateway guide still apply to model reachability and explicit alias selection.

## Architecture

```mermaid
flowchart LR
  C[IDE, CLI or console] --> A[Axum gateway and API]
  A --> R[(Redis rate counters)]
  A --> P[(PostgreSQL requests, contracts and ledger)]
  A --> M[Registered open-weight model]
  P --> W[Claim worker]
  W --> P
  A --> Q[(Qdrant)]
  A --> E[Local or remote embedding service]
```

Postgres records scoped requests, pending spend reservations, response reuse, claims and the authoritative journal. A ledger transfer has a matching debit and credit and a unique event key. Claims are submitted against a completed, provider-metered request that used an approved contract. The worker compares uploaded PRE and POST snapshots and opens review. A different account with the reviewer role records the quality inputs and reason. For a covered failure, the API checks the credit cap and reserve before posting the transfer. The reserve path in this workspace is simulated and uses a single token denomination.

Redis Streams wakes workers after claim and snapshot submission. PostgreSQL holds the durable jobs and the workers scan them even if a wake notification fails. With an authorized external runner configured, the worker can reproduce a PRE and POST pair against a pinned workload. See [the runner contract](docs/sandbox-runner.md).

Qdrant defaults to disabled. For the optional memory service use the `memory` Compose profile, set `ST_QDRANT_URL=http://qdrant:6334`, and supply `ST_EMBED_URL`, `ST_EMBED_MODEL` and `ST_EMBED_DIMENSIONS`. Use `ST_EMBED_MODE=local` for Ollama's `/api/embed` endpoint or `remote` for an HTTPS OpenAI-compatible embedding service. Set `ST_EMBED_KEY` and `ST_QDRANT_API_KEY` via the service environment when needed. The memory API checks project membership and searches only the current project commit. When enabled it can supply redacted results as context for a project-scoped generation.

## Configuration and deployment

| Variable | Responsibility |
| --- | --- |
| `DATABASE_URL` | PostgreSQL application connection. Compose derives it from local Postgres settings. |
| `REDIS_URL` | Redis rate-limit connection. Compose supplies the service URL. |
| `ST_PUBLIC_URL` | Optional `https://` address other devices use. Invitation links and IDE settings show it. |
| `ST_BIND` | API listener. Local binary defaults to loopback, container to port 8080 on all interfaces. |
| `ST_MODEL_ORIGINS` | Operator-supplied allowlist of origins and corresponding `MODEL_KEY_*` names or null. |
| `ST_QDRANT_URL`, `ST_QDRANT_API_KEY` | Optional Qdrant gRPC URL and credential. |
| `ST_EMBED_URL`, `ST_EMBED_MODEL`, `ST_EMBED_DIMENSIONS`, `ST_EMBED_MODE`, `ST_EMBED_KEY` | Embedding location, backend, dimensions and optional credential. |
| `RUST_LOG` | Tracing filter. |
| `ST_OTLP_TRACES_URL` | Optional collector URL including the `/v1/traces` path. |
| `ST_SANDBOX_ENABLED`, `ST_SANDBOX_URL`, `ST_SANDBOX_KEY` | Enable snapshot submission, then configure the worker's external HTTPS runner and service credential. |
| `ST_ARTIFACT_BUCKET` | Optional private artifact/audit bucket. Configure the S3 client through its AWS environment variables or workload identity. |
| `ST_OAUTH_INTROSPECTION_URL`, `ST_OAUTH_ISSUER`, `ST_OAUTH_AUDIENCE`, `ST_OAUTH_CLIENT_ID`, `ST_OAUTH_CLIENT_SECRET` | Optional OAuth bearer introspection for authenticated management APIs. The model proxy requires a virtual key. |

The Kubernetes sample expects externally provided Postgres, Redis, and secret references. Set immutable image tags, configure TLS ingress and network policies, and run migrations using a deployment-controlled database identity before enabling multiple replicas. The Terraform skeleton describes private bucket defaults. The archive API uses create-only object writes with a tenant-scoped content hash. Configure retention and object lock at the storage layer when required by policy.

## Verification

Run `cargo fmt --all --check`, `cargo clippy --locked --workspace --all-targets -- -D warnings`, `cargo test --locked --workspace`, and `cargo build --locked --workspace`. For the integration check, install Python's `testcontainers[postgres]` in an isolated environment, run the debug build, and execute `python tests/e2e.py` with Docker running. The test starts PostgreSQL, Redis, Qdrant and a loopback model fixture. It checks request metering, a claim with snapshot evidence, review, atomic credit, and audit integrity. It reports median gateway overhead from paired loopback requests. [OpenAPI contract](docs/openapi.json)

To run against disposable services that are already running, set `ST_TEST_DATABASE_URL` and `ST_TEST_REDIS_URL`. Also set `ST_TEST_QDRANT_URL` to enable the retrieval, project isolation and commit-freshness assertions.

The Windows GNU build, rustfmt, strict Clippy and eight Rust unit tests passed. The integration scenario passed with PostgreSQL 18, Redis 7.2.14, Qdrant 1.20.0 and a loopback model fixture. An independently reviewed claim credited 10 simulated tokens. All 20 ledger entries summed to zero. The test also exercised live streaming, pause and resume, exact reuse, and scoped retrieval. Median added latency was 134 ms across five covered requests with retrieval enabled. This sample is a local measurement. Docker image builds and cloud deployment remain unverified.

## Phase 3 scope remaining

A gVisor, Firecracker or E2B executor must be supplied behind the external sandbox contract. Automatic tests, static checks and repeated judge aggregation still need to feed adjudication. Automatic claims that rest on independent evidence, fraud monitoring, external reconciliation, historical same-model pricing, compensating appeals, fully automated artifact capture, async embedding jobs, merge-webhook indexing and incremental reuse across commits remain open. The Rust migration has not ported the full original workflow harness, complete team administration, or provider portal. The OAuth integration expects tokens issued by a configured identity provider. Interactive sign-in is external. Queries are typed at runtime through SQLx, and the compile-time SQLx offline query catalog is pending.
