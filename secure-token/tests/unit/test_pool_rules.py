"""Child 16 §F scoring, windows, calculation, reserve and quorum boundaries (pure rules)."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from src.st_app.pool.fixtures import SYNTHETIC_RATE_CARD, eligible_payload, variant
from src.st_app.pool.rules import (
    FAIL,
    PASS,
    GateContext,
    Score,
    Vote,
    appeal_deadline,
    approval_blockers,
    calculate,
    claim_deadline,
    default_policy_config,
    evaluate_quorum,
    pick_reviewer,
    route_claim,
    schema_errors,
    score,
    within_window,
)

POLICY = default_policy_config(SYNTHETIC_RATE_CARD)
INTEGRITY = {name: PASS for name in ("signature_valid", "audience_valid", "export_not_expired", "nonce_unused",
                                      "export_not_revoked", "consent_valid", "schema_valid")}
TERMINAL = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def ctx(**overrides) -> GateContext:
    base = {"integrity": dict(INTEGRITY), "tenant_match": True, "claimant_authorized": True,
                "submitted_at": TERMINAL + timedelta(hours=1), "deadline_at": claim_deadline(TERMINAL, POLICY),
                "duplicate": False, "policy_active": True, "reserve_currency": "SIMCUR",
                "monthly_limit": Decimal("1000.000000"), "available_reserve": Decimal("1000.000000")}
    base.update(overrides)
    return GateContext(**base)


def test_fixture_matches_the_export_schema_and_rejects_prohibited_fields():
    assert schema_errors(eligible_payload()) == []
    assert schema_errors(variant(eligible_payload(), prompts=["secret prompt"]))
    assert schema_errors(variant(eligible_payload(), schema_version="other"))


def test_complete_eligible_fixture_auto_approves():
    routing = route_claim(eligible_payload(), ctx(), POLICY)
    assert routing.state == "AUTO_APPROVED", routing.triggers
    assert routing.score.total == Decimal("1.00")
    assert all(state == PASS for state in routing.gates.values())


@pytest.mark.parametrize("total, expected", [(Decimal("0.800"), "AUTO_APPROVED"), (Decimal("0.799"), "MANUAL_REVIEW")])
def test_score_threshold_boundary(total, expected):
    # Components chosen so S is exactly the boundary value; every hard gate passes.
    integrity = (total - Decimal("0.70")) / Decimal("0.30")
    forced = Score(integrity, Decimal(1), Decimal(1), Decimal(1))
    assert forced.total == total
    assert route_claim(eligible_payload(), ctx(), POLICY, score_override=forced).state == expected


def test_rubric_produces_exact_point_eight_from_partial_components():
    payload = variant(eligible_payload(), **{"acceptance.0.evidence_hash": None})  # D = 0.5
    payload["model_calls"][0]["usage_partial_categories"] = ["cached_read"]      # U = 0.5
    s = score(payload, integrity_ok=True)
    assert (s.integrity, s.causal, s.deterministic, s.usage) == (1, 1, Decimal("0.5"), Decimal("0.5"))
    assert s.total == Decimal("0.800")


def test_failed_hard_gate_blocks_auto_approval_despite_perfect_score():
    routing = route_claim(eligible_payload(), ctx(), POLICY, score_override=Score(*(Decimal(1),) * 4))
    assert routing.state == "AUTO_APPROVED"
    blocked = route_claim(variant(eligible_payload(), **{"snapshots.post.present": False}), ctx(), POLICY,
                          score_override=Score(*(Decimal(1),) * 4))
    assert blocked.state == "MANUAL_REVIEW"
    assert any("post_evidence_complete" in trigger for trigger in blocked.triggers)


@pytest.mark.parametrize("gate, code", [("signature_valid", "INVALID_SIGNATURE"), ("audience_valid", "INVALID_AUDIENCE"),
                                        ("nonce_unused", "NONCE_REPLAY"), ("export_not_expired", "EXPORT_EXPIRED"),
                                        ("export_not_revoked", "EXPORT_REVOKED"), ("consent_valid", "CONSENT_REVOKED")])
def test_integrity_failures_reject(gate, code):
    routing = route_claim(eligible_payload(), ctx(integrity=INTEGRITY | {gate: FAIL}), POLICY)
    assert (routing.state, routing.reason_code) == ("REJECTED", code)


@pytest.mark.parametrize("status", ["ESTIMATED", "MISSING", "UNAVAILABLE", "CONFLICTING"])
def test_unverified_usage_is_never_zero_and_routes_manual(status):
    payload = variant(eligible_payload(), **{"model_calls.0.usage_status": status})
    routing = route_claim(payload, ctx(), POLICY)
    assert routing.state == "MANUAL_REVIEW"
    assert routing.gates["verified_central_usage_present"] == "UNKNOWN"
    assert routing.score.usage == 0
    missing = variant(eligible_payload(), **{"model_calls.0.token_categories": {"input": None, "output": None}})
    assert route_claim(missing, ctx(), POLICY).gates["verified_central_usage_present"] == "UNKNOWN"


def test_local_only_usage_is_excluded_and_rejected():
    payload = eligible_payload()
    payload["model_calls"] = [call for call in payload["model_calls"] if call["execution_class"] == "LOCAL"]
    routing = route_claim(payload, ctx(), POLICY)
    assert (routing.state, routing.reason_code) == ("REJECTED", "NO_CENTRAL_USAGE")


@pytest.mark.parametrize("change, code", [
    ({"failure.category": "USER_CANCELLED"}, "USER_CANCELLED"),
    ({"failure.category": "BUDGET_EXCEEDED"}, "EXCLUDED_BUDGET_EXCEEDED"),
    ({"task.requirement_modified_after_r2": True}, "REQUIREMENT_CHANGED_AFTER_R2"),
    ({"snapshots.pre.valid": False, "snapshots.pre.defect_attribution": "USER"}, "PRE_SNAPSHOT_USER_DEFECT"),
    ({"task.reached_running": False}, "TASK_NEVER_RAN"),
])
def test_hard_exclusions_reject_and_skip_manual_review(change, code):
    routing = route_claim(variant(eligible_payload(), **change), ctx(), POLICY)
    assert (routing.state, routing.reason_code) == ("REJECTED", code)


def test_uncertain_attribution_routes_manual_with_two_person_quorum():
    routing = route_claim(variant(eligible_payload(), **{"failure.attribution_certainty": "MIXED"}), ctx(), POLICY)
    assert routing.state == "MANUAL_REVIEW" and routing.requires_two_person
    unknown = route_claim(variant(eligible_payload(), **{"failure.attribution_certainty": "UNKNOWN"}), ctx(), POLICY)
    assert unknown.state == "MANUAL_REVIEW"
    probable = route_claim(variant(eligible_payload(), **{"failure.attribution_certainty": "PROBABLE"}), ctx(), POLICY)
    assert probable.state == "MANUAL_REVIEW" and not probable.requires_two_person
    assert "UNCERTAIN_ATTRIBUTION" in probable.triggers
    partly = variant(eligible_payload(), **{"model_calls.0.causally_linked": True})
    partly["model_calls"].append(dict(partly["model_calls"][0], call_ref="call-2", causally_linked=False))
    mixed = route_claim(partly, ctx(), POLICY)
    assert mixed.score.causal == Decimal("0.5") and mixed.requires_two_person


def test_no_active_policy_is_evidence_only_without_calculation():
    routing = route_claim(eligible_payload(), ctx(policy_active=False), None)
    assert (routing.state, routing.calculation) == ("EVIDENCE_ONLY", None)


def test_claim_and_appeal_windows_are_inclusive_to_the_microsecond():
    deadline = claim_deadline(TERMINAL, POLICY)
    assert deadline == TERMINAL + timedelta(hours=24)
    assert within_window(deadline, deadline)
    assert within_window(deadline - timedelta(microseconds=1), deadline)
    assert not within_window(deadline + timedelta(microseconds=1), deadline)
    late = route_claim(eligible_payload(), ctx(submitted_at=deadline + timedelta(microseconds=1)), POLICY)
    assert (late.state, late.reason_code) == ("REJECTED", "CLAIM_WINDOW_CLOSED")
    appeal = appeal_deadline(TERMINAL, POLICY)
    assert appeal == TERMINAL + timedelta(hours=72)
    assert within_window(appeal, appeal) and not within_window(appeal + timedelta(microseconds=1), appeal)


def _single_call(tokens: int, category: str = "input") -> dict:
    payload = eligible_payload()
    payload["model_calls"] = [dict(payload["model_calls"][0], token_categories={category: tokens})]
    return payload


def test_calculation_vectors_from_the_spec():
    million = calculate(_single_call(1_000_000), POLICY, "SIMCUR")
    assert (million.reserve_debit, million.credit_quantity) == (Decimal("2.500000"), 1_000_000)
    one = calculate(_single_call(1), POLICY, "SIMCUR")
    assert one.raw_debit == Decimal("0.0000025")
    assert (one.reserve_debit, one.credit_quantity) == (Decimal("0.000003"), 1)  # ceiling, never under-debit


def test_non_billable_and_local_tokens_are_excluded_from_credit_and_debit():
    calc = calculate(eligible_payload(), POLICY, "SIMCUR")
    assert calc.eligible_tokens == 48_000  # 40k input + 8k output; cached (non-billable) and local excluded
    reasons = {(line.call_ref, line.token_category): line.exclusion_reason for line in calc.lines}
    assert reasons[("call-1", "cached_read")] == "NON_BILLABLE_CATEGORY"
    assert reasons[("call-local", "input")] == "LOCAL_EXCLUDED"
    assert calc.reserve_debit == Decimal("0.180000")  # 0.04*2.5 + 0.008*10


def test_currency_mismatch_and_missing_rate_block_auto_approval():
    assert "CURRENCY_MISMATCH" in calculate(eligible_payload(), POLICY, "OTHER").issues
    routing = route_claim(eligible_payload(), ctx(reserve_currency="OTHER"), POLICY)
    assert routing.state == "MANUAL_REVIEW"
    unpriced = variant(eligible_payload(), **{"model_calls.0.model": "unpriced-model"})
    assert route_claim(unpriced, ctx(), POLICY).state == "MANUAL_REVIEW"


def test_reserve_ratio_exactly_ten_percent_auto_and_above_requires_two_person():
    debit = calculate(eligible_payload(), POLICY, "SIMCUR").reserve_debit  # 0.18
    exact = route_claim(eligible_payload(), ctx(monthly_limit=debit * 10, available_reserve=debit * 10), POLICY)
    assert exact.state == "AUTO_APPROVED" and exact.reserve_ratio == Decimal("0.1")
    above = route_claim(eligible_payload(), ctx(monthly_limit=debit * 10 - Decimal("0.000001"),
                                                available_reserve=Decimal(5)), POLICY)
    assert above.state == "MANUAL_REVIEW" and above.requires_two_person
    assert "RESERVE_RATIO_ABOVE_THRESHOLD" in above.triggers


def test_insufficient_reserve_routes_manual_and_zero_limit_cannot_auto():
    short = route_claim(eligible_payload(), ctx(available_reserve=Decimal("0.1")), POLICY)
    assert short.state == "MANUAL_REVIEW" and short.gates["reserve_available"] == FAIL
    assert route_claim(eligible_payload(), ctx(monthly_limit=Decimal(0)), POLICY).state == "MANUAL_REVIEW"


def test_reviewers_cannot_waive_integrity_or_missing_usage():
    gates = {"signature_valid": PASS, "verified_central_usage_present": "UNKNOWN", "tenant_match": PASS}
    assert approval_blockers(gates) == ["verified_central_usage_present"]


def test_quorum_rules():
    assert evaluate_quorum([Vote("r1", "CLAIM_REVIEWER", "APPROVE")], 1, False) == ("FINAL", "APPROVE")
    assert evaluate_quorum([Vote("r1", "CLAIM_REVIEWER", "APPROVE")], 2, True)[0] == "PENDING"
    two_plain = [Vote("r1", "CLAIM_REVIEWER", "APPROVE"), Vote("r2", "CLAIM_REVIEWER", "APPROVE")]
    assert evaluate_quorum(two_plain, 2, True)[0] == "PENDING"  # a senior is mandatory
    mixed = [Vote("r1", "CLAIM_REVIEWER", "APPROVE"), Vote("s1", "SENIOR_REVIEWER", "REJECT")]
    assert evaluate_quorum(mixed, 2, True) == ("CONFLICT", None)  # escalate, no majority guess
    same_twice = [Vote("r1", "SENIOR_REVIEWER", "APPROVE"), Vote("r1", "SENIOR_REVIEWER", "APPROVE")]
    assert evaluate_quorum(same_twice, 2, True)[0] == "PENDING"  # duplicate reviewer counts once


def test_least_loaded_reviewer_with_stable_tie_breaks():
    old = datetime(2026, 1, 1, tzinfo=UTC)
    candidates = [
        {"reviewer_id": "b", "open_assignments": 1, "last_assigned_at": old},
        {"reviewer_id": "c", "open_assignments": 0, "last_assigned_at": old + timedelta(days=1)},
        {"reviewer_id": "a", "open_assignments": 0, "last_assigned_at": old + timedelta(days=1)},
        {"reviewer_id": "d", "open_assignments": 0, "last_assigned_at": None},
        {"reviewer_id": "full", "open_assignments": 10, "last_assigned_at": None},
    ]
    assert pick_reviewer(candidates, 10)["reviewer_id"] == "d"
    assert pick_reviewer(candidates[:3], 10)["reviewer_id"] == "a"
    assert pick_reviewer([candidates[-1]], 10) is None


def test_outbox_retry_schedule_matches_spec():
    from src.st_app.pool.rules import (
        RETRY_CAP_SECONDS,
        is_retryable_status,
        retry_delay_seconds,
    )
    assert [retry_delay_seconds(n, 0.5) for n in (1, 2, 3, 4)] == [1.0, 2.0, 4.0, 8.0]  # centre of jitter
    assert retry_delay_seconds(1, 0.0) == pytest.approx(0.8) and retry_delay_seconds(1, 0.999999) == pytest.approx(1.2)
    assert retry_delay_seconds(20, 0.999) == RETRY_CAP_SECONDS  # 15-minute cap includes jitter
    assert retry_delay_seconds(3, 0.5, retry_after=42) == 42.0  # Retry-After honoured
    assert [is_retryable_status(s) for s in (None, 408, 429, 500, 503, 400, 401, 404, 409)] == \
        [True, True, True, True, True, False, False, False, False]
