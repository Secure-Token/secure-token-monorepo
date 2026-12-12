# Simulated Insurance Pool

> **Simulation only.** Synthetic data and simulated, non-transferable credits. No real money, insurance, payment
> or legal process is involved, and Pool decisions never change Core task outcomes.

## Why it exists

The Pool models how a third party could underwrite AI-agent work: if an agent task fails for a covered reason, the
task's user can claim compensation for the tokens it wasted. It proves that Core's records are trustworthy enough
for an independent party to adjudicate — using signed evidence, not trust in Core's database.

## Two domains

| | Core | Pool (provider) |
|---|---|---|
| Code | `core_pool.py`, `core_pool_models.py` | `src/st_app/pool/` |
| API | `/api/v1/projects/{id}/pool-*` | `/api/provider/v1/*` |
| Users | project members | provider users, separate sign-in |
| UI | Governance → Insurance | `/provider` portal |
| Data isolation | project roles | PostgreSQL RLS forced on all provider tables, per provider org |

They trust each other only through **Ed25519 signatures** over canonical JSON, in both directions.

## Provider roles: responsibilities, actions and limits

There are **two human roles**. Each has its own workspace in the provider portal, with a "Your responsibilities"
panel at the top. Someone holding both switches with **Working as**.

| Role | Responsible for | Can | Can never |
|---|---|---|---|
| PROVIDER_ORG_OWNER (owner) | Running the pool | Write, submit, approve and activate policy versions; take claims from the queue and decide them (approve, partially approve, reject); request information; escalate to another owner; decide appeals; add funds; create and revoke integrations; add people as owner or claimant; read the ledger and the audit log | Decide a claim they filed; edit an active policy (write a new version); settle by hand (the ledger service settles) |
| CLAIMANT | Filing claims from a Secure Token claim token; answering the owner; appealing | File, respond to information requests, appeal within the window, withdraw own claim; see the pool dashboard and the ledger rows of their own claims | See other people's claims or ledger rows, reviewer identities or scores; decide, settle or change policies |
| INTEGRATION_SERVICE, SYSTEM_LEDGER | Service accounts (machines) | Verify exports and confirm integrations; settle approved claims | Sign in to the portal |

One owner decides each claim and each appeal; there are no two-person or senior votes. Every decision, policy
change and role change is still written to the audit log. Migration `d5c7e9a1b246` converted existing grants:
pool admins, policy authors and approvers, reviewers and senior reviewers became owners; auditor grants were revoked.

## Pool balance on both sides

- **Provider portal > Pool dashboard** (owners, with **Add funds**; claimants read-only): balance, amount funded
  and paid out per client and cycle. Every change is a ledger entry. Owners see the whole ledger; claimants see the
  rows of their own claims.
- **Secure Token > Insurance** (project owners and admins): the balance the provider last reported for this
  project's pool (carried on every signed status callback, with the time it was reported), plus credits approved
  and settled and the number of open claims. It refreshes on its own.

## Filing a claim, end to end

Claims are filed by a project **OWNER or ADMIN** on behalf of the project. Members and viewers can follow the
claims about their own tasks, but cannot file them.

1. **Connect** (project owner, once). In development, **Connect the demo provider** on the Insurance page does it in
   one click (`POST /api/v1/projects/{pid}/pool-integrations/demo`; refused when `ST_ENV=production`). By hand:
   copy Core's export key (Insurance → "Show Core export key"), create the integration in the provider portal
   (Integrations → Create integration), then paste the returned org id, integration id, client reference and
   callback key, plus the integration service token, into "Connect a provider by hand". Every field says where
   its value comes from.
2. **Pick the task** on the Insurance page. Core fills in the rest automatically
   (`GET …/tasks/{task}/pool-claim-preview`): who is filing (name, user id, role), who ran the task, task id and
   request, outcome, failure category and attribution, token evidence (input/output tokens over N calls, plus calls
   without reported usage) and whether the task is eligible, and if not, why.
