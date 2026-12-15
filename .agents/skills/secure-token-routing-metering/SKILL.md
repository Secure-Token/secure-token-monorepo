---
name: secure-token-routing-metering
description: Change model registration, candidate selection, cost hysteresis, fallback, admission limits, reservations, or token metering in Secure-Token.
---

# Routing metering

Read [routing and metering](../../../secure-token-rust/docs/handbook/gateway-api.md). Check st-gateway, st-core routing.rs, st-store and the organizations/request/model tables.

Use configured origin and exact alias semantics. For automatic switching, compare staying against switching plus context reload, require strict savings over the configured threshold, and enforce quality and dwell. Preserve the selected attempt's metadata. Verify appropriate fallback for pre-response retryable failure and preserve the disposition of terminal attempts.

Keep reservation and finalization consistent under retries and concurrency. Distinguish reported usage, estimates, unknown usage and zero-token reuse. Test budget and wallet caps, and avoid equating reported usage with provider invoice reconciliation.
