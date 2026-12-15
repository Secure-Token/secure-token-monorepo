---
name: secure-token-contracts
description: Implement Secure-Token requirements, acceptance criteria, versioned approval, and covered request binding.
---

# Contracts

Read [contracts and execution evidence](../../../secure-token-rust/docs/handbook/evidence.md). Use st-api contract handlers and st-store workspace.rs to determine the wire shape and approval authority.

Capture observable criteria and the intended repository scope. Bind approval to the exact body hash and version. Treat a material revision as a distinct version in the design and preserve older execution evidence. Covered generation supplies both project scope and the approved contract ID/version.

Verify rejection of an unapproved or mismatched contract, and correlate the accepted request ID with the approved version. The current approval record is authenticated application state. Describe cryptographic signature or automated requirement refinement only when implemented.
