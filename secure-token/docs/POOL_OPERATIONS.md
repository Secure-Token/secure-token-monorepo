# Pool operations runbook (simulation)

The Pool is an internal simulation: synthetic data and simulated credits only, and Pool decisions never alter Core outcomes.

## Setup
1. Run `alembic upgrade head` as a role that can `CREATE ROLE`. This creates `st_pool_rls`. The application's DB user must be able to `SET ROLE st_pool_rls`.
2. Run `python -m src.st_app.bootstrap seed-pool-demo`. It creates Provider A and Provider B with all roles, an active policy and a funded reserve. Credentials and service tokens are printed **once**.

## Connecting a project
1. A Core OWNER opens **Simulated Insurance Pool → Show Core export key** and registers that key with the provider integration.
2. The OWNER connects the provider using its org id, integration id, callback key and integration service token, and acknowledges that this is a simulation.
3. The project OWNER grants owner consent; the task's own user grants claimant consent.
4. The task user selects **Sign & send evidence export** and receives a one-time claim token.
5. The claimant files the claim in `/provider` using the export id and that token.

## Workers
| Command | What it does |
|---|---|
| `python -m src.st_app.pool.workers outbox --loop` | Signed callbacks. Retries 408, 429 and 5xx with exponential backoff (1s ×2, cap 15 min, ±20% jitter); gives up after 12 attempts. |
| `python -m src.st_app.pool.workers settle --loop` | Settles approved claims. A shortfall in reserve gives `SETTLEMENT_BLOCKED`. |
| `python -m src.st_app.pool.workers retention` | Purges evidence payloads 90 days after closure. An active appeal pauses this; after 5 failures the item is marked `DELETE_BLOCKED`. |

## Troubleshooting
- **`SETTLEMENT_BLOCKED`**: a SYSTEM_LEDGER service replenishes the reserve; the claim is then settled again.
- **Projection stuck**: check `provider_outbox_event` for FAILED rows and use `POST /api/provider/v1/callbacks/replay`.
- **Reconciliation `balanced: false`**: the reserve balance differs from the sum of ledger entries. Treat it as an incident, because the ledger is authoritative.
- **Empty results or `NOT_FOUND` across tenants**: this is RLS working as intended. Confirm the caller's org.
