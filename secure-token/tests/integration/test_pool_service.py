"""Child 16 end-to-end Pool behaviour at the service boundary, against real PostgreSQL + RLS."""
import threading
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from src.st_app.crypto_primitives import utcnow
from src.st_app.pool import service
from src.st_app.pool.auth import PoolError
from src.st_app.pool.db import tenant_scope
from src.st_app.pool.models import SimulatedLedgerEntry
from tests.pool_support import activate_policy, file_claim, make_tenant, payload_for


@pytest.fixture(scope="module")
def tenant_a():
    return make_tenant("A")


def _ledger(tenant, claim_id):
    with tenant_scope(tenant.org_id) as db:
        return db.scalars(select(SimulatedLedgerEntry).where(SimulatedLedgerEntry.claim_id == claim_id)
                          .order_by(SimulatedLedgerEntry.idempotency_key)).all()


def _code(excinfo):
    return excinfo.value.code


# ------------------------------------------------------------------ happy path: auto approval + settlement
def test_complete_eligible_claim_auto_approves_and_settles_exactly_once(tenant_a):
    claim = file_claim(tenant_a)
    assert claim["status"] == "SETTLEMENT_PENDING" and claim["reason_code"] == "ALL_GATES_PASSED"
    settled = tenant_a.run(service.settle, "ledger", claim["claim_id"])
    assert settled["status"] == "SETTLED" and settled["credit_quantity"] == 48_000
    again = tenant_a.run(service.settle, "ledger", claim["claim_id"])
    assert again["state_version"] == settled["state_version"]  # idempotent: no second posting
    entries = _ledger(tenant_a, claim["claim_id"])
    detail = tenant_a.run(service.get_claim, "admin", claim["claim_id"])
    final = next(d for d in detail["decisions"] if d["kind"] == "FINAL")
    assert final["decider_type"] == "POLICY_ENGINE"
    prefix = f"pool:settle:{claim['claim_id']}:{final['decision_id']}"
    assert [e.idempotency_key for e in entries] == [f"{prefix}:claimant-credit", f"{prefix}:reserve-debit"]
    assert {e.account: (e.reserve_delta, e.credit_delta) for e in entries} == {
        "RESERVE": (Decimal("-0.180000"), 0), "CLAIMANT_CREDIT": (Decimal(0), 48_000)}
    assert all(e.is_simulated for e in entries)
    assert tenant_a.run(service.reconcile, "auditor")["balanced"]


def test_settlement_is_system_ledger_only(tenant_a):
    claim = file_claim(tenant_a)
    for role in ("admin", "owner", "senior1", "claimant"):
        with pytest.raises(PoolError) as exc:
            tenant_a.run(service.settle, role, claim["claim_id"])
        assert _code(exc) == "FORBIDDEN"


def test_claimant_view_masks_review_internals(tenant_a):
    claim = file_claim(tenant_a)
    mine = tenant_a.run(service.get_claim, "claimant", claim["claim_id"])
    assert "gates" not in mine and "score" not in mine and "transitions" not in mine
    with pytest.raises(PoolError) as exc:
        tenant_a.run(service.get_claim, "claimant2", claim["claim_id"])
    assert _code(exc) == "NOT_FOUND"


# ------------------------------------------------------------------ export verification
@pytest.mark.parametrize("override, code", [
    ({"audience": "someone-else"}, "INVALID_AUDIENCE"),
    ({"key_id": "unknown-key"}, "INVALID_SIGNATURE"),
    ({"payload_hash": "0" * 64}, "INVALID_SIGNATURE"),
    ({"version": "v0"}, "SCHEMA_INVALID"),
])
def test_export_manifest_failures_are_terminal_with_stable_codes(tenant_a, override, code):
    envelope, _ = tenant_a.export(**override)
    with pytest.raises(PoolError) as exc:
        tenant_a.run(service.verify_export, "integration", envelope)
    assert _code(exc) == code


