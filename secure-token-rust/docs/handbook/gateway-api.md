# Gateway, IDE integration, and API

## Client contract

Use `http://127.0.0.1:8080/v1` on the pilot laptop or the private Tailscale HTTPS hostname followed by `/v1` on an authorized second device. Both `/v1` and `/api/public/v1` expose model routes. Set Cline to OpenAI Compatible and use the registered alias `pilot-coder` in this pilot. Each user supplies a personal Secure-Token virtual key. The model upstream's own bearer key is a server secret when required.

| Header | Use |
| --- | --- |
| `Authorization: Bearer <virtual-key>` or `x-api-key` | Virtual authentication for model routes. Optional introspected OAuth applies to management APIs with configured identity mapping. |
| `x-team-id` and `x-project-id` | Supply both to enable project-scoped lookup and retrieval. The gateway validates project and team membership, and that the team works on the project. |
| `x-group-id` | Optional. Adds the memory of a feature group the person belongs to. |
| `x-memory-individual` | `include` (default) or `exclude` the person's own notes. |
| `x-contract-id` and `x-contract-version` | Supply both on covered work. The gateway binds an approved version within the scoped project. |
| `x-session-id` | Correlates routing and session pauses. Use a stable ID within the intended session. |
| `x-team-memory: capture` or `reuse` | Opts into response-cache behavior for eligible scoped requests. The modes require team and project headers. |
| Response `x-memory-context`, `x-memory-manifest` | `ready`, `degraded` or `unscoped`, and the record of what the request was given. |
| Response `x-request-id` | Correlation ID for evidence, acceptance, usage, and a later claim. |

## Endpoint map

Routes and exact wire types are in the [OpenAPI document](../openapi.json) and the [Axum router](../../crates/st-api/src/main.rs). The route handler and its request structs govern behavior where the OpenAPI description is less detailed.

| Operation | Route |
| --- | --- |
| Availability and documentation | `GET /health/live`, `GET /health/ready`, `GET /`, `GET /openapi.json` |
| Model APIs under either prefix | `GET /models`, `POST /chat/completions`, `POST /completions`, `POST /messages` |
| Keys and identities | `POST /api/keys`, `DELETE /api/keys/{id}`, `POST /api/admin/members`, `PUT /api/admin/members/{user}/identity` |
| Model registration | `POST /api/admin/models` |
| Project lifecycle | `POST /api/projects`, `PUT /api/projects/{project}/members/{user}`, `PUT /api/projects/{project}/commit` |
| Project memory | `POST /api/projects/{project}/memory`, `POST /api/projects/{project}/memory/search` when enabled |
| Documents and context | `GET/POST /api/projects/{project}/documents`, `/api/documents/{id}` and its actions, `POST /api/projects/{project}/context`, `GET /api/context/{id}` |
| Repository sync | `GET/POST /api/projects/{project}/sync`, `POST /api/integrations/github` |
| Requirements and acceptance | `POST /api/contracts`, `POST /api/contracts/{id}/{version}/approve`, `POST /api/requests/{id}/accept` |
| Execution evidence | `PUT /api/requests/{request}/snapshots/{kind}`, `POST /api/requests/{id}/snapshot-jobs`, `PUT /api/requests/{request}/artifacts/{kind}` |
| Claims and session control | `GET/POST /api/claims`, `GET /api/claims/{id}`, `POST /api/claims/{id}/review`, `POST /api/claims/{id}/appeal`, `POST /api/sessions/{session}/resume` |
| Usage and audit | `GET /api/usage`, `GET /api/analytics`, `GET /api/admin/audit/verify`, `POST /api/admin/audit/export` |

### Local probe from PowerShell 7

Set `ST_API_KEY` in a local session from a secure store. The example uses project identifiers from the pilot. Run from `secure-token-rust`. Set `stream = $true` to confirm the server emits SSE events.

```powershell
$scope = Get-Content ..\.env.pilot-project.json -Raw | ConvertFrom-Json
$headers = @{
    Authorization = "Bearer $env:ST_API_KEY"
    'x-team-id' = $scope.team_id
    'x-project-id' = $scope.project_id
}
$body = @{
    model = $scope.model
    messages = @(@{role = 'user'; content = 'Which folder contains the active Rust implementation?'})
    max_tokens = 80
    stream = $false
} | ConvertTo-Json -Depth 5
$response = Invoke-WebRequest 'http://127.0.0.1:8080/v1/chat/completions' `
    -Method Post -Headers $headers -ContentType 'application/json' -Body $body
$response.Headers['x-request-id']
($response.Content | ConvertFrom-Json).usage
```

## Routing and metering details

The gateway converts compatible input into the internal upstream chat shape, redacts recognized secrets, checks Redis admission and reserves wallet and daily capacity in PostgreSQL before upstream calls. Automatic selection uses task-related tags and candidate configuration. An explicit alias selects eligible candidates for that alias. Session hysteresis permits an automatic switch only when `stay_cost − switch_cost − context_reload_cost > minimum_savings`, quality meets the floor, and minimum dwell elapsed. The current code uses a minimum savings value of 5, a quality floor of 0.75, and a dwell of 45 seconds. The upstream attempt log distinguishes selection, rejection and retryable/unreachable responses. Rejections stop fallback. Successful streaming emits content incrementally and captures provider usage when supplied. A response interrupted after content has been forwarded needs incomplete-stream handling.

Provider-reported input/output are the preferred authoritative measurements. Where a fallback estimate is recorded, it must never be presented as provider evidence for a claim. Exact accepted cache hits report zero upstream tokens and remain subject to authorization and request limits. Unknown usage and measured zero are distinct. External invoice reconciliation remains planned. See [gateway code](../../crates/st-gateway/src/lib.rs) and [store](../../crates/st-store/src/lib.rs).

## Operational signals

| Result | Check |
| --- | --- |
| 401 | Correct key prefix/value, revocation, and expected auth header. |
| 403 or scoped 404 | Organization, project membership, team pairing, or contract relationship. |
| 400 | Body and compatibility shape, explicit model alias, required header pairs, or context/output bounds. |
| 402 / 429 | Wallet reservation, daily spend, or rate counter. Model access requires a funded simulated wallet in the pilot. |
| 409 | Session paused, concurrent project commit advance, or a conflicting lifecycle transition. |
| 502 / 503 | Exact upstream model ID, allowlist, runtime warm state, network from the API container, retrieval and readiness dependencies. |
| Stream returns text but context is absent | Probe the memory search route with the same role and project. Match current commit and inspect embedding health. Then repeat a fresh scoped model request. |
