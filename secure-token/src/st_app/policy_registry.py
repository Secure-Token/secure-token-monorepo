from decimal import Decimal

CONTROLLED_VOCABULARIES = {
    "claim_status": (
        "SUBMITTED",
        "ELIGIBILITY_REVIEW",
        "INVESTIGATING",
        "AWAITING_EVIDENCE",
        "WITHHELD",
        "APPROVED",
        "PARTIALLY_APPROVED",
        "REJECTED",
        "SETTLED",
        "WITHDRAWN",
    ),
    "investigation_status": ("OPEN", "UNDER_REVIEW", "AWAITING_EVIDENCE", "ESCALATED", "CONCLUDED", "INCONCLUSIVE", "CLOSED"),
    "finding_status": ("PROPOSED", "CONFIRMED", "DISMISSED", "RETURNED_FOR_EVIDENCE"),
    "calculation_outcome": ("FULL", "PARTIAL", "ZERO", "BLOCKED"),
    "settlement_status": ("PENDING", "POSTED", "FAILED", "RECOVERY", "REVERSED"),
    "evidence_preservation": ("ACTIVE", "HOLD", "EXPIRED", "DELETED", "UNAVAILABLE"),
    "usage_status": ("REPORTED", "ZERO", "NOT_REPORTED", "UNAVAILABLE", "NOT_APPLICABLE", "PENDING", "INVALID"),
    "appeal_status": ("SUBMITTED", "UNDER_REVIEW", "CONFIRMED", "CHANGED", "REMANDED", "REJECTED"),
}

CONFIDENCE_AUTOMATION_THRESHOLD = Decimal("0.70")
CLAIM_WINDOW_HOURS = 72

# Draft rulebook parameters remain explicitly unapproved until configured by an authorized policy version.
UNAPPROVED_POLICY_PARAMETERS = {
    "compensation_factor": "UNAVAILABLE",
    "reserve_allocation_policy": "UNAVAILABLE",
    "retention_extension_days": "UNAVAILABLE",
    "per_execution_cap": "UNAVAILABLE",
}