def test_tampered_payload_and_signature_are_rejected(tenant_a):
    envelope, _ = tenant_a.export()
    envelope["payload"]["model_calls"][0]["token_categories"]["output"] = 9_000_000
    with pytest.raises(PoolError) as exc:
        tenant_a.run(service.verify_export, "integration", envelope)
    assert _code(exc) == "INVALID_SIGNATURE"
    envelope, _ = tenant_a.export()
    envelope["signature"] = envelope["signature"][:-4] + "AAA="
    with pytest.raises(PoolError) as exc:
        tenant_a.run(service.verify_export, "integration", envelope)
    assert _code(exc) == "INVALID_SIGNATURE"


def test_expired_export_and_nonce_replay(tenant_a):
    envelope, _ = tenant_a.export()
    with pytest.raises(PoolError) as exc:
        tenant_a.run(service.verify_export, "integration", envelope, now=utcnow() + timedelta(days=365 * 80))
    assert _code(exc) == "EXPORT_EXPIRED"
    envelope, _ = tenant_a.export()
    assert tenant_a.run(service.verify_export, "integration", envelope)["verification_status"] == "VERIFIED"
    with pytest.raises(PoolError) as exc:
        tenant_a.run(service.verify_export, "integration", envelope)
    assert _code(exc) == "NONCE_REPLAY"


def test_only_integration_service_verifies_exports(tenant_a):
    envelope, _ = tenant_a.export()
    with pytest.raises(PoolError) as exc:
        tenant_a.run(service.verify_export, "admin", envelope)
    assert _code(exc) == "FORBIDDEN"


# ------------------------------------------------------------------ claimant binding, duplicates, idempotency
def test_claim_requires_the_one_time_claimant_binding(tenant_a):
    envelope, token = tenant_a.export()
    tenant_a.run(service.verify_export, "integration", envelope)
    export_id = envelope["manifest"]["export_id"]
    with pytest.raises(PoolError) as exc:
        tenant_a.run(service.submit_claim, "claimant", export_id=export_id, claim_token="ct_wrong",
                     idempotency_key="k-wrong")
    assert _code(exc) == "NOT_FOUND"
    first = tenant_a.run(service.submit_claim, "claimant", export_id=export_id, claim_token=token,
                         idempotency_key="k-1")
    replay = tenant_a.run(service.submit_claim, "claimant", export_id=export_id, claim_token=token,
                          idempotency_key="k-1")
    assert replay["claim_id"] == first["claim_id"]  # same key + same request -> original response
    with pytest.raises(PoolError) as exc:
        tenant_a.run(service.submit_claim, "claimant", export_id=export_id, claim_token=token,
                     idempotency_key="k-2")
    assert _code(exc) == "DUPLICATE_CLAIM"
    with pytest.raises(PoolError) as exc:
        tenant_a.run(service.submit_claim, "claimant", export_id=str(uuid4()), claim_token=token,
                     idempotency_key="k-1")
    assert _code(exc) == "IDEMPOTENCY_CONFLICT"


def test_revoked_export_blocks_new_claims(tenant_a):
    envelope, token = tenant_a.export()
    tenant_a.run(service.verify_export, "integration", envelope)
    tenant_a.run(service.revoke_export, "integration", envelope["manifest"]["export_id"])
    with pytest.raises(PoolError) as exc:
        tenant_a.run(service.submit_claim, "claimant", export_id=envelope["manifest"]["export_id"],
                     claim_token=token, idempotency_key=f"k-{uuid4()}")
    assert _code(exc) == "CONSENT_REVOKED"


