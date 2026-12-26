# Secure-Token engineering handbook

This handbook describes the Rust integration track in the [Secure-Token monorepo](../../../README.md), the preceding Python and TypeScript implementations, and the target product. The implementation baseline is the Windows pilot branch at `e2801bc`. The original design called for a cloud-deployable insurance layer. The approved first deployment is a laptop-hosted private pilot with simulated service credits and local Ollama.

| Start here for | Read |
| --- | --- |
| System and request lifecycle | [Architecture and data model](architecture.md) |
| IDE, CLI, authentication, headers, and requests | [Gateway and API](gateway-api.md) |
| Project, team, group and personal memory | [Collaborative memory](team-memory.md), [operating it](../memory/operations.md) |
| Contracts, PRE/POST capture, artifacts, and worker | [Evidence and evaluation](evidence.md) |
| Eligibility, score, reviewer, credit, appeal, and audit | [Claims and ledger](claims-ledger.md) |
| Windows, Docker, Ollama, Cline, Tailscale, and cloud | [Deployment and operations](operations.md) |
| Dashboard features, access, operations and walkthroughs | [Dashboard](../dashboard/README.md) |
| Verification, features, gaps, and acceptance gates | [Traceability and verification](traceability.md) |
| Design documents, legacy systems, and decisions | [Sources and legacy lineage](sources.md) |
| Agent workflows grouped by feature | [Repository skills catalog](../../../docs/skills.md) |

## What a teammate can do today

Use GitHub to branch and review code. Connect an IDE to the private gateway with a personal key and the project headers. Each request then gets the project, team, group and personal memory its author may read. An administrator keeps project memory in step with `main` through the sync script. A developer can submit an eligible claim and attach PRE/POST evidence, and a separate reviewer adjudicates it.

The product target adds trusted evidence capture, verified automatic adjudication, historical pricing, and richer team/claim administration. Code support, deployment, and end-to-end verification are separate milestones. The [verification record](traceability.md) describes what was observed.

## Maintenance

Use the route registrations, SQL migration, and Rust types to resolve questions about current behavior. Use the [source register](sources.md) for design intent. Update the relevant feature page and its verification entry whenever a change alters observable behavior or upgrades a design item to an implemented feature. Preserve provenance for measurements and state the environment, date, and sample size.
