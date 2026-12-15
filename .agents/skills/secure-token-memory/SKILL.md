---
name: secure-token-memory
description: Implement or operate Secure-Token Qdrant indexing, hybrid retrieval, exact response reuse, and GitHub commit or branch synchronization.
---

# Memory

Read [team memory and Git](../../../secure-token-rust/docs/handbook/team-memory.md). Use PostgreSQL for canonical memory text and Qdrant for the projection. Preserve org, team, project, commit and access-scope filtering on lookup and on rehydration. Redact before embedding, and treat retrieved text as untrusted input.

Keep semantic retrieval separate from exact response reuse. Match acceptance and context fingerprint for reuse. Carry path and commit provenance to the client. Check cold-embedding behavior because a generation can complete without injected memory.

The pilot has one current commit. Staged per-commit indexing, webhook inbox/deduplication, unchanged-file reuse, deletion handling and branch overlays are target design. Verify replay, exact commit, project denial and old/new visibility when implementing synchronization.
