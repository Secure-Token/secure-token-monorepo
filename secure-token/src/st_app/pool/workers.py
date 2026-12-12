"""Separate Pool worker processes (child 16 §E): callback outbox, retention, settlement sweep.

Run: ``python -m src.st_app.pool.workers outbox|retention|settle [--loop SECONDS]``.
No HTTP call ever happens while a database transaction is open: events are leased and signed
in one short transaction, sent with no transaction, and the outcome recorded in another.
"""
from __future__ import annotations

import argparse
import logging
import random
import time
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import select

from ..crypto_primitives import canonical_json, sign_detached, utcnow
from . import rules, service
from .auth import PoolError, ProviderActor, audit
from .db import system_scope, tenant_scope
from .models import (
    CallbackDelivery,
    PoolClaim,
    PoolClaimEvidence,
    ProviderIntegration,
    ProviderOrganization,
    ProviderOutboxEvent,
    ProviderRoleGrant,
    ProviderSigningKey,
)

log = logging.getLogger("st.pool.workers")
LEASE = timedelta(seconds=60)
Sender = Callable[[str, dict], tuple[int | None, float | None]]
ACTIVE_APPEAL_CLAIM_STATES = ("APPEAL_OPEN", "APPEAL_REVIEW")
PURGE_MAX_ATTEMPTS = 5


def tenants() -> list[str]:
    with system_scope() as db:
        return list(db.scalars(select(ProviderOrganization.provider_org_id).where(
            ProviderOrganization.status == "ACTIVE")).all())


def http_sender(url: str, body: dict) -> tuple[int | None, float | None]:
    import httpx
    try:
        response = httpx.post(url, json=body, timeout=10.0)
    except httpx.HTTPError:
        return None, None
    retry_after = response.headers.get("retry-after")
    try:
        retry_seconds = float(retry_after) if retry_after is not None else None
    except ValueError:
        retry_seconds = None
    return response.status_code, retry_seconds


# ------------------------------------------------------------------ callback outbox
def _callback_body(db, event: ProviderOutboxEvent) -> tuple[str | None, dict | None]:
    integration = db.get(ProviderIntegration, event.integration_id)
    claim = db.get(PoolClaim, event.claim_id)
    key = db.scalar(select(ProviderSigningKey).where(
        ProviderSigningKey.integration_id == event.integration_id, ProviderSigningKey.purpose == "CALLBACK",
        ProviderSigningKey.status == "ACTIVE"))
    if integration is None or not integration.callback_url or key is None or claim is None:
        return None, None
    # Status and amounts only: never evidence, scores, reviewer identity or ledger detail.
    from .models import PoolClaimCalculation
    from .service import _paid_totals

    calculation = db.get(PoolClaimCalculation, claim.current_calculation_id) if claim.current_calculation_id else None
    _debit, settled = _paid_totals(db, claim.claim_id)
    from .models import PoolReserve

    reserve = db.scalar(select(PoolReserve).where(PoolReserve.client_ref == integration.client_ref)
                        .order_by(PoolReserve.cycle_start.desc()).limit(1))
    payload = {
               # the client's own pool balance for the current cycle (an aggregate; never other clients' data)
               "reserve_balance": str(reserve.balance) if reserve is not None else None,
               "reserve_currency": reserve.currency if reserve is not None else None,"event_id": event.event_id, "provider_org_id": event.provider_org_id,
               "credit_quantity": str(calculation.credit_quantity) if calculation else None,
               "settled_credits": str(settled), "currency": calculation.currency if calculation else None,
               "reason_code": claim.reason_code,
               "integration_id": event.integration_id, "claim_id": event.claim_id, "export_id": claim.export_id,
               "state_version": event.state_version, "status": event.status, "decision_id": event.decision_id,
               "policy_version_id": event.policy_version_id, "occurred_at": event.occurred_at.isoformat(),
               "simulated": True}
    signature = sign_detached(key.key_id, canonical_json(payload))
    return integration.callback_url, {"payload": payload, "key_id": key.key_id, "alg": "Ed25519",
                                      "signature": signature}


