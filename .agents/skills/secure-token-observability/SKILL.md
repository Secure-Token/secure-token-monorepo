---
name: secure-token-observability
description: Verify Secure-Token changes, investigate telemetry, review analytics and benchmark gateway, memory, claims, and deployment behavior.
---

# Observability

Read [verification](../../../secure-token-rust/docs/handbook/traceability.md). Use the Rust CI commands and tests/e2e.py with disposable services. Observe the relevant permission, replay, failure, and recovery cases alongside the successful path.

Track request ID, actor scope, commit provenance, usage basis, stream completion, outcome, and wallet/reserve evidence in sanitized summaries. Separate gateway overhead from Ollama latency by pairing requests under the same workload and reporting sample count and warm state. Mark fixture observations as fixture observations.

Use dashboard and analytics routes to confirm spend, quality and reserve outputs. A readiness response alone does not verify the worker, model, vector freshness, or remote team access.
