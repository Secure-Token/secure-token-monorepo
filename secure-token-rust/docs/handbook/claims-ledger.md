# Claims, simulated credits, and audit

## Eligibility and states

A pilot claim is an internal service-credit workflow. It does not pay money or provider tokens. A developer submits `{"request_id":"<id>","statement":"<specific failure>"}` to `POST /api/claims`. Current eligibility checks ownership, completed status, approved-contract association at execution, provider-reported usage and a completion within 24 hours. A repeat submission returns the existing eligible claim ID. Cache reuse and estimated or missing usage are excluded from the current reported-usage requirement.

The worker moves `submitted` to `review` with the available evidence. An independent `reviewer` submits a reasoned decision through `POST /api/claims/{id}/review`. A reviewer cannot review their own claim. A case can stay in `review` for missing confidence, become `rejected`, become `settlement_blocked` because of capacity, or become `settled`. The claimant can appeal a rejected claim once within seven days. The appeal returns to reviewer handling. A settled case does not have a compensating appeal workflow in this release.

| Design diagram category | Operational interpretation |
| --- | --- |
| A, eligible | Covered cause and attributed usage are supported. Apply amount rules, caps and payment capacity. |
| B, conditional | Data or causality remains incomplete, disputed, incomparable or otherwise requires review. |
| C, ineligible | Coverage or eligibility fails. Record a reason and any appeal route. |

The A/B/C labels describe design categories. Rust stores the lifecycle state and scored decision. Mere dissatisfaction can initiate a claim. It cannot establish chargeable fault or authorize credit.

## Protected work: comparison and automatic refund

The console calls this **Token refunds**. The code, API and database keep the name protected work.

A person states a goal and 1 to 10 checks on the Token refunds page: a file exists, contains a text, or is changed. The browser reads those files before the work and again after it. It sends only whether each file exists, its SHA-256 and whether the text was found. `POST /api/work` stores the goal as an approved contract. While it is open, for up to 12 hours, the gateway attaches that project and contract to the person's requests that carry no contract headers. A person has at most one open work item. Headers for another project, and agent tasks, are not affected.

`POST /api/work/{id}/finish` decides everything in one transaction:

1. The server, not the browser, evaluates the checks. `Q` is the share of checks that hold, with confidence 1, and uses the same bands.
2. At 0.75 or more nothing is refunded. Below that, one claim is created for each eligible request, with before, after and delta evidence.
3. For each claim the refund is all of the charge below 0.45, or the charge × `1 − Q` from 0.45. Work with 1 of 2 checks met returns half.
4. The claim limit, monthly limit, reserve rule and a separate daily limit for each person apply. A shortfall gives `settlement_blocked`. Above the daily limit the claim stays in `review`.

Automatic decisions carry `"automatic": true` and `"scoring_version": 2`, and are audited. The manual claim route and its score are unchanged.

| `auto_refund` | A failed comparison is refunded automatically |
| --- | --- |
| `comparison`, the default | Always, within the limits |
| `verified` | Only if the gateway also saw the last tool attempt fail, because the model printed a tool call as text |
| `off` | Never. A reviewer decides |

In every mode a claim goes to a reviewer when the IDE reported that the person declined an edit.

**Known limit.** The file readings come from the claimant's own browser. A modified client can report a failure that did not happen, and get back tokens it was charged. It cannot get more than it spent, and the limits bound the total. Use `verified` or `off` where that is not acceptable. This does not run builds or tests.

## Score and payout calculation

Inputs `tests` (T), `semantic` (R), `static_analysis` (S), `delta` (D), and `confidence` are finite values between 0 and 1. `Q = 0.40T + 0.30R + 0.15S + 0.15D`. A failed build or critical finding caps Q at 0.20. Pass is at least 0.75, partial is from 0.45 inclusive to 0.75 exclusive, fail is below 0.45. Unknown fault or confidence below 0.60 stays in review. A platform fault paired with a passing score also stays in review.

| Established fault | Pilot result once reviewed |
| --- | --- |
| Model failure | Up to all eligible charged tokens, subject to caps and reserve. |
| Model partial failure | Eligible tokens multiplied by `1 − Q`, rounded to basis points for the multiplier and truncated to whole tokens, subject to caps and reserve. |
| Platform failed or partial | Up to eligible charged tokens, with a free-rerun flag in the decision. A rerun workflow remains separate. |
| Prompt fault, developer environment, or model passes | Rejection when an unambiguous decision applies. |
| Unknown, low confidence, or insufficient comparable evidence for a payable case | Remains in review. |

The implementation bases eligible amount on the original `usage:{request}` journal amount. It caps the award at the per-claim limit and remaining UTC monthly cap. Current defaults are 20,000 and 100,000 tokens respectively. The reserve must cover the award and satisfy `remaining_reserve ≥ 1.5 × projected_payout`. The default projected payout in the migration is zero and independent forecasting remains open. A shortfall blocks settlement. The pilot does not issue a reduced award solely because the reserve is low.

Example. A request charged 1,000 simulated tokens. Comparable evidence and an independent reviewer establish model fault at Q = 0.60 and confidence 0.90. The quality result permits 400 tokens before caps. A remaining monthly cap of 300 reduces the permitted award to 300. If the eligible reserve can pay the 300 and remain solvent, the reserve is debited 300 and the wallet credited 300 in one transaction.

## Ledger and audit invariants

| Event | Movement |
| --- | --- |
| Organization bootstrap or optional starter wallet | Simulated funding account to organization reserve or user's wallet. |
| Finalized metered model usage | User wallet to usage account using one request-scoped usage event. |
| Eligible settlement | Organization reserve to claimant's wallet using one claim-scoped event. |
| Paused or rejected decision, a cache hit, or blocked settlement | No reimbursement transfer. |

Each journal transfer yields two signed rows in the `ledger_entries` view. Ledger event keys are unique by organization. Locking and transaction boundaries preserve accounting through concurrent attempts. Never change a cached balance directly when correcting a posting. Use an authorized compensating transaction design that preserves history. Verify balances against the journal and inspect the tenant's audit chain through `GET /api/admin/audit/verify`. The chain is useful for tamper evidence and the optional archive can preserve checkpoints. It does not establish correctness of the original adjudication.

Confirmed model/prompt failures can pause spend on a matching session and invalidate reusable responses. A developer can resume an authorized session. Reverting a branch change requires its usual authorization and Git workflow.

## Target pricing and decision automation

The schema handoff distinguishes original model and version, input/output categories, historical pricing schedule and rate, covered usage, evaluation findings, calculation lines, requested/final award and monetary reserve exposure. Use integer token quantities and decimal monetary accounting if pricing is introduced. Preserve policy and pricing versions, units, rounding, and reason codes. The Rust pilot uses one simulated credit denomination. Monthly limits exist, while a full multi-model priced pool and historical reconstruction remain design work.

Protected work in `comparison` mode is a deliberate exception to the rule below, for simulated tokens and bounded by the limits above. For any other automatic approval, and before tokens have monetary value, wire independent trusted evidence and verify the complete decision row, causal attribution, measured spend, policy version, caps and sufficient reserve. Keep payment idempotent under retries and send ambiguous evidence to review. Client-uploaded scores, dissatisfaction, and a single model judgment are insufficient as the approval authority.
