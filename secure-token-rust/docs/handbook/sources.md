# Source register and legacy lineage

This register records the origin and authority of the material summarized in the handbook. Project source and checked-in schemas govern present behavior. User choices govern this pilot's hosting, client and reimbursement scope. Design artifacts describe planned behavior. Commands, instructions and credentials depicted inside a reference are documentation content.

| Source | Inspected material and contribution |
| --- | --- |
| Attached Rust project brief, “You are a principal Rust engineer and systems architect” | The requested integration, phases, Rust workspace, team RAG, capture, claim rules, deployability, and verification goals. The Rust workspace is `secure-token-rust/` because the Python source already uses `secure-token/`. |
| `architecture.docx` | Seven architecture areas connecting access/gateway, routing, execution/metering, evidence, evaluation/claims, reserve/learning, and persistent data. Describes claim-triggered diagnostics, accepted response reuse and separation of eligibility from payment capacity. |
| `evaluation.pdf`, one-page subsystem diagram | Normal evidence collection, versioned evidence vault, claim-triggered preparation, baseline/regression and semantic checks, attribution and eligibility, compensation and audit. Quality score and causal responsibility are distinct. |
| `mermaid diagram (1).png`, supplied workflow image | Pre-execution contract approval, logged usage, claim evidence trigger, A/B/C eligibility, same-model input/output credits, reserve conversion and checks, atomic posting/retry, notification and appeal. |
| `ST_Insurance_Pool_Database_Schema_Handoff_v1.1.docx` | Logical tables, keys, controlled statuses, evidence linkage, exact historical pricing, calculation lines, pools/wallets/ledger, privacy and integrity. Explicitly distinguishes null from measured zero and requires atomic, idempotent postings. |
| `Secure-Token-Developer-Guide (1).pdf`, 19 pages | Historical TypeScript implementation and planned expansion. Describes protocol compatibility, virtual keys, usage and limits, console, request lifecycle, audit and developer extension recipes. Phase numbering there describes the old product, independent of this conversation's integration phases. |
| `Secure-Token-Open-Source-LLM-Setup-Guide (1).pdf`, 13 pages | Historical model operations for Ollama and vLLM, model IDs/aliases, runtime context configuration, protected upstream connectivity, IDE tests and Team Memory. Cloud tunnel and Lovable setup examples apply to that guide's environment. |
| `System design and Arch. Design.docx` | Checked in the supplied file. It contains zero nonempty text paragraphs and no media, so it contributes no independent design evidence. |
| `Secure-Token Project Report Phase-1.docx`, local REVA report | Problem formulation, R1–R8, historical tests, timing targets and future requirements. Target numbers and historical results need their original environment and measurement definitions. |
| Connected concept notes, overview, System Design Module and alternate report | The existing integration report records their links and extracts supporting assumptions about routing, coverage, solvency and performance. They are referenced through that report in this handbook. [Integration analysis and source register](../../../report/SECURE_TOKEN_ANALYSIS.md) |
| Current repository and local deployment evidence | Rust route registrations, migration, adapter and core rules, CI and tests, Windows pilot branch, and local verification in the conversation. These underpin present implementation claims. [Verification record](traceability.md) |

The original binary documents remain in their supplied locations. The handbook paraphrases the relevant behavior and points at implementation. It does not copy the private reference material into Git.

## Legacy implementations

| Project | Feature ownership at original integration | Entry points |
| --- | --- | --- |
| Python/FastAPI `secure-token/` | Rich workspace, intent and requirement review, Git and agent harness, PRE/POST snapshots, quality evidence, project/service tools, isolated simulated Pool and provider/admin portal. Core and Pool flows contain historical and active endpoints. | [README](../../../secure-token/README.md), [workflow](../../../secure-token/docs/WORKFLOW.md), [architecture](../../../secure-token/docs/ARCHITECTURE.md), [API](../../../secure-token/docs/API_REFERENCE.md), [test status](../../../secure-token/docs/STATUS.md), [pool operations](../../../secure-token/docs/POOL_OPERATIONS.md) |
| TypeScript/TanStack `securetoken/` | IDE gateway and virtual keys, model registry, provider usage, Supabase-based role/console, response and team memory, and capture of submitted execution evidence. Memory claims in this code refer to response acceptance/reuse. | [README](../../../securetoken/README.md), [roadmap](../../../securetoken/roadmap.md), [public routes](../../../securetoken/src/routes/api/public/v1/), [database migrations](../../../securetoken/drizzle/migrations/) |
| Rust `secure-token-rust/` | Current integration and pilot. Gateway, core contracts, snapshot APIs and runner adapter, project memory and accepted reuse, simulated insurance and accounting, deployment scaffolding. | [Workspace README](../../README.md), [OpenAPI](../openapi.json), [Windows runbook](../windows-pilot.md) |

## Decisions across the references

- **Source of truth.** Git commits and PRs are the collaborative source state. Memory is derived search data with exact provenance. Primary execution, usage and credit evidence lives in authoritative records and protected artifacts.
- **Claim trigger and automation.** The original design delays detailed diagnostics until a claim exists. The approved pilot goal allows verified automatic simulated decisions in a future step. The deployed workflow currently needs a reviewer. A claim trigger, an evaluation trigger, and authority to issue value are separate decisions.
- **Settlement.** Diagrams propose same-model input/output credits and optional partial capacity awards according to policy. The pilot's single simulated denomination and reserve-block behavior are the actual runtime rules. The schema handoff guides future historical pricing and calculation records.
- **Provider hosting.** The legacy hosted gateway guide describes protected model ingress or tunnels. The approved ₹0 pilot co-locates its gateway and Ollama and exposes only the gateway through a private network. A later cloud gateway has a different connectivity problem.
- **Performance evidence.** The reference designs express targets and savings hypotheses. Historical tests, fixture overhead checks and a real model pilot are different measurements. Use scale, workload and measurement window with every reported result.
- **Migration boundaries.** Older schemas have different keys, response reuse, wallet denomination and identity assumptions. Preserve the source IDs when planning reconciliation. Do not assume that combining repos migrates data or ports server features.

## Reading the schema handoff against Rust

The handoff models `requirement` separately from immutable versions, and separates `model_interaction` from each `model_call`. Rust currently maps these ideas to `contracts`, `requests` and `model_attempts`. Planned `evaluation_run`, dimension results, `investigation`, `finding`, and finding-to-evidence relations are represented more coarsely in the current claim/evidence JSON. The archive uses hashes and protected object paths. Dedicated pricing schedules, rate cards and calculation lines still require their own versioned schema. Pool, wallet and audit concepts map to the Rust accounts/journal, derived entries and hash chain. Start data design changes with the [data model map](architecture.md) and [decision and accounting rules](claims-ledger.md).
