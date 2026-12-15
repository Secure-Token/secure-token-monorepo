---
name: secure-token-snapshots
description: Work on Secure-Token PRE and POST evidence, reproducible capture, snapshot jobs, runner integration, diffs, and protected artifacts.
---

# Snapshots

Read [evidence](../../../secure-token-rust/docs/handbook/evidence.md) and the [runner contract](../../../secure-token-rust/docs/sandbox-runner.md). Check SnapshotV1 and its comparator in st-core and the lease/job state in st-store.

Pin PRE and POST Git commits and preserve identical environment/workload hashes and comparable test totals. Represent a missing measurement as null. Keep exact evidence, artifacts, and redacted summaries traceable to their request and commit. A summary embedding is a search aid.

Use structured jobs tied to approved repositories and profiles. Keep execution authority with the trusted isolated runner. Validate pinned output, retry identity and lease behavior. Verify both comparable and mismatched evidence cases and report whether capture was manual, fixture-backed or independently executed.
