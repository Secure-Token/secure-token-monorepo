# Secure-Token agent workspace

Use the top-level secure-token-rust directory. This implementation connects the Rust gateway, console, PostgreSQL journal, Redis, Qdrant and claim worker. It does not require the separate Python web application. Python runs the setup utility and integration tests.

## Run the no-charge checks on this Windows checkout

From the repository root, run the following in a fresh PowerShell session.

~~~powershell
Set-Location secure-token-rust
./scripts/check_windows.ps1
~~~

The script uses the checkout's bundled Windows GNU toolchain if present. It builds the workspace, runs the unit tests and strict Clippy, then starts the isolated HTTP suite. This machine already has the required Python, PostgreSQL utilities and native service binaries. For an existing debug build run just the following.

~~~powershell
python tests/windows_integration.py
~~~

The native harness requires initdb, pg_ctl and psql on PATH, .toolchain/testredis with redis-server.exe and .toolchain/testqdrant-1.20/qdrant.exe. Use a regular user account. MSYS Redis needs Windows named objects that the restricted sandbox blocks. Services bind to random loopback ports. Each run initializes its own password-protected database, strips hosted provider environment settings, tests the real gateway and worker, checks the ledger, and stops the processes. Temporary service logs and disposable databases remain in the printed st-task-tests directory. No model weights, paid inference or provider credentials are used.

On another machine with Docker running, use a Rust toolchain, Python and a virtual environment. The standard HTTP suite starts disposable containers. The extra SQL audit in windows_integration.py is Windows-specific.

~~~sh
cargo build --locked --workspace
cargo test --locked --workspace
python -m pip install "testcontainers[postgres]"
python tests/e2e.py
~~~

## Configure hosted services

Use a provider with OpenAI-compatible chat completions at /v1/chat/completions and a compatible HTTPS embedding endpoint. Use models that support system messages and max_tokens and return prompt_tokens and completion_tokens. Only the operator should handle provider secrets.

1. From secure-token-rust, create .env from .env.hosted.example if there is no existing .env. Preserve any existing configuration. Set POSTGRES_PASSWORD to a unique URL-safe secret.
2. In ST_MODEL_ORIGINS replace https://provider.example with the exact approved HTTPS origin without a trailing slash. Leave the value MODEL_KEY_HOSTED as the name of the environment variable. Supply MODEL_KEY_HOSTED separately. Supply ST_EMBED_KEY, ST_EMBED_URL, ST_EMBED_MODEL and the actual embedding width in ST_EMBED_DIMENSIONS. Keep ST_EMBED_MODE=remote. The embedding endpoint may differ from the chat origin. Use a trusted endpoint authorized for the project.
3. With Docker Desktop running in Linux container mode, validate and start the stack. The first command checks syntax without printing the resolved secrets.

~~~powershell
docker compose --profile memory config --quiet
docker compose --profile memory up --build -d
Invoke-RestMethod http://127.0.0.1:8080/health/ready
docker compose exec api st-cli bootstrap --organization "Engineering"
~~~

4. Store the one-time organization admin key securely. Use the setup helper once for the new organization. Replace the origin, exact provider model ID, and rate. The helper prompts for the Secure-Token admin key, contacts only the loopback management API and registers the alias, project, and a separate reviewer. It defaults to the current Git commit. Supply --commit and a full SHA to bind another revision. It does not send a generation request. Running it again can create additional objects.

~~~powershell
python scripts/setup_hosted.py --origin https://provider.example --model PROVIDER_MODEL_ID --alias hosted --project "Exports" --rate 0
~~~

Zero means unpriced. Replace it with a positive integer rate in your organization's units per million generation tokens to use a monetary cap. Do not present an unpriced result as a free provider call. Save the printed project ID. Issue the reviewer credential only in a private terminal and deliver it securely to the designated reviewer. The reviewer must use their own key.

