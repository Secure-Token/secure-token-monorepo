# Secure-Token skills

The feature skills are stored in the monorepo under `.agents/skills/`. Open the monorepo as the project root and invoke a skill by its name or link its `SKILL.md` explicitly. Each skill points to the engineering handbook and implementation entry points. The skills are versioned with the repository and can be shared with the team without copying local environment files.

| Skill | Example task |
| --- | --- |
| [`secure-token-maintain`](../.agents/skills/secure-token-maintain/SKILL.md) | Navigate the Secure-Token monorepo, decide which implementation owns a feature, and update product documentation or requirement traceability. |
| [`secure-token-identity`](../.agents/skills/secure-token-identity/SKILL.md) | Implement or troubleshoot Secure-Token organization membership, project access, scoped virtual keys, OAuth mapping, and developer onboarding. |
| [`secure-token-gateway`](../.agents/skills/secure-token-gateway/SKILL.md) | Work on Secure-Token model API compatibility, Cline or CLI integration, OpenAI and Anthropic translation, and streaming behavior. |
| [`secure-token-routing-metering`](../.agents/skills/secure-token-routing-metering/SKILL.md) | Change model registration, candidate selection, cost hysteresis, fallback, admission limits, reservations, or token metering in Secure-Token. |
| [`secure-token-contracts`](../.agents/skills/secure-token-contracts/SKILL.md) | Implement Secure-Token requirements, acceptance criteria, versioned approval, and covered request binding. |
| [`secure-token-memory`](../.agents/skills/secure-token-memory/SKILL.md) | Implement or operate Secure-Token Qdrant indexing, hybrid retrieval, exact response reuse, and GitHub commit or branch synchronization. |
| [`secure-token-snapshots`](../.agents/skills/secure-token-snapshots/SKILL.md) | Work on Secure-Token PRE and POST evidence, reproducible capture, snapshot jobs, runner integration, diffs, and protected artifacts. |
| [`secure-token-claims`](../.agents/skills/secure-token-claims/SKILL.md) | Work on Secure-Token claim eligibility, evidence review, Q-score, fault attribution, reimbursements, and appeals. |
| [`secure-token-ledger`](../.agents/skills/secure-token-ledger/SKILL.md) | Change or verify Secure-Token simulated wallet funding, reserve solvency, settlement accounting, idempotency, and chained audit. |
| [`secure-token-deploy`](../.agents/skills/secure-token-deploy/SKILL.md) | Deploy, restart, and diagnose the Secure-Token laptop pilot or adapt its Docker, Tailscale, Kubernetes, and Terraform deployment artifacts. |
| [`secure-token-observability`](../.agents/skills/secure-token-observability/SKILL.md) | Verify Secure-Token changes, investigate telemetry, review analytics and benchmark gateway, memory, claims, and deployment behavior. |
| [`secure-token-legacy-migration`](../.agents/skills/secure-token-legacy-migration/SKILL.md) | Trace Python or TypeScript Secure-Token behavior and plan feature, identity, or data migration into the Rust workspace. |

For a change that spans features, start with the skill that owns the state being changed. For example, a new claim policy begins with claims and adds the ledger skill if the change affects posting. Use the [engineering handbook](../secure-token-rust/docs/handbook/README.md) for the full product and deployment context. The repository contains the skills themselves. It does not alter your personal Codex installation.
