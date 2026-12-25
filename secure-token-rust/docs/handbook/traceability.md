# Feature coverage and verification

## Evidence levels

**Implemented** means the Rust source provides the stated behavior. **Verified** describes an observed local test or pilot run. **Partial** means some behavior exists and the cited gap remains. **Design** means the available references describe an intended feature. Legacy functionality applies to its own app unless a Rust port is identified.

| Area | Rust state and verification | Full product gap |
| --- | --- | --- |
| R1. Virtual keys and identity | Implemented. Pilot verified endpoint protection and admin-only member funding. Keys are hashed, scopes are checked, optional OAuth is supported for management. | Interactive identity provider, ownership onboarding, role lifecycle and legacy identity migration. |
| R2. Compatible model gateway | Implemented. OpenAI-style streaming and usage were observed against Ollama. Protocol fixtures cover compatibility. | Test the actual Cline workspace and supported alternate agents and upstream stream variants. |
| R3. Routing and provider supply | Implemented alias registration, fallback and session hysteresis. Ollama pilot verified. | Availability surveys, stable provider pricing, task performance feedback and larger-scale model-host comparison. |
| R4. Limits and metering | Implemented reservations, rates, provider usage, fallback and transactional debit. Pilot inference and starter balance tests passed. | External invoice reconciliation, full price/version capture, policy controls in administration UI. |
| R5. Ledger and audit | Implemented tenant-scoped audit chain and atomic transfer. Fixture settling 10 credits maintained balanced postings. Optional archive has an in-memory test. | Production immutable retention, operational restore exercise, compensation and priced subledgers. |
| R6. Shared memory and reuse | Implemented hybrid project search, commit provenance and accepted exact reuse. Fixture covers exact zero-token reuse and project/commit scope. Pilot found and used context. | GitHub webhooks, staging/retry/out-of-order materialization, per-branch overlays, stronger degraded-context visibility. |
| R7. Evidence and insurance | Partial. Rust supports approved contracts, PRE/POST uploads, worker evidence preparation, independent reviewed credit and appeal intake. | Trusted external executor, automated evidence and adjudication, historical same-model pricing and compensation. |
| R8. Model availability and latency | Partial. Laptop host, Docker and private HTTPS exercised. Fixture latency measured. | Remote second-device, workload-specific performance, capacity, uptime and cloud validation. |
| Workspace/agent orchestration | Partial. Rust accepts IDE/CLI requests. Python legacy has a richer harness, approval and tools workflow. | Port authorized execution and Git integration plus automatic requirements review. |
| Analytics and deployment | Partial. Dashboard/usage/quality/search, OTLP and container deployment exist. Kubernetes and Terraform templates exist. | Production deployment, structured support indicators, measurable model feedback and broader portal parity. |

## Recorded verification

- Rust migration checkpoint. Windows GNU workspace build, formatting, strict Clippy and eight Rust unit tests passed. The integration run used PostgreSQL 18, Redis 7.2.14, Qdrant 1.20.0 and a loopback model fixture. A reviewed claim credited 10 simulated tokens, the signed sum of 20 ledger entries was zero, and median added latency was 134 ms across five paired covered requests with retrieval. These are fixture observations, independent of real model latency. [Rust verification notes](../../README.md)
- Windows pilot on 15 December 2026. Docker API/worker images built and services started. Readiness returned 204 through private HTTPS from the host, and unauthenticated model discovery returned 401. Scoped model streaming with local Ollama returned the indexed source path and 193 measured tokens on a warm retry. One preceding request returned text without the expected project context. The result indicates that retrieval degrades separately from inference.
- Team provisioning pilot. A disposable verification organization was used to check a 10,000-token starter wallet, rejection of negative balances, duplicate creation conflict, developer denial of admin funding, and audit verification. A separate pilot developer account received a 25,000-token simulated starting wallet with its key encrypted for the local Windows user.
- Cline was installed. An in-editor task remains unverified because the observed monorepo window still displayed Restricted Mode. The private route was tested from the host laptop. A teammate on a second authorized machine must validate the full remote path.
- Cloud and live runner deployment remain unverified. Existing CI definitions describe intended checks. They do not establish the outcome of a particular remote workflow run.

## Repeatable verification commands

Run from `secure-token-rust`, substituting your installed toolchain if using bundled tooling.

```text
cargo fmt --all --check
cargo clippy --locked --workspace --all-targets -- -D warnings
cargo test --locked --workspace
cargo build --locked --workspace
python tests/e2e.py
```

The Python E2E requires `testcontainers[postgres]` and Docker unless explicit disposable database/Redis service URLs are provided. Provide `ST_TEST_QDRANT_URL` for vector assertions on a bring-your-own test stack. Do not point disposable testing at the only pilot database. The [fixture](../../tests/e2e.py) checks request, metering, snapshots, reviewer, credit, audit, pause/resume, streaming and accepted response reuse.

## Milestones to complete the product

1. **Team pilot acceptance.** Verify a second authorized client, each project role and Cline custom headers. Capture sanitized request IDs, exact current SHA, memory provenance, billed and measured values, and seconds-to-first-token. Exercise retrieval-unavailable and safe retry behavior.
2. **GitHub-backed memory.** Add installation identity, delivery validation, a durable inbox, per-commit staged indexing and atomic head promotion. Test backfill, delete/rename, replay, cross-tenant permissions and two concurrent branches.
3. **Trusted PRE/POST evidence.** Implement the approved HTTPS executor and a reproducible job profile. Verify the same workload across pinned before/after commits and expose versioned evidence artifacts and summaries. Exercise missing, tampered and noncomparable evidence.
4. **Verified automatic simulated credit.** Version the automated decision policy and signal provenance. Prove comparable evidence, usage eligibility, fault attribution, independent review fallback, duplicate protection and solvency. Confirm ledger invariants when settling and retrying concurrently.
5. **Release operations.** Confirm maintainers, monitoring, data retention, disaster recovery and remote rollout. Establish wallet funding policy and support for appeals and repair before any move beyond internal simulated credit.

Open policy inputs include claim-window changes, the scope of eligible retries, per-organization versus pooled reserves, partial capacity awards, historical pricing and rounding, evidence retention, single- or dual-review approvals, compensation after settlement and payout forecasting. Track policy versions explicitly.

### Dashboard update
R1, R4, R5, R6 and R7 now have dashboard and API coverage for teams, invitations, sessions, limits, reports, provenance, review and audit. Migration 0005 adds the schema. See the [dashboard record](../dashboard/README.md) and its [verification results](../dashboard/verification.md).

R6 now also has protected work: a before and after file comparison with bounded automatic refunds. Migration 0006 adds the schema and `tests/work_flow.py` covers it. See [claims and ledger](claims-ledger.md).

### Review workflow update
R6 and R7 now include [scoped notes, coordinated task runs and candidate capture](../decision-memory.md). Migration 0004, the gateway task modules, the snapshot job store and the worker implement these paths. The HTTP fixture checks group removal, expiry, three-stage handoff, stale capture and pending evidence denial. Application execution requires the separate isolated runner.