def test_cross_tenant_claim_ids_are_not_found():
    tenant_a, tenant_b = make_tenant("A2"), make_tenant("B2")
    claim = file_claim(tenant_a)
    for role in ("admin", "auditor", "senior1", "ledger"):
        with pytest.raises(PoolError) as exc:
            tenant_b.run(service.get_claim, role, claim["claim_id"])
        assert _code(exc) == "NOT_FOUND"
    with pytest.raises(PoolError) as exc:
        tenant_b.run(service.settle, "ledger", claim["claim_id"])
    assert _code(exc) == "NOT_FOUND"
    assert tenant_b.run(service.list_claims, "admin") == []
    # B's integration cannot verify an export signed for A (audience is A).
    envelope, _ = tenant_a.export()
    with pytest.raises(PoolError) as exc:
        tenant_b.run(service.verify_export, "integration", envelope)
    assert _code(exc) == "INVALID_SIGNATURE"  # A's key id is unknown inside B


# ------------------------------------------------------------------ routing outcomes
def test_hard_exclusion_rejects_without_review(tenant_a):
    claim = file_claim(tenant_a, payload_for(tenant_a, **{"failure.category": "USER_CANCELLED"}))
    assert (claim["status"], claim["reason_code"]) == ("REJECTED", "USER_CANCELLED")


def test_no_active_policy_is_evidence_only():
    tenant = make_tenant("NoPolicy", with_policy=False)
    claim = file_claim(tenant)
    assert claim["status"] == "EVIDENCE_ONLY" and claim["credit_quantity"] is None


def test_late_claim_is_rejected_by_window(tenant_a):
    late = payload_for(tenant_a)
    late["task"]["terminal_at"] = (utcnow() - timedelta(hours=24, seconds=5)).isoformat()
    claim = file_claim(tenant_a, late)
    assert (claim["status"], claim["reason_code"]) == ("REJECTED", "CLAIM_WINDOW_CLOSED")


# ------------------------------------------------------------------ manual review
def test_manual_review_single_reviewer_approval_then_settlement():
    tenant = make_tenant("Manual")
    claim = file_claim(tenant, payload_for(tenant, **{"failure.attribution_certainty": "PROBABLE"}))
    assert claim["status"] == "MANUAL_REVIEW"
    view = tenant.run(service.get_claim, "admin", claim["claim_id"])
    assert len(view["assigned_reviewers"]) == 1
    reviewer = next(n for n, a in tenant.actors.items() if a.user_id == view["assigned_reviewers"][0])
    decided = tenant.run(service.decide, reviewer, claim["claim_id"], outcome="APPROVE", rationale="Causal path ok",
                         evidence_refs=["AC-1"], expected_version=view["state_version"])
    assert decided["status"] == "SETTLEMENT_PENDING"
    assert tenant.run(service.settle, "ledger", claim["claim_id"])["status"] == "SETTLED"


def test_reviewer_cannot_approve_when_usage_unverified():
    tenant = make_tenant("Usage")
    claim = file_claim(tenant, payload_for(tenant, **{"model_calls.0.usage_status": "ESTIMATED"}))
    assert claim["status"] == "MANUAL_REVIEW"
    view = tenant.run(service.get_claim, "admin", claim["claim_id"])
    reviewer = next(n for n, a in tenant.actors.items() if a.user_id == view["assigned_reviewers"][0])
    with pytest.raises(PoolError) as exc:
        tenant.run(service.decide, reviewer, claim["claim_id"], outcome="APPROVE", rationale="looks fine",
                   evidence_refs=["AC-1"], expected_version=view["state_version"])
    assert _code(exc) == "HARD_GATE_FAILED"
    rejected = tenant.run(service.decide, reviewer, claim["claim_id"], outcome="REJECT", rationale="usage unverified",
                          evidence_refs=["call-1"], expected_version=view["state_version"])
    assert rejected["status"] == "REJECTED"


