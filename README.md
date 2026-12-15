# Secure-Token monorepo

This repository brings the Rust implementation and both legacy Secure-Token projects into one Git checkout.

| Directory | Contents |
| --- | --- |
| [secure-token-rust](secure-token-rust/README.md) | Rust gateway, worker, CLI, dashboard, and deployment files |
| [secure-token](secure-token/README.md) | Legacy Python workflow and simulated insurance pool |
| [securetoken](securetoken/README.md) | Legacy TypeScript gateway and Team Memory console |
| [report](report/SECURE_TOKEN_ANALYSIS.md) | Integration analysis and requirements traceability |

The Rust workspace is the current integration track. Its README covers setup, verification, and remaining Phase 3 work.

Read the [engineering handbook](secure-token-rust/docs/handbook/README.md) for architecture, API, evidence, memory, claims, deployment, and verification. The [Secure-Token skills catalog](docs/skills.md) links reusable instructions for working on each feature.
