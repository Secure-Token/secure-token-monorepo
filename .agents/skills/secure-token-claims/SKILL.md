---
name: secure-token-claims
description: Work on Secure-Token claim eligibility, evidence review, Q-score, fault attribution, reimbursements, and appeals.
---

# Claims

Read [claims and ledger](../../../secure-token-rust/docs/handbook/claims-ledger.md). Locate eligibility and transitions in st-store claims.rs and score/decision rules in st-core quality.rs.

First prove claimant ownership, covered request, reported usage and applicable window. Next assess comparable evidence and attribute cause independently of Q. Keep unknown and low-confidence cases with a reviewer. Preserve separation of requester and reviewer and the reason recorded with the decision.

Check claim caps and reserve before posting. Preserve repeated submission behavior and the time-bounded appeal. Automation needs independently trusted evidence and a versioned policy. A poorly rated response alone is not authority to award credits.