3. **Choose what to send:**
   - **Reason** (required): what went wrong, in your words.
   - **Claim type**: pre-selected from the failure category (model failure, tool failure, timeout, …); you can
     change it.
   - **Evidence**: task outcome, the approved requirement hash and the before/after snapshot hashes are always sent.
     You choose whether to add the acceptance-criteria results, model calls and token counts, the failure cause,
     and any "Not satisfied" feedback on the task (sent as category and severity, with the reason text hashed).
   - **Model calls**: all calls in the run, or only those linked to the failure.
   - **Note to the reviewer** (optional).
4. **Preview what will be sent** (`POST …/pool-claim-draft`). This shows the exact payload that filing would sign,
   built by the same code, as a readable table (claim, task, requirement, snapshots, acceptance results, failure,
   model calls, feedback, consent) with the raw JSON one click away. Nothing is stored at this point.
5. **Sign & send** (`POST …/pool-exports`). Filing records your consent for this project (purpose
   CLAIM_ADJUDICATION, the evidence categories you chose, retention schedule). You can withdraw it later, which
   revokes the export. Core signs the payload, including your reason, claim type and note in its `claim_context`
   section, and delivers it. You get a **one-time claim token** (stored only as a hash), valid 48 hours.
   **Never sent:** source code, prompts or secrets.
6. **File** in the provider portal, signed in as a claimant: File a claim → paste the token (the Insurance page has
   **Copy claim token** and **Open the provider portal**). The provider verifies signature, audience, expiry,
   nonce (no replay) and the claimant binding.
7. **Adjudicate** (`pool/rules.py`: pure, deterministic functions; no model is ever involved):
   - coverage by failure category (for example model timeout, tool failure and test failure are covered);
   - score = 0.30·I + 0.30·C + 0.20·D + 0.20·U; **≥ 0.800** can auto-approve, lower goes to manual review;
   - any failed gate blocks; large payouts always go to manual review by an owner;
   - missing usage is never treated as zero.
8. **Settle** (ledger service): all-or-nothing under the lock order claim → reserve → ledger. An insufficient
   reserve gives `SETTLEMENT_BLOCKED`. Settlement is idempotent.
9. **Status and amounts back to Core.** Signed callbacks carry the status, approved credits, settled credits and
   currency (never evidence, scores or reviewer identities). Only a higher `state_version` advances Core's view.
10. **Appeal**: an owner other than the claimant decides it (one decision); a changed outcome posts compensating ledger entries.

## Seeing claims

- **Secure Token (Insurance page).** A table of claims: task, type, status, approved credits, settled credits and
  last update. Click a row to see the claim's reason, the exact payload that was sent, its hash, and the status
  history (`GET /api/v1/projects/{id}/pool-claims/{claim}`).
- **Provider portal.** The claims table shows type, status, approved and settled credits. A claim's detail shows
  the claimant's reason and note, which evidence was sent, gates and score, decisions with rationales, the token
  calculation per call, and the ledger entries.

Claim states: SUBMITTED, EVIDENCE_VALIDATING, MANUAL_REVIEW, REVIEW_QUEUE_UNASSIGNED, MORE_INFO_REQUESTED,
ESCALATED, AUTO_APPROVED, MANUALLY_APPROVED, SETTLEMENT_PENDING, SETTLED, SETTLEMENT_BLOCKED, REJECTED,
EVIDENCE_ONLY, WITHHELD, WITHDRAWN, and the appeal states APPEAL_OPEN, APPEAL_REVIEW, APPEAL_UPHELD,
APPEAL_CHANGED, APPEAL_PARTIAL, APPEAL_DISMISSED.

## Operations

Workers, demo tenants and troubleshooting: [POOL_OPERATIONS.md](POOL_OPERATIONS.md). Demo provider accounts:
[USERS_INFO.md](USERS_INFO.md).

The older in-Core claim engine (`/api/claims`, `/api/insurance/*`) is retired: its write routes answer
`410 Gone` and its read routes serve history only.
