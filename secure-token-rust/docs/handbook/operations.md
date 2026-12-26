# Deployment and operations

## Approved pilot topology

The Windows laptop hosts Docker Desktop and Ollama. API and worker run with PostgreSQL, Redis and Qdrant under project name `secure-token-smoke`. API listens on host loopback at port 8080. Tailscale Serve proxies the gateway over private HTTPS. PostgreSQL, Redis, Qdrant and Ollama do not need any public ports. Teammates use their own project-authorized keys and funded simulated wallets. The laptop is the availability boundary. It must be awake and connected for a remote teammate to work.

The current pilot uses the registered alias `pilot-coder` to route to Ollama `qwen2.5-coder:7b`, and `nomic-embed-text` for 768-dimensional embeddings. These are the observed local deployment choices. Other approved model aliases, model hosts and embedding sizes can be configured. Keep the embedding model and collection dimensions aligned. A dimension or embedding-model change needs an explicit re-index/version strategy.

## Run a new laptop setup

1. Confirm Docker Desktop starts with WSL 2, and that Windows virtualization is available. If Docker reports virtualization support missing, check **Task Manager → Performance → CPU**, WSL status, and the machine's firmware settings if virtualization is disabled. Use `wsl --status` and `docker version` to distinguish Windows runtime setup from an application fault.
2. Install Ollama, pull the chosen coding and embedding models, and verify the exact model IDs. Use `ollama list` and a small inference. Then check `/api/tags` and the embedding endpoint from the API's network. Docker Desktop uses `host.docker.internal` to reach the Windows host. An Ollama request working from Windows alone is insufficient to prove reachability from the container.
3. From `secure-token-rust`, copy `.env.example` to a private environment file and set a unique PostgreSQL password. Enter the origin without an API path in the allowlist. Model registration uses the approved origin with `/v1`. Local memory uses the Ollama `/api/embed` URL and Qdrant's gRPC port.
4. Launch Compose, check readiness, bootstrap an organization once, register the model, create a project and add separate members. Give the developer key to its owner through a private channel. Keep the bootstrap owner key for administration.
5. Install Cline in VS Code and use the gateway profile and scoped headers in [Gateway and API](gateway-api.md). Check Restricted Mode in the intended worktree. Execute one small prompt and confirm the request ID, source path, current commit and usage.
6. If a private teammate pilot is authorized, sign into the intended Tailscale network, use Serve for the loopback API, and verify the actual HTTPS URL from an authorized second device. Run a scoped request there with its own member key and verify unauthenticated model access is denied. Share only the pilot gateway service.

### Example memory settings for this topology

```dotenv
ST_MODEL_ORIGINS='{"http://host.docker.internal:11434":null}'
ST_QDRANT_URL=http://qdrant:6334
ST_EMBED_URL=http://host.docker.internal:11434/api/embed
ST_EMBED_MODEL=nomic-embed-text
ST_EMBED_MODE=local
ST_EMBED_DIMENSIONS=768
```

```powershell
docker compose --env-file .env --profile memory up -d --build
docker compose --env-file .env --profile memory ps
(Invoke-WebRequest http://127.0.0.1:8080/health/ready).StatusCode
docker compose --env-file .env exec api st-cli bootstrap --organization 'Pilot organization'
```

A bootstrap emits a virtual key once. Capture it privately. Keep the key outside source control, logs, and chat and avoid printing it later. For the existing pilot use the [Windows runbook](../windows-pilot.md) and its existing encrypted local keys. Do not re-bootstrap merely because the application or Docker restarted.

## Configuration reference