5. Open [the console](http://127.0.0.1:8080). Enter the admin key in Developer key. Creating a contract or task does not call the model. Running an agent, using semantic search or publishing a note can incur provider fees. Stop here for a no-charge setup.
6. For an authorized live run, expand Create a task. Supply the project ID, requirements and one acceptance criterion per line. Review the exact contract, set the task limits, then approve and create. Keep the task ID. Choose the agent role and registered alias. Select a memory allowance in bytes or zero to omit retrieval. Run agent sends the task to the hosted service.
7. The reviewer opens the same task ID in their own session. Check the artifact independently, record a pass or fail for every criterion, and attach evidence or a test reference. A failure requires revision if attempts remain. A passing review returns control to the requester.
8. The requester refreshes the task, records a reason and accepts, requests changes or rejects. A private acceptance is the default. To publish, type the exact short decision and explicitly check consent. Refresh until Memory published appears. The Team memory form searches the current project revision. Only enrolled project reviewers can inspect other members' task artifacts through these endpoints. Ordinary teammates can search the approved note without reading the full artifact.
9. For a matching task in the same project, the same owner can provide their previous accepted task ID and choose Reuse for verification. This takes no generation or embedding call. The new task still requires review. For different work, choose a registered model with memory enabled and inspect the memory identifiers in the task history.
10. Stop the stack with docker compose --profile memory down. This preserves the named volumes. Keep .env out of source control. The project binds the console to loopback and is intended for development. Shared network deployment requires authentication infrastructure, TLS, storage controls, and separate key distribution.

## Design and contribution

~~~mermaid
flowchart TD
  U[Requester] --> C[Approved contract and task limits]
  C --> D{Same owner, contract and commit?}
  D -->|Explicit reuse| V[Independent criterion review]
  D -->|New work| M[Scoped code and note search]
  M --> S[Choose ranked subset within memory allowance]
  S --> G[Budget check and hosted model gateway]
  G --> V
  V -->|Failed checks| G
  V -->|Pass| A{Requester decision}
  A -->|Revise within limits| G
  A -->|Reject| X[Stop]
  A -->|Accept privately| P[Close without indexing]
  A -->|Accept and approve note| J[Durable publication job]
  J --> Q[PostgreSQL content and Qdrant vector]
  Q --> M
  G --> L[Metered request and journal]
  L --> R[Separate simulated claim process]
~~~

The research candidate is a testable combination of version-bound acceptance, explicit release of an excerpt, and budgeted reuse. The controller considers at most three code fragments and two notes. It enumerates up to 32 subsets and maximizes summed reciprocal rank fusion scores under a serialized byte allowance. This can select two short relevant records instead of one larger first result. The chosen IDs and per-attempt price are retained with each task. Fused ranking and subset optimization are established methods. No priority claim or measured savings follows from the implementation alone.

The SQL state transition from ready or revision to running serializes requests for a task version. A model attempt cannot silently switch upstream after dispatch. The gateway retains its normal wallet and rate controls. Task preflight uses the serialized input byte count plus framing allowance and the requested maximum output as an estimate. Provider counts replace the estimate. A priced route with rate R units per million and measured token count T adds R times T micro-units. A cost limit rejects a zero-rate route. A missing report, empty artifact or overrun blocks the task. An identical revision ends the cycle. An interrupted process can leave a task running. Reconcile its request by session ID before any manual recovery and never blindly replay it.

Verification requires a different account with reviewer role and project membership. A valid transition matches the current commit, artifact hash, version and state. The requester cannot publish from a failed check. Publication uses a database lease and a stable ID for retries. Project searches suppress decision records until publication commits. If the revision changes before indexing, the decision is stale and must be reviewed against the new revision. The memory path identifies the source task, version and artifact hash.

## API and limits

See docs/openapi.json for request fields. POST /api/tasks creates a task. GET /api/tasks/{id} returns its state. POST actions under that ID are run, reuse, verify and decide. A virtual key is required for model calls. Status 402 indicates insufficient wallet or task allowance, 403 insufficient permissions, 404 an inaccessible or missing record, and 409 a conflicting version, state or commit. Use a fresh GET before retrying a state change.

This is a review workflow for text artifacts and proposed patches. Agent roles guide generation. The system does not execute arbitrary generated code, build a multi-step dependency graph, or certify that a reviewer actually ran the stated tests. The project reference is a commit ID, not an automatic upload of repository files. Supply the relevant approved project context separately. Agent usage and the legacy simulated claim ledger remain separate. Only generation counts enter the new task cap. Embedding fees, cached-input discounts, provider-specific tokenization and separate input/output prices need reconciliation before financial use. The origin allowlist is operator-wide. Per-project provider restrictions, automated cross-commit revalidation and full deletion workflows remain open. Use only approved providers and non-sensitive data.

For a research evaluation, compare matched tasks with no retrieval, owner-only reuse, and scoped selection. Keep model, revision, completion criteria and review conditions fixed. Count failed attempts and separately measured embedding charges. Report total cost per accepted task, defects reopened, and decision reuse by a different member. The no-charge suite checks control flow and cannot answer these empirical questions.