def test_unassigned_reviewer_stale_version_and_claimant_self_review_are_refused():
    tenant = make_tenant("Guards")
    claim = file_claim(tenant, payload_for(tenant, **{"failure.attribution_certainty": "PROBABLE"}))
    view = tenant.run(service.get_claim, "admin", claim["claim_id"])
    assigned = {view["assigned_reviewers"][0]}
    other = next(n for n in ("reviewer1", "reviewer2", "senior1", "senior2") if tenant.actor(n).user_id not in assigned)
    with pytest.raises(PoolError) as exc:
        tenant.run(service.decide, other, claim["claim_id"], outcome="REJECT", rationale="x", evidence_refs=["a"],
                   expected_version=view["state_version"])
    assert _code(exc) == "FORBIDDEN"
    reviewer = next(n for n, a in tenant.actors.items() if a.user_id in assigned)
    with pytest.raises(PoolError) as exc:
        tenant.run(service.decide, reviewer, claim["claim_id"], outcome="REJECT", rationale="x", evidence_refs=["a"],
                   expected_version=view["state_version"] - 1)
    assert _code(exc) == "STALE_STATE_VERSION"


def test_large_claims_go_to_manual_review_and_one_owner_decides():
    tenant = make_tenant("OneOwner", monthly_limit=Decimal("1.0"))  # 0.18 debit = 18% of limit
    claim = file_claim(tenant)
    assert claim["status"] == "MANUAL_REVIEW"
    view = tenant.run(service.get_claim, "admin", claim["claim_id"])
    names = {a.user_id: n for n, a in tenant.actors.items()}
    owner = names[view["assigned_reviewers"][0]]
    assert "PROVIDER_ORG_OWNER" in tenant.actor(owner).roles
    final = tenant.run(service.decide, owner, claim["claim_id"], outcome="APPROVE", rationale="ok",
                       evidence_refs=["AC-1"], expected_version=view["state_version"])
    assert final["quorum"] == "FINAL" and final["status"] == "SETTLEMENT_PENDING"
    with pytest.raises(PoolError):  # decided once; a second decision is refused
        tenant.run(service.decide, owner, claim["claim_id"], outcome="APPROVE", rationale="again",
                   evidence_refs=["AC-1"], expected_version=view["state_version"])


def test_insufficient_reserve_blocks_without_partial_settlement_then_recovers():
    tenant = make_tenant("Blocked", monthly_limit=Decimal(10), funding=Decimal("0.1"))
    claim = file_claim(tenant)
    assert claim["status"] == "MANUAL_REVIEW"  # reserve gate FAIL: never auto
    view = tenant.run(service.get_claim, "admin", claim["claim_id"])
    reviewer = {a.user_id: n for n, a in tenant.actors.items()}[view["assigned_reviewers"][0]]
    tenant.run(service.decide, reviewer, claim["claim_id"], outcome="APPROVE", rationale="approved",
               evidence_refs=["AC-1"], expected_version=view["state_version"])
    blocked = tenant.run(service.settle, "ledger", claim["claim_id"])
    assert blocked["status"] == "SETTLEMENT_BLOCKED"
    assert _ledger(tenant, claim["claim_id"]) == []  # nothing posted, no partial amount
    tenant.run(service.replenish_reserve, "ledger", tenant.reserve_id, Decimal(5), "top-up-1")
    assert tenant.run(service.settle, "ledger", claim["claim_id"])["status"] == "SETTLED"
    assert tenant.run(service.reconcile, "ledger")["balanced"]


def test_parallel_settlement_posts_exactly_one_ledger_pair():
    tenant = make_tenant("Race")
    claim = file_claim(tenant)
    errors = []

    def worker():
        try:
            tenant.run(service.settle, "ledger", claim["claim_id"])
        except Exception as exc:  # noqa: BLE001 - surfaced by the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(_ledger(tenant, claim["claim_id"])) == 2
    assert tenant.run(service.reconcile, "auditor")["balanced"]


