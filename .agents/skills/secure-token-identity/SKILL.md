---
name: secure-token-identity
description: Implement or troubleshoot Secure-Token organization membership, project access, scoped virtual keys, OAuth mapping, and developer onboarding.
---

# Identity

Read [gateway and API](../../../secure-token-rust/docs/handbook/gateway-api.md) and the [Windows runbook](../../../secure-token-rust/docs/windows-pilot.md) for the role and onboarding path.

Check actor derivation in st-gateway and project, membership and key behavior in st-store. Verify the authenticated organization and membership before interpreting client-provided team or project IDs. The developer, reviewer and organization admin roles have separate authority. A developer needs a permitted project and usable simulated wallet before model requests can succeed. Starter balances are explicit and atomic at account creation.

For changes, check successful authorized access plus a cross-project or cross-tenant denial. Keep named secret values out of tooling output, source and prompts. Virtual keys and optional management OAuth have distinct entry points.