| Component | Keys and purpose |
| --- | --- |
| Compose database | `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`. Database URL is derived for API and worker. Preserve the existing database password with its volume. |
| Core processes | `DATABASE_URL`, `REDIS_URL`, `ST_BIND`, `RUST_LOG`, `ST_OTLP_TRACES_URL`. A ready API checks dependencies. Use worker logs or job state to verify workers separately. |
| Upstreams | `ST_MODEL_ORIGINS` maps an allowed origin to null or an environment name like `MODEL_KEY_OLLAMA`. The corresponding value is injected directly into the API runtime. Register an exact upstream model ID and an alias. |
| Retrieval | `ST_QDRANT_URL`, `ST_QDRANT_API_KEY`, `ST_EMBED_URL`, `ST_EMBED_MODEL`, `ST_EMBED_MODE`, `ST_EMBED_DIMENSIONS`, `ST_EMBED_KEY`. Remote mode uses an OpenAI-compatible embeddings endpoint. Enable the Compose memory profile to run Qdrant. `ST_REQUIRE_PROJECT` and `ST_GITHUB_WEBHOOK_SECRET` are explained in [memory operations](../memory/operations.md). |
| Evidence runner | `ST_SANDBOX_ENABLED` on API and `ST_SANDBOX_URL` / `ST_SANDBOX_KEY` on worker. This requires an approved HTTPS executor and a configured profile. |
| Archive | `ST_ARTIFACT_BUCKET` and object-store SDK runtime credentials/identity. The API writes create-only redacted content-addressed blobs. |
| Management OAuth | `ST_OAUTH_INTROSPECTION_URL`, `ST_OAUTH_ISSUER`, `ST_OAUTH_AUDIENCE`, `ST_OAUTH_CLIENT_ID`, `ST_OAUTH_CLIENT_SECRET`. Requires an identity provider and issuer/subject mapping. |
| CLI | `ST_API_KEY`, `ST_BASE_URL`, or CLI `--base-url`. Bootstrap only uses the database URL. |

Some optional system variables are read by Rust without being passed through the reference Compose file. Add secret-aware API environment injection in a deployment override or a managed runtime for upstream named keys, OAuth, archive, and optional embedding/Qdrant credentials. Do not assume adding a value to a Compose env file forwards it to a service automatically.

## Run, restore, and troubleshoot

| Symptom or task | Action and evidence |
| --- | --- |
| Windows Docker virtualization error | Check Windows virtualization status, WSL 2, and Docker engine before rebuilding. The pilot later verified a running engine. |
| Gateway unavailable after restart | Check Docker, service status, volumes, PostgreSQL/Redis readiness and API logs. If using memory, check Qdrant and embedding variables. Verify localhost first, then Tailscale Serve and the private URL. |
| Ollama slow or 502 cold | Verify container reachability and exact model alias, warm the coding model, and run a small direct inference. A cold coding or embedding model can exceed deadlines. Compare direct, gateway and streaming behavior. |
| Retrieved memory absent | See [memory troubleshooting](../memory/operations.md#when-something-is-wrong). A model answer alone does not establish context use; the `x-memory-context` header and the context record do. |
| Snapshot jobs remain pending | Check API enable flag, worker runtime variables, allowlisted runner profile and lease/attempt status. Unavailable runner should leave evidence review possible. |
| Backup and restore | Preserve verified PostgreSQL backups and required artifact references, plus Qdrant snapshots or a reproducible re-index plan for the same embedding model. Test recovery in disposable services and verify membership, claim and ledger counts before switching. |
| Monitoring | Collect readiness, upstream errors, stream completion, time to first token, total time, metering basis, vector search error/freshness, worker job age, blocked settlement and reserve state. The audit route should pass after restores or migrations. |

Keep data volumes during a normal stop or restart. A backup drill must validate recoverability instead of testing against the only copy. Revoking a key and removing a member are separate operations. Share the dashboard or API URL within the authorized network only. Verify the coding agent uses its own gateway key before relying on accounting.

## Cloud reference

The [Dockerfiles](../../deploy/docker/) build API and worker. [GitHub Actions](../../../.github/workflows/secure-token-rust.yml) runs formatting, Clippy, tests, build and fixture E2E, with main-branch image publication. [Kubernetes YAML](../../deploy/k8s/workloads.yaml) is a sample with placeholder image tags, secret refs, probes and service deployment. [Terraform](../../deploy/terraform/main.tf) provisions a versioned encrypted artifact bucket with public access blocked.

A real cloud rollout still needs approved hosting and budget, controlled migrator credentials, persistent PostgreSQL/Redis/Qdrant, protected model reachable over an approved origin, worker isolation, ingress access and network policy, TLS, secret distribution, backup/restore and second-device validation. If Ollama stays on a separate laptop, a cloud API cannot use a Windows Docker hostname to reach it. Design an authenticated private connection and account for the laptop's availability. The present ₹0 pilot does not require a separate cloud relay because API and Ollama are co-located.