def deliver_outbox(send: Sender = http_sender, *, now: datetime | None = None,
                   jitter: Callable[[], float] = random.random, batch: int = 50,
                   org_ids: list[str] | None = None) -> dict:
    """Deliver due outbox events; ``org_ids`` optionally restricts the run to some tenants (sharding)."""
    stats = {"delivered": 0, "retry": 0, "failed": 0}
    for org_id in (org_ids if org_ids is not None else tenants()):
        current = now or utcnow()
        with tenant_scope(org_id) as db:
            events = db.scalars(select(ProviderOutboxEvent).where(
                ProviderOutboxEvent.delivery_status == "PENDING", ProviderOutboxEvent.next_attempt_at <= current)
                .order_by(ProviderOutboxEvent.claim_id, ProviderOutboxEvent.state_version)
                .limit(batch).with_for_update(skip_locked=True)).all()
            leased = []
            for event in events:
                event.next_attempt_at = current + LEASE  # lease: concurrent workers skip it
                url, body = _callback_body(db, event)
                leased.append((event.event_id, url, body))
            db.commit()
        for event_id, url, body in leased:
            status, retry_after = (None, None) if url is None or body is None else send(url, body)
            outcome = _record_attempt(org_id, event_id, status, retry_after, url is None, current, jitter)
            stats[outcome] += 1
    return stats


def _record_attempt(org_id: str, event_id: str, status: int | None, retry_after: float | None,
                    misconfigured: bool, now: datetime, jitter: Callable[[], float]) -> str:
    with tenant_scope(org_id) as db:
        event = db.execute(select(ProviderOutboxEvent).where(ProviderOutboxEvent.event_id == event_id)
                           .with_for_update()).scalar_one()
        event.attempts += 1
        delivered = status is not None and 200 <= status < 300
        if delivered:
            event.delivery_status, event.delivered_at, outcome = "DELIVERED", now, "delivered"
        elif misconfigured or not rules.is_retryable_status(status) or event.attempts >= rules.RETRY_MAX_ATTEMPTS:
            event.delivery_status, outcome = "DELIVERY_FAILED", "failed"
            event.last_error_code = "CALLBACK_NOT_CONFIGURED" if misconfigured else f"HTTP_{status}"
        else:
            delay = rules.retry_delay_seconds(event.attempts, jitter(), retry_after)
            event.next_attempt_at, outcome = now + timedelta(seconds=delay), "retry"
            event.last_error_code = "NETWORK_ERROR" if status is None else f"HTTP_{status}"
        db.add(CallbackDelivery(provider_org_id=org_id, event_id=event_id, attempt_no=event.attempts,
                                http_status=status, outcome=outcome.upper(),
                                retry_after_seconds=int(retry_after) if retry_after is not None else None))
        db.commit()
        return outcome


def replay_event(db, actor: ProviderActor, event_id: str) -> dict:
    """Re-queue a failed delivery. Re-sends the same event; never creates a new decision."""
    actor.require("POOL_ADMIN", "PROVIDER_ORG_OWNER")
    event = db.scalar(select(ProviderOutboxEvent).where(ProviderOutboxEvent.event_id == event_id).with_for_update())
    if event is None:
        raise PoolError(404, "NOT_FOUND")
    if event.delivery_status != "DELIVERY_FAILED":
        raise PoolError(409, "INVALID_STATE", "Only failed deliveries can be replayed")
    event.delivery_status, event.attempts, event.next_attempt_at = "PENDING", 0, utcnow()
    audit(db, actor, "callback.replay", "provider_outbox_event", event_id, "REQUEUED")
    db.commit()
    return {"event_id": event_id, "delivery_status": "PENDING"}


# ------------------------------------------------------------------ retention (90-day evidence payload)
def _due(db, evidence: PoolClaimEvidence, now: datetime, days: int) -> bool:
    if evidence.claim_id or evidence.evidence_kind == "EXPORT_PAYLOAD":
        claim = db.get(PoolClaim, evidence.claim_id) if evidence.claim_id else db.scalar(
            select(PoolClaim).where(PoolClaim.export_id == evidence.export_id))
        if claim is not None:
            if claim.status in ACTIVE_APPEAL_CLAIM_STATES:
                return False  # an active appeal pauses the purge
            if claim.closed_at is None:
                return False
            return claim.closed_at + timedelta(days=days) <= now
    return evidence.created_at + timedelta(days=days) <= now  # export never claimed


