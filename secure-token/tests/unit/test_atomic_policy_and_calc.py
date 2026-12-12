from datetime import UTC, datetime, timedelta
from decimal import Decimal

from src.st_app.claim_engine import (
    calculate_claim_compensation,
    evaluate_confidence_gate,
    reconcile_ledger,
    select_effective_pricing_rate,
)
from src.st_app.policy_registry import (
    CONTROLLED_VOCABULARIES,
    UNAPPROVED_POLICY_PARAMETERS,
)


def test_unapproved_policy_parameters_are_marked_unavailable():
    assert UNAPPROVED_POLICY_PARAMETERS["compensation_factor"] == "UNAVAILABLE"
    assert "WITHHELD" in CONTROLLED_VOCABULARIES["claim_status"]


def test_confidence_threshold_boundary_cases():
    assert evaluate_confidence_gate(Decimal("0.69")) == "MANUAL_REVIEW"
    assert evaluate_confidence_gate(Decimal("0.70")) == "AUTOMATION_ELIGIBLE"
    assert evaluate_confidence_gate(Decimal("0.71")) == "AUTOMATION_ELIGIBLE"
    assert evaluate_confidence_gate(Decimal("0.95"), has_missing_critical_evidence=True) == "MANUAL_REVIEW"
    assert evaluate_confidence_gate(Decimal("0.95"), has_contradiction=True) == "MANUAL_REVIEW"
    assert evaluate_confidence_gate(None) == "MANUAL_REVIEW"


def test_calculation_blocks_on_unapproved_factor_and_null_usage():
    now = datetime.now(UTC)
    rates = [{"effective_from": now - timedelta(days=1), "effective_to": None, "rate_per_million": "2.00"}]
    usage = [{"model_call_id": "c1", "usage_status": "REPORTED", "input_tokens": 500_000, "output_tokens": 500_000, "started_at": now}]

    blocked = calculate_claim_compensation(usage, rates, compensation_factor=None)
    assert blocked["outcome"] == "BLOCKED"
    assert blocked["reason_code"] == "UNAPPROVED_COMPENSATION_FACTOR"
    assert blocked["total_amount"] is None

    null_usage = [{"model_call_id": "c1", "usage_status": "NOT_REPORTED", "input_tokens": None, "output_tokens": None, "started_at": now}]
    blocked_null = calculate_claim_compensation(null_usage, rates, compensation_factor=Decimal("1.0"))
    assert blocked_null["outcome"] == "BLOCKED"
    assert blocked_null["reason_code"] == "UNVERIFIED_OR_MISSING_USAGE"


def test_historical_pricing_and_ledger_reconciliation():
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    t1 = datetime(2026, 6, 1, tzinfo=UTC)
    rates = [
        {"effective_from": t0, "effective_to": t1, "rate_per_million": "1.00"},
        {"effective_from": t1, "effective_to": None, "rate_per_million": "5.00"},
    ]
    assert select_effective_pricing_rate(rates, datetime(2026, 3, 1, tzinfo=UTC)) == Decimal("1.00")
    assert select_effective_pricing_rate(rates, datetime(2026, 7, 1, tzinfo=UTC)) == Decimal("5.00")

    rec = reconcile_ledger(
        [{"claim_id": "clm-1", "amount": "10.00"}],
        [{"claim_id": "clm-1", "amount": "10.00"}],
    )
    assert rec["reconciled"] is True
    assert rec["mismatches"] == []
