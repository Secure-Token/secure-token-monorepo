---
name: secure-token-ledger
description: Change or verify Secure-Token simulated wallet funding, reserve solvency, settlement accounting, idempotency, and chained audit.
---

# Ledger

Read [accounting and audit](../../../secure-token-rust/docs/handbook/claims-ledger.md) and [data boundaries](../../../secure-token-rust/docs/handbook/architecture.md). Start with post_transfer, journal and ledger_entries in the Rust migration.

Make wallet and reserve changes through one scoped transfer in the transaction that owns the business decision. Verify per-tenant event-key deduplication, balanced signs, amount denomination, cap calculation and remaining reserve. Reconcile balances against journal entries and verify audit chain after a meaningful state change. Keep the synthetic pilot wallet amount distinct from real currency or provider units.

Historical per-model rates, priced reserve liabilities and post-settlement compensation remain target design. Use versioned inputs and explicit policy when implementing them.
