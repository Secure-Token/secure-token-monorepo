from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from .policy_registry import CONFIDENCE_AUTOMATION_THRESHOLD


def evaluate_confidence_gate(
    confidence: Decimal | None,
    has_missing_critical_evidence: bool = False,
    has_contradiction: bool = False,
    unknown_cause: bool = False,
) -> str:
    """Apply the inclusive 0.70 threshold only as a gate for considering automation."""
    if has_missing_critical_evidence or has_contradiction or unknown_cause or confidence is None:
        return "MANUAL_REVIEW"
    if confidence >= CONFIDENCE_AUTOMATION_THRESHOLD:
        return "AUTOMATION_ELIGIBLE"
    return "MANUAL_REVIEW"


def select_effective_pricing_rate(rates: list[dict], call_started_at: datetime) -> Decimal | None:
    """Select effective-dated historical pricing rate; never apply future rates retroactively."""
    eligible = [
        r
        for r in rates
        if r["effective_from"] <= call_started_at
        and (r.get("effective_to") is None or call_started_at < r["effective_to"])
    ]
    if not eligible:
        return None
    eligible.sort(key=lambda r: r["effective_from"], reverse=True)
    return Decimal(str(eligible[0]["rate_per_million"]))


def calculate_claim_compensation(
    usage_rows: list[dict],
    rates: list[dict],
    compensation_factor: Decimal | None,
    per_execution_cap: Decimal | None = None,
) -> dict:
    """Calculate compensation from verified usage and historical pricing, or block explicitly."""
    if compensation_factor is None:
        return {"outcome": "BLOCKED", "reason_code": "UNAPPROVED_COMPENSATION_FACTOR", "total_amount": None, "lines": []}

    lines: list[dict] = []
    total = Decimal(0)
    for row in usage_rows:
        if row.get("usage_status") != "REPORTED":
            return {"outcome": "BLOCKED", "reason_code": "UNVERIFIED_OR_MISSING_USAGE", "total_amount": None, "lines": []}
        input_tokens = row.get("input_tokens")
        output_tokens = row.get("output_tokens")
        if input_tokens is None or output_tokens is None or input_tokens < 0 or output_tokens < 0:
            return {"outcome": "BLOCKED", "reason_code": "INVALID_OR_NULL_USAGE", "total_amount": None, "lines": []}
        rate = select_effective_pricing_rate(rates, row["started_at"])
        if rate is None:
            return {"outcome": "BLOCKED", "reason_code": "MISSING_HISTORICAL_PRICING", "total_amount": None, "lines": []}

        tokens = Decimal(input_tokens + output_tokens)
        raw_amount = (tokens / Decimal(1_000_000)) * rate * compensation_factor
        amount = raw_amount.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
        lines.append({"model_call_id": row["model_call_id"], "amount": str(amount)})
        total += amount

    if per_execution_cap is not None and total > per_execution_cap:
        total = per_execution_cap.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)

    outcome = "ZERO" if total == 0 else ("PARTIAL" if compensation_factor < Decimal(1) else "FULL")
    return {"outcome": outcome, "reason_code": "CALCULATED", "total_amount": str(total), "lines": lines}


def reconcile_ledger(pool_entries: list[dict], wallet_entries: list[dict]) -> dict:
    """Reconcile pool payouts against wallet credits by claim_id."""
    pool_by_claim: dict[str, Decimal] = {}
    wallet_by_claim: dict[str, Decimal] = {}
    for entry in pool_entries:
        cid = entry.get("claim_id")
        if cid:
            pool_by_claim[cid] = pool_by_claim.get(cid, Decimal(0)) + Decimal(str(entry["amount"]))
    for entry in wallet_entries:
        cid = entry.get("claim_id")
        if cid:
            wallet_by_claim[cid] = wallet_by_claim.get(cid, Decimal(0)) + Decimal(str(entry["amount"]))

    mismatches = []
    for cid in sorted(set(pool_by_claim) | set(wallet_by_claim)):
        p_amt = pool_by_claim.get(cid, Decimal(0))
        w_amt = wallet_by_claim.get(cid, Decimal(0))
        if p_amt != w_amt:
            mismatches.append({"claim_id": cid, "pool_amount": str(p_amt), "wallet_amount": str(w_amt)})

    return {
        "reconciled": len(mismatches) == 0,
        "claims_checked": len(set(pool_by_claim) | set(wallet_by_claim)),
        "mismatches": mismatches,
    }
