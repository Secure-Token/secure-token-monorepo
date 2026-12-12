"""Every provider role has work to do: reviewers take claims from the queue, escalate and annotate; seniors take
escalations; auditors flag; approvers return policies; claimants never see internal notes."""
import pytest
from sqlalchemy import update

from src.st_app.pool import service
from src.st_app.pool.auth import PoolError
from src.st_app.pool.db import tenant_scope
from src.st_app.pool.models import PoolClaimAssignment
from src.st_app.pool.rules import default_policy_config
from tests.pool_support import SYNTHETIC_RATE_CARD, file_claim, make_tenant, payload_for


def _manual_claim(tenant):
    claim = file_claim(tenant, payload_for(tenant, **{"failure.attribution_certainty": "PROBABLE"}))
    assert claim["status"] == "MANUAL_REVIEW"
    return tenant.run(service.get_claim, "admin", claim["claim_id"])


def _unassign(tenant, claim_id):
    with tenant_scope(tenant.org_id) as db:
        db.execute(update(PoolClaimAssignment).where(PoolClaimAssignment.claim_id == claim_id)
                   .values(status="COMPLETED"))
        db.commit()


def test_reviewer_takes_the_next_claim_and_queue_empties():
    tenant = make_tenant("Queue")
    view = _manual_claim(tenant)
    _unassign(tenant, view["claim_id"])
    assert tenant.run(service.review_queue_size, "reviewer2")["waiting"] >= 1
    taken = tenant.run(service.take_next_claim, "reviewer2")
    assert taken["claim_id"] == view["claim_id"]
    assert tenant.actors["reviewer2"].user_id in taken["assigned_reviewers"]
    with pytest.raises(PoolError) as empty:
        tenant.run(service.take_next_claim, "reviewer1")
    assert empty.value.code == "QUEUE_EMPTY"
    with pytest.raises(PoolError):
        tenant.run(service.take_next_claim, "claimant")  # not a reviewer


def test_escalated_claim_is_taken_by_another_owner_with_notes_hidden_from_the_claimant():
    tenant = make_tenant("Escalate")
    view = _manual_claim(tenant)
    reviewer = next(n for n, a in tenant.actors.items() if a.user_id == view["assigned_reviewers"][0])
    tenant.run(service.add_claim_note, reviewer, view["claim_id"], text="Usage looks inflated; check call 3.")
    escalated = tenant.run(service.escalate_claim, reviewer, view["claim_id"], reason="Needs a senior opinion",
                           expected_version=view["state_version"])
    assert escalated["status"] == "ESCALATED"
    with pytest.raises(PoolError):  # claimants never take claims from the queue
        tenant.run(service.take_next_claim, "claimant")
    taken = tenant.run(service.take_next_claim, "senior1")
    assert taken["claim_id"] == view["claim_id"]
    decided = tenant.run(service.decide, "senior1", view["claim_id"], outcome="REJECT", rationale="Not causal",
                         evidence_refs=["AC-1"], expected_version=taken["state_version"])
    assert decided["status"] == "REJECTED"
    tenant.run(service.add_claim_note, "auditor", view["claim_id"], text="Check the rejection pattern", flag=True)
    kinds = [n["kind"] for n in tenant.run(service.get_claim, "admin", view["claim_id"])["notes"]]
    assert kinds == ["note", "escalation", "flag"]
    assert "notes" not in tenant.run(service.get_claim, "claimant", view["claim_id"])
    with pytest.raises(PoolError):
        tenant.run(service.add_claim_note, "claimant", view["claim_id"], text="x", flag=True)  # only owners flag


def test_owner_returns_a_policy_which_is_resubmitted():
    tenant = make_tenant("Policy")
    draft = tenant.run(service.create_policy_draft, "author", "Returned", default_policy_config(SYNTHETIC_RATE_CARD))
    submitted = tenant.run(service.submit_policy, "author", draft["policy_version_id"], draft["state_version"])
    with pytest.raises(PoolError):  # claimants never touch policies
        tenant.run(service.return_policy, "claimant", draft["policy_version_id"], submitted["state_version"])
    returned = tenant.run(service.return_policy, "approver", draft["policy_version_id"], submitted["state_version"])
    assert returned["state"] == "DRAFT" and returned["policy_version_id"] != draft["policy_version_id"]
    again = tenant.run(service.submit_policy, "author", returned["policy_version_id"], returned["state_version"])
    assert again["state"] == "SUBMITTED"