# ------------------------------------------------------------------ appeals
def test_appeal_is_decided_by_one_owner_and_changed_outcome_compensates():
    tenant = make_tenant("Appeal")
    claim = file_claim(tenant, payload_for(tenant, **{"failure.attribution_certainty": "PROBABLE"}))
    view = tenant.run(service.get_claim, "admin", claim["claim_id"])
    names = {a.user_id: n for n, a in tenant.actors.items()}
    original = names[view["assigned_reviewers"][0]]
    tenant.run(service.decide, original, claim["claim_id"], outcome="REJECT", rationale="not convinced",
               evidence_refs=["AC-1"], expected_version=view["state_version"])
    appeal = tenant.run(service.submit_appeal, "claimant", claim["claim_id"], grounds="Failure was model-caused",
                        idempotency_key="appeal-1")
    with pytest.raises(PoolError):  # the claimant never decides their own appeal
        tenant.run(service.vote_appeal, "claimant", appeal["appeal_id"], outcome="CHANGED", rationale="mine",
                   expected_version=appeal["state_version"])
    decider = names[appeal["assigned_reviewers"][0]]
    final = tenant.run(service.vote_appeal, decider, appeal["appeal_id"], outcome="CHANGED",
                       rationale="evidence supports", expected_version=appeal["state_version"])
    assert final["status"] == "CHANGED"
    after = tenant.run(service.get_claim, "admin", claim["claim_id"])
    assert after["status"] == "APPEAL_CHANGED" and after["credit_quantity"] == 48_000
    entries = _ledger(tenant, claim["claim_id"])
    assert sorted(e.entry_type for e in entries) == ["ADJUSTMENT_CREDIT", "ADJUSTMENT_DEBIT"]
    assert tenant.run(service.reconcile, "auditor")["balanced"]


def test_appeal_window_is_72_hours_inclusive():
    tenant = make_tenant("AppealWindow")
    claim = file_claim(tenant, payload_for(tenant, **{"failure.category": "BUDGET_EXCEEDED"}))
    detail = tenant.run(service.get_claim, "admin", claim["claim_id"])
    from datetime import datetime
    notified = datetime.fromisoformat(detail["decision_notified_at"])
    with pytest.raises(PoolError) as exc:
        tenant.run(service.submit_appeal, "claimant", claim["claim_id"], grounds="late",
                   idempotency_key="late-appeal", now=notified + timedelta(hours=72, microseconds=1))
    assert _code(exc) == "APPEAL_WINDOW_CLOSED"
    ok = tenant.run(service.submit_appeal, "claimant", claim["claim_id"], grounds="on time",
                    idempotency_key="edge-appeal", now=notified + timedelta(hours=72))
    assert ok["status"] == "APPEAL_REVIEW"


# ------------------------------------------------------------------ policy separation of duties
def test_owner_writes_approves_and_activates_policies_in_order():
    tenant = make_tenant("Policy", with_policy=False)
    from src.st_app.pool.fixtures import SYNTHETIC_RATE_CARD
    from src.st_app.pool.rules import default_policy_config
    draft = tenant.run(service.create_policy_draft, "author", "P", default_policy_config(SYNTHETIC_RATE_CARD))
    with pytest.raises(PoolError) as exc:  # a draft cannot go live before it is submitted and approved
        tenant.run(service.activate_policy, "admin", draft["policy_version_id"], draft["state_version"])
    assert _code(exc) == "INVALID_STATE"
    submitted = tenant.run(service.submit_policy, "author", draft["policy_version_id"], draft["state_version"])
    approved = tenant.run(service.approve_policy, "author", draft["policy_version_id"], submitted["state_version"])
    assert approved["state"] == "APPROVED"  # the owner approves their own draft (two roles only)
    with pytest.raises(PoolError) as exc:  # claimants never write policies
        tenant.run(service.create_policy_draft, "claimant", "X", default_policy_config(SYNTHETIC_RATE_CARD))
    assert _code(exc) == "FORBIDDEN"
    bad = default_policy_config(SYNTHETIC_RATE_CARD) | {"score_threshold": "0.700"}
    with pytest.raises(PoolError) as exc:
        tenant.run(service.create_policy_draft, "author", "Loose", bad)
    assert _code(exc) == "INVALID_INPUT"
    activate_policy(tenant, SYNTHETIC_RATE_CARD)
    assert sum(1 for p in tenant.run(service.list_policies, "auditor") if p["state"] == "ACTIVE") == 1


