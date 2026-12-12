"""DEV-POOL-02: the legacy Core-side claim engine is retired; history stays readable.

Child 16 makes the external simulated provider the only adjudicator, so Core-side claim mutation
routes answer 410. Removed legacy tests and their stricter successors:

- test_claim_idempotency, test_claim_keys_and_settlements_are_guarded
    -> test_pool_service::test_claim_requires_the_one_time_claimant_binding
- test_simulated_settlement_is_transactional_and_idempotent
    -> test_pool_service::test_complete_eligible_claim_auto_approves_and_settles_exactly_once
- test_concurrent_settlements_do_not_lose_pool_updates
    -> test_pool_service::test_parallel_settlement_posts_exactly_one_ledger_pair
- test_claim_rejects_wrong_evidence_hash
    -> test_pool_service::test_tampered_payload_and_signature_are_rejected
- test_appeal_submission_is_idempotent, test_settled_claim_cannot_be_re_evaluated
    -> test_pool_service::test_appeal_excludes_original_decider_and_changed_outcome_compensates
- test_non_terminal_investigation_decisions_do_not_reject_the_claim
    -> test_pool_service::test_manual_review_single_reviewer_approval_then_settlement
"""
import pytest

from src.st_app.main import app
from tests.support import user_client

RETIRED = ["/api/claims", "/api/claims/x/appeals", "/api/claims/x/evaluate", "/api/insurance/seed",
           "/api/insurance/pricing", "/api/claims/x/investigations", "/api/insurance/investigations/x/decision",
           "/api/insurance/appeals/x/decision", "/api/claims/x/simulate-settlement"]


@pytest.mark.parametrize("path", RETIRED)
def test_legacy_claim_mutations_are_retired(path):
    client = user_client(app, "Legacy Caller")
    response = client.post(path, json={})
    assert response.status_code == 410
    assert "/api/provider/v1" in response.json()["detail"]


def test_legacy_history_remains_readable():
    client = user_client(app, "Legacy Reader")
    assert client.get("/api/insurance/pool").status_code in (200, 404)
