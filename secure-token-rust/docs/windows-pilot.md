# Secure-Token on the Windows pilot laptop

The Rust service, worker, PostgreSQL, Redis, Qdrant, and Ollama run on the pilot laptop. GitHub hosts the source and pull requests. The laptop must be awake, Docker Desktop running, and Ollama available for the gateway to respond. The laptop exposes the gateway on loopback and can share it via private Tailscale Serve after HTTPS is enabled on the tailnet.

## Start the existing deployment

From `secure-token-rust`, run the following. Keep the pilot's existing environment file and Docker volumes. They hold configuration and persistent database state.

```powershell
docker compose --env-file ..\.env.smoke -p secure-token-smoke --profile memory up -d --no-build
docker compose --env-file ..\.env.smoke -p secure-token-smoke --profile memory ps
(Invoke-WebRequest http://127.0.0.1:8080/health/ready).StatusCode
```

Expect HTTP `204`. The local dashboard is at `http://127.0.0.1:8080/`. The local gateway is at `http://127.0.0.1:8080/v1`. Run `tailscale serve status` on the host for the private dashboard URL. PostgreSQL and Qdrant each have a persistent Docker volume. Back up PostgreSQL before treating the pilot as the only copy of evidence, claims, or ledger history.

## Connect VS Code with Cline

The monorepo opens in VS Code Restricted Mode until you decide whether to trust it. Review that prompt in VS Code. Cline requires workspace access to act on project files. The root `.clineignore` excludes environment and pilot credential files from Cline's file context.

In Cline's model settings, choose **OpenAI Compatible**. Use the gateway URL as the base URL and `pilot-coder` as the model ID. In **Custom Headers**, set `x-team-id` and `x-project-id` using the pilot settings printed by this command from `secure-token-rust`.

```powershell
Get-Content ..\.env.pilot-project.json
```

Enter your own Secure-Token virtual key in Cline's API key field. The Windows account that created the pilot can copy its separate encrypted Cline developer key with the following command in PowerShell 7. Paste it into Cline and then clear the clipboard.

```powershell
$clineSecret = Get-Content ..\.env.pilot-cline.dpapi | ConvertTo-SecureString
ConvertFrom-SecureString $clineSecret -AsPlainText | Set-Clipboard
# After pasting into Cline, clear the clipboard.
Set-Clipboard -Value ''
```

Remote teammates use the private HTTPS base URL plus `/v1` and need their own membership, project access, virtual key, and funded simulated wallet. A teammate on a second authorized device should verify the dashboard and a scoped Cline request before the pilot is considered available to the team.

The [dashboard](dashboard/walkthroughs.md) is the simplest way to invite a teammate. Without it, the pilot owner can add a developer through `POST /api/admin/members` with a new UUID as `id`, `developer` as `role`, and the chosen simulated starting balance as `initial_wallet`. Grant project access through `PUT /api/projects/{project}/members/{user}`. Issue that person a key through `POST /api/keys` with their UUID as `user_id`. Send each key privately to its owner.

## How project history and credits fit together

- GitHub holds the commits, branches, reviews, and merges. A Secure-Token project currently tracks one current commit. The gateway checks the team and project headers and retrieves memory for that commit when a scoped model request arrives.
- PostgreSQL records contracts, request usage, PRE and POST snapshot evidence, and the credit ledger. Qdrant stores embeddings alongside searchable text and commit provenance. A teammate reads the matched text and opens its source path or Git diff. The vector helps find the text.
- The intended PRE snapshot refers to the accepted base commit and the POST snapshot to the resulting commit. Evidence from both must use the same build image and verification workload. Capture results, changed paths, and a short explanation teammates can read. Embed the redacted summary while preserving the full evidence for review.
- The intended GitHub integration queues a commit after a merge, indexes the changed files and summaries, and moves the shared project head only after the searchable state for that commit is ready. Separate branches need their own scoped context until they merge. The pilot uses explicit indexing and head advancement.
- A covered request needs approved acceptance criteria and metered model usage. Current claims use PRE and POST evidence and an independent reviewer. Automatic simulated credits depend on a trusted runner and verifiable policy checks. The credit decision must be repeatable, bounded by eligible usage and the reserve, and recorded once in the ledger.

See [external snapshot runner contract](sandbox-runner.md) for the interface the automated evidence pipeline must satisfy.
