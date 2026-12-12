"""Child 16 retention: payload purged 90 days after closure, active appeal pauses, DELETE_BLOCKED after 5."""
from datetime import timedelta

import pytest
from sqlalchemy import select

from src.st_app.crypto_primitives import utcnow
from src.st_app.pool import service, workers
from src.st_app.pool.auth import PoolError
from src.st_app.pool.db import tenant_scope
from src.st_app.pool.models import PoolClaimEvidence
from tests.pool_support import file_claim, make_tenant, payload_for


def _evidence(tenant, export_id):
    with tenant_scope(tenant.org_id) as db:
        return db.scalar(select(PoolClaimEvidence).where(PoolClaimEvidence.export_id == export_id))


def test_purge_waits_for_90_days_after_closure_and_keeps_tombstone():
    tenant = make_tenant("Retention")
    claim = file_claim(tenant, payload_for(tenant, **{"failure.category": "USER_CANCELLED"}))  # closed at once
    evidence = _evidence(tenant, claim["export_id"])
    with tenant_scope(tenant.org_id) as db, pytest.raises(PoolError) as exc:
        workers.purge_evidence(db, tenant.actor("admin"), evidence.evidence_id)
    assert exc.value.code == "RETENTION_NOT_DUE"
    workers.run_retention(now=utcnow() + timedelta(days=89))
    assert _evidence(tenant, claim["export_id"]).retention_state == "RETAINED"
    workers.run_retention(now=utcnow() + timedelta(days=91))
    purged = _evidence(tenant, claim["export_id"])
    assert purged.retention_state == "PURGED" and purged.content_json is None
    assert purged.content_hash == evidence.content_hash  # metadata/hash retained for audit
    again = workers.run_retention(now=utcnow() + timedelta(days=92))
    assert _evidence(tenant, claim["export_id"]).retention_state == "PURGED"  # idempotent re-run
    assert again["failed"] == 0
    with pytest.raises(PoolError) as exc:  # decisions needing the payload now fail closed
        tenant.run(service.submit_appeal, "claimant", claim["claim_id"], grounds="late", idempotency_key="r1",
                   now=utcnow() + timedelta(days=91))
    assert exc.value.code == "APPEAL_WINDOW_CLOSED"  # 90-day purge always follows the 72h appeal window


def test_active_appeal_pauses_purge():
    tenant = make_tenant("RetentionAppeal")
    claim = file_claim(tenant, payload_for(tenant, **{"failure.category": "BUDGET_EXCEEDED"}))
    tenant.run(service.submit_appeal, "claimant", claim["claim_id"], grounds="please review", idempotency_key="a1")
    workers.run_retention(now=utcnow() + timedelta(days=400))
    assert _evidence(tenant, claim["export_id"]).retention_state == "RETAINED"


def test_repeated_purge_failure_becomes_delete_blocked():
    tenant = make_tenant("RetentionFail")
    claim = file_claim(tenant, payload_for(tenant, **{"failure.category": "USER_CANCELLED"}))

    def failing(_evidence):
        raise OSError("object store unavailable")

    later = utcnow() + timedelta(days=91)
    for _ in range(4):
        workers.run_retention(now=later, purge_hook=failing)
    assert _evidence(tenant, claim["export_id"]).retention_state == "RETAINED"
    stats = workers.run_retention(now=later, purge_hook=failing)
    assert stats["blocked"] >= 1
    blocked = _evidence(tenant, claim["export_id"])
    assert blocked.retention_state == "DELETE_BLOCKED" and blocked.content_json is not None