# ------------------------------------------------------------------ mandatory list: remaining items
def test_claimant_sees_dashboard_and_own_ledger_but_runs_nothing():
    tenant = make_tenant("Claimant")
    claim = file_claim(tenant)
    other = file_claim(tenant, payload_for(tenant), claimant="claimant2")
    tenant.run(service.settle, "ledger", claim["claim_id"])
    assert tenant.run(service.list_reserves, "claimant")  # the pool dashboard
    rows = tenant.run(service.list_ledger, "claimant")
    assert rows and {r["claim_id"] for r in rows} == {claim["claim_id"]}
    assert other["claim_id"] not in {r["claim_id"] for r in rows}
    view = tenant.run(service.get_claim, "claimant", claim["claim_id"])
    attempts = [
        lambda: tenant.run(service.assign_reviewer, "claimant", claim["claim_id"], tenant.actor("reviewer1").user_id),
        lambda: tenant.run(service.settle, "claimant", claim["claim_id"]),
        lambda: tenant.run(service.replenish_reserve, "claimant", tenant.reserve_id, Decimal(1), "a"),
        lambda: tenant.run(service.create_policy_draft, "claimant", "x", {}),
        lambda: tenant.run(service.list_users, "claimant"),
        lambda: tenant.run(service.list_audit, "claimant"),
    ]
    for attempt in attempts:
        with pytest.raises(PoolError) as exc:
            attempt()
        assert _code(exc) == "FORBIDDEN"
    assert view["claim_id"] == claim["claim_id"]


def test_claimants_cannot_be_made_reviewers_or_decide_claims():
    tenant = make_tenant("SelfReview")
    from src.st_app.pool.auth import grant_role
    for retired in ("CLAIM_REVIEWER", "POOL_ADMIN", "POOL_AUDITOR", "POLICY_AUTHOR"):
        with tenant_scope(tenant.org_id) as db, pytest.raises(PoolError) as exc:
            grant_role(db, tenant.actor("owner"), tenant.actor("claimant").user_id, retired)
        assert _code(exc) == "INVALID_INPUT"
    claim = file_claim(tenant, payload_for(tenant, **{"failure.attribution_certainty": "PROBABLE"}))
    view = tenant.run(service.get_claim, "admin", claim["claim_id"])
    assert tenant.actor("claimant").user_id not in view["assigned_reviewers"]
    with pytest.raises(PoolError) as exc:
        tenant.run(service.assign_reviewer, "admin", claim["claim_id"], tenant.actor("claimant").user_id)
    assert _code(exc) == "SELF_REVIEW_FORBIDDEN"
    with pytest.raises(PoolError):
        tenant.run(service.decide, "claimant", claim["claim_id"], outcome="APPROVE", rationale="mine",
                   evidence_refs=["AC-1"], expected_version=view["state_version"])


def test_reconciliation_detects_ledger_drift_and_negative_reserve_is_impossible():
    tenant = make_tenant("Drift")
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError
    with tenant_scope(tenant.org_id) as db:
        db.execute(text("UPDATE pool_reserve SET balance = balance + 1 WHERE reserve_id = :r"), {"r": tenant.reserve_id})
        db.commit()
    report = tenant.run(service.reconcile, "auditor")
    assert not report["balanced"] and report["drift"][0]["reserve_id"] == tenant.reserve_id
    with tenant_scope(tenant.org_id) as db, pytest.raises(IntegrityError, match="ck_pool_reserve_non_negative"):
        db.execute(text("UPDATE pool_reserve SET balance = -0.000001 WHERE reserve_id = :r"),
                   {"r": tenant.reserve_id})