def run_retention(*, now: datetime | None = None, days: int = 90,
                  purge_hook: Callable[[PoolClaimEvidence], None] | None = None) -> dict:
    stats = {"purged": 0, "blocked": 0, "failed": 0}
    for org_id in tenants():
        current = now or utcnow()
        with tenant_scope(org_id) as db:
            rows = db.scalars(select(PoolClaimEvidence).where(PoolClaimEvidence.retention_state == "RETAINED")
                              .with_for_update(skip_locked=True)).all()
            for evidence in rows:
                if not _due(db, evidence, current, days):
                    continue
                try:
                    if purge_hook:
                        purge_hook(evidence)
                    evidence.content_json = None          # tombstone keeps content_hash for audit
                    evidence.retention_state, evidence.purged_at = "PURGED", current
                    stats["purged"] += 1
                    result = "PURGED"
                except Exception:  # noqa: BLE001 - count and surface; never lose the row
                    evidence.purge_attempts += 1
                    result = "PURGE_FAILED"
                    stats["failed"] += 1
                    if evidence.purge_attempts >= PURGE_MAX_ATTEMPTS:
                        evidence.retention_state = "DELETE_BLOCKED"
                        result = "DELETE_BLOCKED"
                        stats["blocked"] += 1
                audit(db, None, "retention.purge", "pool_claim_evidence", evidence.evidence_id, result,
                      org_id=org_id, evidence_hash=evidence.content_hash)
            db.commit()
    return stats


def purge_evidence(db, actor: ProviderActor, evidence_id: str, *, now: datetime | None = None,
                   days: int = 90) -> dict:
    actor.require("POOL_ADMIN", "PROVIDER_ORG_OWNER")
    evidence = db.scalar(select(PoolClaimEvidence).where(PoolClaimEvidence.evidence_id == evidence_id)
                         .with_for_update())
    if evidence is None:
        raise PoolError(404, "NOT_FOUND")
    if evidence.retention_state != "RETAINED" or not _due(db, evidence, now or utcnow(), days):
        raise PoolError(409, "RETENTION_NOT_DUE")
    evidence.content_json, evidence.retention_state, evidence.purged_at = None, "PURGED", now or utcnow()
    audit(db, actor, "retention.purge", "pool_claim_evidence", evidence_id, "PURGED",
          evidence_hash=evidence.content_hash)
    db.commit()
    return {"evidence_id": evidence_id, "retention_state": "PURGED"}


# ------------------------------------------------------------------ settlement sweep
def _ledger_actor(db, org_id: str) -> ProviderActor | None:
    now = utcnow()
    grant = db.scalar(select(ProviderRoleGrant).where(
        ProviderRoleGrant.role == "SYSTEM_LEDGER", ProviderRoleGrant.revoked_at.is_(None))
        .order_by(ProviderRoleGrant.valid_from))
    if grant is None or (grant.expires_at and grant.expires_at <= now):
        return None
    return ProviderActor(org_id, grant.provider_user_id, "SERVICE", {"SYSTEM_LEDGER"})


def run_settlement() -> dict:
    stats = {"settled": 0, "blocked": 0, "skipped_tenants": 0}
    for org_id in tenants():
        with tenant_scope(org_id) as db:
            actor = _ledger_actor(db, org_id)
            if actor is None:
                stats["skipped_tenants"] += 1  # tenant has no SYSTEM_LEDGER identity: nothing may post
                continue
            for result in service.settle_pending(db, actor):
                stats["settled" if result["status"] == "SETTLED" else "blocked"] += 1
    return stats


JOBS: dict[str, Callable[[], object]] = {"outbox": deliver_outbox, "retention": run_retention, "settle": run_settlement}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Simulated Pool workers (no real money)")
    parser.add_argument("job", choices=sorted(JOBS))
    parser.add_argument("--loop", type=float, default=0.0, help="repeat every N seconds")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    while True:
        log.info("job=%s result=%s", args.job, JOBS[args.job]())
        if args.loop <= 0:
            return
        time.sleep(args.loop)


if __name__ == "__main__":
    main()
