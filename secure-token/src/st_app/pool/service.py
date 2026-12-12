"""Simulated Pool provider services (child 16 §16.6–§16.12, §B–§E).

Every function takes a tenant-scoped Session (see db.tenant_scope) and a ProviderActor resolved
from that same tenant. Authorization happens here, server side, before any object detail is
revealed; cross-tenant IDs are invisible through RLS and surface as 404 NOT_FOUND.

Lock order on every path that touches money: claim -> reserve -> ledger (child 16 §E).
No external call happens inside a database transaction; callbacks go through the outbox.
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta
from decimal import Decimal
from typing import NoReturn

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..crypto_primitives import (
    canonical_hash,
    canonical_json,
    generate_ed25519,
    new_token,
    sha256_hex,
    store_private_key,
    utcnow,
    verify_detached,
)
from . import rules
from .auth import PoolError, ProviderActor, audit
from .models import (
    OWNER_DUTIES,
    TERMINAL_CLAIM_STATES,
    AppealDecision,
    ClaimantCreditAccount,
    EvidenceExport,
    PolicyRule,
    PoolClaim,
    PoolClaimAppeal,
    PoolClaimAssignment,
    PoolClaimCalculation,
    PoolClaimCalculationLine,
    PoolClaimDecision,
    PoolClaimEvidence,
    PoolClaimTransition,
    PoolReserve,
    ProviderAuditEvent,
    ProviderIdempotencyRecord,
    ProviderIntegration,
    ProviderOutboxEvent,
    ProviderPolicy,
    ProviderPolicyVersion,
    ProviderRoleGrant,
    ProviderSigningKey,
    ProviderUser,
    SimulatedLedgerEntry,
)

MANIFEST_VERSION = "st-export-manifest/1"
REVIEWER_ROLES = ("CLAIM_REVIEWER", "SENIOR_REVIEWER")
OVERSIGHT_ROLES = ("PROVIDER_ORG_OWNER", "POOL_ADMIN", "POOL_AUDITOR", "SENIOR_REVIEWER")
APPEALABLE_STATES = ("SETTLED", "REJECTED", "WITHHELD")
WITHDRAWABLE_STATES = ("SUBMITTED", "EVIDENCE_VALIDATING", "MANUAL_REVIEW", "REVIEW_QUEUE_UNASSIGNED",
                       "MORE_INFO_REQUESTED")
ACTIVE_APPEAL_STATES = ("APPEAL_OPEN", "APPEAL_REVIEW")
SYSTEM_ACTOR_ID = "pool-policy-engine"


def _parse_time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise PoolError(422, "SCHEMA_INVALID", "Invalid timestamp") from exc
    if parsed.tzinfo is None:
        raise PoolError(422, "SCHEMA_INVALID", "Timestamps must carry a UTC offset")
    return parsed


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=utcnow().tzinfo)


# ======================================================================= idempotency
def idempotent(db: Session, actor: ProviderActor, key: str | None, operation: str, request: dict, run) -> dict:
    """Same key + same request -> original response; same key + different request -> 409."""
    if not key or len(key) > 128:
        raise PoolError(400, "IDEMPOTENCY_KEY_REQUIRED", "Idempotency-Key header is required (max 128 chars)")
    request_hash = canonical_hash({"operation": operation, "request": request})
    existing = db.get(ProviderIdempotencyRecord, (actor.provider_org_id, actor.user_id, key))
    if existing is not None:
        if existing.request_hash != request_hash or existing.operation != operation:
            raise PoolError(409, "IDEMPOTENCY_CONFLICT", "Idempotency key reused with a different request")
        return existing.response_json
    response = run()
    db.add(ProviderIdempotencyRecord(provider_org_id=actor.provider_org_id, actor_id=actor.user_id,
                                     idempotency_key=key, operation=operation, request_hash=request_hash,
                                     response_json=response, status_code=200))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()  # a concurrent identical request won the race: replay its response
        winner = db.get(ProviderIdempotencyRecord, (actor.provider_org_id, actor.user_id, key))
        if winner is None or winner.request_hash != request_hash:
            raise PoolError(409, "IDEMPOTENCY_CONFLICT")
        return winner.response_json
    return response


# ======================================================================= policies (§16.8)
REQUIRED_POLICY_KEYS = ("covered_categories", "excluded_categories", "auto_approval_categories",
                        "claim_window_hours", "appeal_window_hours", "score_threshold", "auto_reserve_ratio",
                        "credits_per_eligible_token", "rate_card")


def _validate_policy_config(config: dict) -> dict:
    missing = [key for key in REQUIRED_POLICY_KEYS if key not in config]
    if missing:
        raise PoolError(422, "INVALID_INPUT", "Policy is missing: " + ", ".join(missing))
    try:
        canonical_json(config)  # floats are rejected: decimals must be strings
        if Decimal(config["score_threshold"]) != Decimal("0.800") or int(config["claim_window_hours"]) != 24 \
                or int(config["appeal_window_hours"]) != 72 or Decimal(config["auto_reserve_ratio"]) != Decimal("0.10"):
            raise PoolError(422, "INVALID_INPUT", "Thresholds are fixed by provider policy v1.0")
        for rate in config["rate_card"].get("rates", []):
            Decimal(str(rate["rate_per_million"]))
            _parse_time(rate["effective_from"])
    except PoolError:
        raise
    except Exception as exc:
        raise PoolError(422, "INVALID_INPUT", "Policy configuration is not valid") from exc
    if config.get("partial_settlement"):
        raise PoolError(422, "INVALID_INPUT", "Partial settlement is not permitted")
    if set(config["covered_categories"]) & set(config["excluded_categories"]):
        raise PoolError(422, "INVALID_INPUT", "A category cannot be both covered and excluded")
    config = copy.deepcopy(config)
    config["simulation_only"] = True
    return config


def create_policy_draft(db: Session, actor: ProviderActor, name: str, config: dict) -> dict:
    actor.require("POLICY_AUTHOR")
    config = _validate_policy_config(config)
    policy = db.scalar(select(ProviderPolicy).where(ProviderPolicy.name == name).with_for_update())
    if policy is None:
        policy = ProviderPolicy(provider_org_id=actor.provider_org_id, name=name, created_by=actor.user_id)
        try:
            with db.begin_nested():
                db.add(policy)
                db.flush()
        except IntegrityError:  # another author created the same policy at the same moment: use theirs
            policy = db.scalars(select(ProviderPolicy).where(ProviderPolicy.name == name).with_for_update()).one()
    last = db.scalar(select(func.max(ProviderPolicyVersion.version_no)).where(
        ProviderPolicyVersion.policy_id == policy.policy_id)) or 0
    version = ProviderPolicyVersion(provider_org_id=actor.provider_org_id, policy_id=policy.policy_id,
                                    version_no=last + 1, config_json=config, author_id=actor.user_id)
    db.add(version)
    db.flush()
    audit(db, actor, "policy.draft", "provider_policy_version", version.policy_version_id, "OK")
    db.commit()
    return policy_view(version)


def _policy_version(db: Session, version_id: str, *, lock: bool = False) -> ProviderPolicyVersion:
    query = select(ProviderPolicyVersion).where(ProviderPolicyVersion.policy_version_id == version_id)
    version = db.scalar(query.with_for_update() if lock else query)
    if version is None:
        raise PoolError(404, "NOT_FOUND")
    return version


def _check_version(entity, expected: int | None) -> None:
    if expected is not None and int(expected) != entity.state_version:
        raise PoolError(409, "STALE_STATE_VERSION", f"Current state_version is {entity.state_version}")


def submit_policy(db: Session, actor: ProviderActor, version_id: str, expected_version: int | None) -> dict:
    actor.require("POLICY_AUTHOR")
    version = _policy_version(db, version_id, lock=True)
    _check_version(version, expected_version)
    if version.author_id != actor.user_id:
        raise PoolError(403, "FORBIDDEN", "Only the author submits a draft")
    if version.state != "DRAFT":
        raise PoolError(409, "INVALID_STATE", "Only drafts can be submitted")
    version.policy_hash = canonical_hash(version.config_json)
    for key, value in sorted(version.config_json.items()):
        db.add(PolicyRule(provider_org_id=version.provider_org_id, policy_version_id=version.policy_version_id,
                          rule_key=key, rule_json={"value": value}, rule_hash=canonical_hash({"value": value})))
    version.state, version.submitted_at = "SUBMITTED", utcnow()
    version.state_version += 1
    audit(db, actor, "policy.submit", "provider_policy_version", version_id, "OK", policy_hash=version.policy_hash)
    db.commit()
    return policy_view(version)


def approve_policy(db: Session, actor: ProviderActor, version_id: str, expected_version: int | None) -> dict:
    actor.require("POLICY_APPROVER")
    version = _policy_version(db, version_id, lock=True)
    _check_version(version, expected_version)
    # The owner writes and approves policies (two roles only); both steps stay recorded in the audit trail.
    if version.state != "SUBMITTED":
        raise PoolError(409, "INVALID_STATE", "Only submitted policies can be approved")
    if canonical_hash(version.config_json) != version.policy_hash:
        raise PoolError(409, "HARD_GATE_FAILED", "Policy content changed after submission")
    version.state, version.approver_id, version.approved_at = "APPROVED", actor.user_id, utcnow()
    version.state_version += 1
    audit(db, actor, "policy.approve", "provider_policy_version", version_id, "OK", policy_hash=version.policy_hash)
    db.commit()
    return policy_view(version)


def return_policy(db: Session, actor: ProviderActor, version_id: str, expected_version: int | None) -> dict:
    """The approver sends a submitted version back: it is closed (history is append-only) and its author gets a new
    draft with the same content to fix and resubmit. Returns the new draft."""
    actor.require("POLICY_APPROVER")
    version = _policy_version(db, version_id, lock=True)
    _check_version(version, expected_version)
    # The owner may return their own draft for rework.
    if version.state != "SUBMITTED":
        raise PoolError(409, "INVALID_STATE", "Only submitted policies can be returned")
    version.state, version.disabled_at = "DISABLED", utcnow()
    version.state_version += 1
    last = db.scalar(select(func.max(ProviderPolicyVersion.version_no)).where(
        ProviderPolicyVersion.policy_id == version.policy_id)) or 0
    draft = ProviderPolicyVersion(provider_org_id=version.provider_org_id, policy_id=version.policy_id,
                                  version_no=last + 1, config_json=dict(version.config_json),
                                  author_id=version.author_id)
    db.add(draft)
    db.flush()
    audit(db, actor, "policy.return", "provider_policy_version", version_id, "OK",
          metadata={"new_draft": draft.policy_version_id})
    db.commit()
    return policy_view(draft)


def activate_policy(db: Session, actor: ProviderActor, version_id: str, expected_version: int | None) -> dict:
    actor.require("POOL_ADMIN", "PROVIDER_ORG_OWNER")
    version = _policy_version(db, version_id, lock=True)
    _check_version(version, expected_version)
    if version.state != "APPROVED":
        raise PoolError(409, "INVALID_STATE", "Only approved policies can be activated")
    if canonical_hash(version.config_json) != version.policy_hash:
        raise PoolError(409, "HARD_GATE_FAILED", "Policy content changed after approval")
    now = utcnow()
    for current in db.scalars(select(ProviderPolicyVersion).where(
            ProviderPolicyVersion.state == "ACTIVE").with_for_update()).all():
        current.state, current.disabled_at = "SUPERSEDED", now
        current.state_version += 1
    db.flush()
    version.state, version.activated_by, version.activated_at, version.effective_from = "ACTIVE", actor.user_id, now, now
    version.state_version += 1
    audit(db, actor, "policy.activate", "provider_policy_version", version_id, "OK", policy_hash=version.policy_hash)
    db.commit()
    return policy_view(version)


def disable_policy(db: Session, actor: ProviderActor, version_id: str, expected_version: int | None) -> dict:
    actor.require("POOL_ADMIN", "PROVIDER_ORG_OWNER")
    version = _policy_version(db, version_id, lock=True)
    _check_version(version, expected_version)
    if version.state != "ACTIVE":
        raise PoolError(409, "INVALID_STATE", "Only the active policy can be disabled")
    version.state, version.disabled_at = "DISABLED", utcnow()
    version.state_version += 1
    audit(db, actor, "policy.disable", "provider_policy_version", version_id, "OK", policy_hash=version.policy_hash)
    db.commit()
    return policy_view(version)


def active_policy(db: Session) -> ProviderPolicyVersion | None:
    return db.scalar(select(ProviderPolicyVersion).where(ProviderPolicyVersion.state == "ACTIVE"))


def policy_view(version: ProviderPolicyVersion) -> dict:
    return {"policy_version_id": version.policy_version_id, "policy_id": version.policy_id,
            "version_no": version.version_no, "state": version.state, "state_version": version.state_version,
            "policy_hash": version.policy_hash, "author_id": version.author_id, "approver_id": version.approver_id,
            "activated_at": version.activated_at.isoformat() if version.activated_at else None,
            "config": version.config_json}


def list_policies(db: Session, actor: ProviderActor) -> list[dict]:
    actor.require("POLICY_AUTHOR", "POLICY_APPROVER", "POOL_ADMIN", "PROVIDER_ORG_OWNER", "POOL_AUDITOR")
    versions = db.scalars(select(ProviderPolicyVersion).order_by(ProviderPolicyVersion.created_at)).all()
    return [policy_view(v) for v in versions]


# ======================================================================= integration + keys (§16.6)
def register_integration(db: Session, actor: ProviderActor, *, core_issuer: str, client_ref: str,
                         allowed_project_refs: list[str], callback_url: str | None, core_key_id: str,
                         core_public_key: str, processing_region: str = "sim-1") -> dict:
    actor.require("POOL_ADMIN", "PROVIDER_ORG_OWNER")
    if not core_issuer or not client_ref or not allowed_project_refs:
        raise PoolError(422, "INVALID_INPUT", "Issuer, client_ref and allowed projects are required")
    integration = ProviderIntegration(
        provider_org_id=actor.provider_org_id, core_issuer=core_issuer, client_ref=client_ref,
        allowed_project_refs=sorted(set(allowed_project_refs)), schema_versions=[rules.SCHEMA_VERSION],
        scopes=["exports:verify", "claims:status"], callback_url=callback_url, processing_region=processing_region,
        provider_owner_confirmed_at=utcnow())
    db.add(integration)
    db.flush()
    db.add(ProviderSigningKey(key_id=core_key_id, provider_org_id=actor.provider_org_id,
                              integration_id=integration.integration_id, purpose="CORE_EXPORT",
                              public_key=core_public_key))
    callback_key_id = f"pcb-{new_token(9).replace('-', '').replace('_', '')[:12]}"
    pem, public = generate_ed25519()
    store_private_key(callback_key_id, pem)
    db.add(ProviderSigningKey(key_id=callback_key_id, provider_org_id=actor.provider_org_id,
                              integration_id=integration.integration_id, purpose="CALLBACK", public_key=public))
    audit(db, actor, "integration.register", "provider_integration", integration.integration_id, "PENDING")
    db.commit()
    return {**integration_view(integration), "callback_key_id": callback_key_id, "callback_public_key": public}


def confirm_integration(db: Session, actor: ProviderActor, integration_id: str) -> dict:
    """Second half of the two-sided confirmation: the Core integration service confirms."""
    actor.require("INTEGRATION_SERVICE")
    integration = db.get(ProviderIntegration, integration_id)
    if integration is None or integration.revoked_at:
        raise PoolError(404, "NOT_FOUND")
    integration.core_owner_confirmed_at = utcnow()
    integration.status = "ACTIVE"
    audit(db, actor, "integration.confirm", "provider_integration", integration_id, "ACTIVE")
    db.commit()
    return integration_view(integration)


def revoke_integration(db: Session, actor: ProviderActor, integration_id: str) -> dict:
    actor.require("POOL_ADMIN", "PROVIDER_ORG_OWNER")
    integration = db.get(ProviderIntegration, integration_id)
    if integration is None:
        raise PoolError(404, "NOT_FOUND")
    integration.status, integration.revoked_at = "REVOKED", utcnow()
    audit(db, actor, "integration.revoke", "provider_integration", integration_id, "REVOKED")
    db.commit()
    return integration_view(integration)


def integration_view(integration: ProviderIntegration) -> dict:
    return {"integration_id": integration.integration_id, "provider_org_id": integration.provider_org_id,
            "core_issuer": integration.core_issuer, "client_ref": integration.client_ref,
            "allowed_project_refs": integration.allowed_project_refs, "status": integration.status,
            "callback_url": integration.callback_url, "simulated": True}


# ======================================================================= reserve (simulated)
def _post(db: Session, actor_id: str, reserve: PoolReserve, **fields) -> SimulatedLedgerEntry:
    entry = SimulatedLedgerEntry(provider_org_id=reserve.provider_org_id, reserve_id=reserve.reserve_id,
                                 currency=reserve.currency, posted_by=actor_id, **fields)
    db.add(entry)
    return entry


def open_reserve_cycle(db: Session, actor: ProviderActor, *, client_ref: str, currency: str,
                       monthly_limit: Decimal, funding: Decimal, cycle_start: datetime, cycle_end: datetime) -> dict:
    actor.require("SYSTEM_LEDGER")
    monthly_limit, funding = Decimal(str(monthly_limit)), Decimal(str(funding))
    if monthly_limit < 0 or funding < 0 or cycle_end <= cycle_start:
        raise PoolError(422, "INVALID_INPUT")
    reserve = PoolReserve(provider_org_id=actor.provider_org_id, client_ref=client_ref, cycle_start=cycle_start,
                          cycle_end=cycle_end, currency=currency, monthly_limit=monthly_limit, balance=funding)
    db.add(reserve)
    db.flush()
    _post(db, actor.user_id, reserve, account="RESERVE", entry_type="FUNDING", reserve_delta=funding,
          idempotency_key=f"pool:fund:{reserve.reserve_id}:open", correlation_key=f"reserve:{reserve.reserve_id}")
    audit(db, actor, "reserve.open", "pool_reserve", reserve.reserve_id, "OK")
    db.commit()
    return reserve_view(reserve)


def replenish_reserve(db: Session, actor: ProviderActor, reserve_id: str, amount: Decimal, request_key: str) -> dict:
    actor.require("SYSTEM_LEDGER")
    return _fund(db, actor, reserve_id, amount, request_key, "reserve.replenish")


def fund_reserve(db: Session, actor: ProviderActor, reserve_id: str, amount: Decimal, request_key: str) -> dict:
    """A pool admin (or the org owner) adds funds from the portal. The ledger posting is the same append-only
    FUNDING entry the ledger service writes; the audit trail names the person who asked for it."""
    actor.require("POOL_ADMIN", "PROVIDER_ORG_OWNER")
    return _fund(db, actor, reserve_id, amount, request_key, "reserve.fund")


def _fund(db: Session, actor: ProviderActor, reserve_id: str, amount: Decimal, request_key: str, action: str) -> dict:
    amount = Decimal(str(amount))
    if amount <= 0:
        raise PoolError(422, "INVALID_INPUT")
    reserve = db.scalar(select(PoolReserve).where(PoolReserve.reserve_id == reserve_id).with_for_update())
    if reserve is None:
        raise PoolError(404, "NOT_FOUND")
    key = f"pool:fund:{reserve_id}:{request_key}"
    if db.scalar(select(SimulatedLedgerEntry.entry_id).where(SimulatedLedgerEntry.idempotency_key == key)):
        return reserve_view(reserve)
    _post(db, actor.user_id, reserve, account="RESERVE", entry_type="FUNDING", reserve_delta=amount,
          idempotency_key=key, correlation_key=f"reserve:{reserve_id}")
    reserve.balance += amount
    reserve.state_version += 1
    audit(db, actor, action, "pool_reserve", reserve_id, "OK")
    db.commit()
    return reserve_view(reserve)


def current_reserve(db: Session, client_ref: str, at: datetime, *, lock: bool = False) -> PoolReserve | None:
    query = select(PoolReserve).where(PoolReserve.client_ref == client_ref, PoolReserve.cycle_start <= at,
                                      PoolReserve.cycle_end > at)
    return db.scalar(query.with_for_update() if lock else query)


def reserve_view(reserve: PoolReserve) -> dict:
    return {"reserve_id": reserve.reserve_id, "client_ref": reserve.client_ref, "currency": reserve.currency,
            "monthly_limit": str(reserve.monthly_limit), "balance": str(reserve.balance),
            "cycle_start": reserve.cycle_start.isoformat(), "cycle_end": reserve.cycle_end.isoformat(),
            "simulated": True}


def list_reserves(db: Session, actor: ProviderActor) -> list[dict]:
    """Every client's reserve cycles with claims paid out of them: the pool dashboard (owner and claimants)."""
    actor.require("POOL_ADMIN", "PROVIDER_ORG_OWNER", "POOL_AUDITOR", "SENIOR_REVIEWER", "SYSTEM_LEDGER", "CLAIMANT")
    out = []
    for reserve in db.scalars(select(PoolReserve).order_by(PoolReserve.client_ref, PoolReserve.cycle_start.desc())):
        paid = db.scalar(select(func.coalesce(func.sum(SimulatedLedgerEntry.reserve_delta), 0)).where(
            SimulatedLedgerEntry.reserve_id == reserve.reserve_id, SimulatedLedgerEntry.reserve_delta < 0))
        funded = db.scalar(select(func.coalesce(func.sum(SimulatedLedgerEntry.reserve_delta), 0)).where(
            SimulatedLedgerEntry.reserve_id == reserve.reserve_id, SimulatedLedgerEntry.reserve_delta > 0))
        out.append({**reserve_view(reserve), "funded": str(Decimal(funded or 0)), "paid_out": str(-Decimal(paid or 0))})
    return out


def list_users(db: Session, actor: ProviderActor) -> list[dict]:
    actor.require("POOL_ADMIN", "PROVIDER_ORG_OWNER", "POOL_AUDITOR")
    grants: dict[str, list[str]] = {}
    for grant in db.scalars(select(ProviderRoleGrant).where(ProviderRoleGrant.revoked_at.is_(None))):
        grants.setdefault(grant.provider_user_id, []).append(grant.role)
    return [{"provider_user_id": u.provider_user_id, "email": u.email, "display_name": u.display_name,
             "user_kind": u.user_kind, "status": u.status, "roles": sorted(grants.get(u.provider_user_id, []))}
            for u in db.scalars(select(ProviderUser).order_by(ProviderUser.display_name))]


def list_integrations(db: Session, actor: ProviderActor) -> list[dict]:
    actor.require("POOL_ADMIN", "PROVIDER_ORG_OWNER", "POOL_AUDITOR")
    return [integration_view(i) for i in db.scalars(select(ProviderIntegration)
                                                     .order_by(ProviderIntegration.created_at.desc()))]


def reserve_summary(db: Session, actor: ProviderActor, client_ref: str) -> dict:
    actor.require("POOL_ADMIN", "PROVIDER_ORG_OWNER", "POOL_AUDITOR", "SENIOR_REVIEWER", "SYSTEM_LEDGER")
    reserves = db.scalars(select(PoolReserve).where(PoolReserve.client_ref == client_ref)
                          .order_by(PoolReserve.cycle_start)).all()
    if not reserves:
        raise PoolError(404, "NOT_FOUND")
    out = []
    for reserve in reserves:
        derived = db.scalar(select(func.coalesce(func.sum(SimulatedLedgerEntry.reserve_delta), 0)).where(
            SimulatedLedgerEntry.reserve_id == reserve.reserve_id))
        derived_total = Decimal(derived if derived is not None else 0)
        out.append({**reserve_view(reserve), "derived_balance": str(derived_total),
                    "drift": str(derived_total - reserve.balance)})
    return {"client_ref": client_ref, "cycles": out, "simulated": True}


# ======================================================================= export verification (§16.7)
INTEGRITY_ORDER = ("signature_valid", "audience_valid", "export_not_expired", "nonce_unused",
                   "export_not_revoked", "consent_valid", "schema_valid")


def verify_export(db: Session, actor: ProviderActor, envelope: dict, *, now: datetime | None = None) -> dict:
    """Validate a Core-signed export. Deterministic failures are terminal and return a stable code."""
    actor.require("INTEGRATION_SERVICE")
    now = now or utcnow()
    manifest = envelope.get("manifest") or {}
    payload = envelope.get("payload")
    signature = envelope.get("signature") or ""

    def reject(code: str, status: int = 422) -> NoReturn:
        audit(db, actor, "export.verify", "evidence_export", str(manifest.get("export_id"))[:64], code)
        db.commit()
        raise PoolError(status, code)

    if manifest.get("version") != MANIFEST_VERSION or manifest.get("alg") != "Ed25519" or not isinstance(payload, dict):
        reject("SCHEMA_INVALID")
    # The key must belong to an ACTIVE integration of this tenant for this issuer and project.
    key = integration = None
    for candidate in db.scalars(select(ProviderSigningKey).where(
            ProviderSigningKey.key_id == str(manifest.get("key_id")), ProviderSigningKey.purpose == "CORE_EXPORT",
            ProviderSigningKey.status.in_(("ACTIVE", "RETIRING")))).all():
        owner = db.get(ProviderIntegration, candidate.integration_id)
        if owner is not None and owner.status == "ACTIVE" and owner.core_issuer == manifest.get("issuer")                 and payload.get("project_ref") in owner.allowed_project_refs:
            key, integration = candidate, owner
            break
    if key is None or integration is None:
        reject("INVALID_SIGNATURE")
    try:
        message = canonical_json(manifest)
    except (TypeError, ValueError):
        reject("SCHEMA_INVALID")
    if not verify_detached(key.public_key, message, signature):
        reject("INVALID_SIGNATURE")
    try:
        actual_hash = canonical_hash(payload)
    except (TypeError, ValueError):
        reject("SCHEMA_INVALID")
    if actual_hash != manifest.get("payload_hash"):
        reject("INVALID_SIGNATURE")  # hash mismatch: payload is not what Core signed
    if manifest.get("audience") != actor.provider_org_id or payload.get("audience") != actor.provider_org_id:
        reject("INVALID_AUDIENCE")
    if manifest.get("issuer") != integration.core_issuer or payload.get("issuer") != integration.core_issuer:
        reject("INVALID_SIGNATURE")
    for field_name in ("export_id", "nonce", "issued_at", "expires_at", "schema_version"):
        if manifest.get(field_name) != payload.get(field_name):
            reject("SCHEMA_INVALID")
    expires_at = _parse_time(manifest["expires_at"])
    if expires_at <= now:
        reject("EXPORT_EXPIRED")
    if db.scalar(select(EvidenceExport.export_id).where(
            EvidenceExport.issuer == manifest["issuer"], EvidenceExport.audience == manifest["audience"],
            EvidenceExport.nonce == manifest["nonce"])) or db.get(EvidenceExport, manifest["export_id"]):
        reject("NONCE_REPLAY", 409)
    consent = payload.get("consent") or {}
    if not consent.get("owner_consent_hash") or not consent.get("claimant_consent_hash") \
            or consent.get("purpose") != "CLAIM_ADJUDICATION":
        reject("CONSENT_REQUIRED")
    if rules.schema_errors(payload):
        reject("SCHEMA_INVALID")
    binding = manifest.get("claimant_binding_hash")
    if not isinstance(binding, str) or len(binding) != 64:
        reject("SCHEMA_INVALID")
    consent_hash = canonical_hash(consent)
    export = EvidenceExport(
        export_id=manifest["export_id"], provider_org_id=actor.provider_org_id,
        integration_id=integration.integration_id, schema_version=manifest["schema_version"],
        issuer=manifest["issuer"], audience=manifest["audience"], nonce=manifest["nonce"],
        issued_at=_parse_time(manifest["issued_at"]), expires_at=expires_at, key_id=key.key_id,
        payload_hash=actual_hash, signature=signature, claimant_binding_hash=binding,
        task_ref=str(payload["task_ref"]), project_ref=str(payload["project_ref"]), consent_hash=consent_hash,
        verification_status="VERIFIED")
    db.add(export)
    db.add(PoolClaimEvidence(provider_org_id=actor.provider_org_id, export_id=export.export_id,
                             evidence_kind="EXPORT_PAYLOAD", content_json=payload, content_hash=actual_hash,
                             submitted_by=actor.user_id))
    audit(db, actor, "export.verify", "evidence_export", export.export_id, "VERIFIED", evidence_hash=actual_hash)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()  # concurrent replay of the same nonce lost the race at the unique constraint
        raise PoolError(409, "NONCE_REPLAY")
    return {"export_id": export.export_id, "verification_status": "VERIFIED", "payload_hash": actual_hash,
            "rejection_code": None}


def revoke_export(db: Session, actor: ProviderActor, export_id: str) -> dict:
    """Core-initiated revocation (consent withdrawn): blocks new processing, keeps history."""
    actor.require("INTEGRATION_SERVICE")
    export = db.get(EvidenceExport, export_id)
    if export is None:
        raise PoolError(404, "NOT_FOUND")
    export.revoked_at = export.revoked_at or utcnow()
    audit(db, actor, "export.revoke", "evidence_export", export_id, "REVOKED")
    db.commit()
    return {"export_id": export_id, "revoked": True}


# ======================================================================= claims (§16.9, §B, §C)
def _transition(db: Session, claim: PoolClaim, to_state: str, actor_type: str, actor_id: str,
                reason: str | None, *, emit: bool = True) -> None:
    from_state = claim.status
    claim.status = to_state
    claim.state_version += 1
    db.add(PoolClaimTransition(provider_org_id=claim.provider_org_id, claim_id=claim.claim_id, from_state=from_state,
                               to_state=to_state, actor_type=actor_type, actor_id=actor_id,
                               state_version=claim.state_version, reason_code=reason, policy_hash=claim.policy_hash,
                               evidence_hash=claim.evidence_hash))
    if to_state in TERMINAL_CLAIM_STATES and claim.closed_at is None:
        claim.closed_at = utcnow()
    if emit:
        event = {"claim_id": claim.claim_id, "state_version": claim.state_version, "status": to_state,
                 "decision_id": claim.final_decision_id, "policy_version_id": claim.policy_version_id,
                 "reason_code": reason}
        db.add(ProviderOutboxEvent(provider_org_id=claim.provider_org_id, integration_id=claim.integration_id,
                                   claim_id=claim.claim_id, state_version=claim.state_version, status=to_state,
                                   decision_id=claim.final_decision_id, policy_version_id=claim.policy_version_id,
                                   occurred_at=utcnow(), payload_hash=canonical_hash(event)))


def _export_payload(db: Session, export_id: str) -> dict:
    evidence = db.scalar(select(PoolClaimEvidence).where(PoolClaimEvidence.export_id == export_id,
                                                         PoolClaimEvidence.evidence_kind == "EXPORT_PAYLOAD"))
    if evidence is None or evidence.content_json is None:
        raise PoolError(409, "RETENTION_PURGED", "Evidence payload is no longer retained")
    return evidence.content_json


def _gate_context(db: Session, claim_or_export, payload: dict, policy: dict | None, *, submitted_at: datetime,
                  deadline_at: datetime, duplicate: bool, export: EvidenceExport, client_ref: str,
                  claimant_ok: bool, suspicion: bool = False) -> tuple[rules.GateContext, PoolReserve | None]:
    now = utcnow()
    reserve = current_reserve(db, client_ref, now)
    consent_ok = export.revoked_at is None
    integrity = {name: rules.PASS for name in INTEGRITY_ORDER}
    integrity["export_not_revoked"] = rules.PASS if export.revoked_at is None else rules.FAIL
    integrity["consent_valid"] = rules.PASS if consent_ok else rules.FAIL
    return rules.GateContext(
        integrity=integrity, tenant_match=export.audience == export.provider_org_id, claimant_authorized=claimant_ok,
        submitted_at=submitted_at, deadline_at=deadline_at, duplicate=duplicate, policy_active=policy is not None,
        reserve_currency=reserve.currency if reserve else None,
        monthly_limit=reserve.monthly_limit if reserve else None,
        available_reserve=reserve.balance if reserve else None, suspicion_flag=suspicion), reserve


def _record_calculation(db: Session, claim: PoolClaim, calc: rules.Calculation, policy_version: ProviderPolicyVersion,
                        actor_id: str, supersedes: str | None = None) -> PoolClaimCalculation:
    body = {"claim_id": claim.claim_id, "policy_hash": policy_version.policy_hash, "formula": rules.FORMULA_VERSION,
            "evidence_hash": claim.evidence_hash, "rate_card": calc.rate_card_version,
            "eligible_tokens": calc.eligible_tokens, "credits": calc.credit_quantity,
            "raw_debit": str(calc.raw_debit), "reserve_debit": str(calc.reserve_debit),
            "lines": [[line.call_ref, line.token_category, line.tokens, line.eligible, line.exclusion_reason]
                      for line in calc.lines]}
    calculation = PoolClaimCalculation(
        provider_org_id=claim.provider_org_id, claim_id=claim.claim_id,
        policy_version_id=policy_version.policy_version_id, policy_hash=policy_version.policy_hash,
        formula_version=rules.FORMULA_VERSION, input_evidence_hash=claim.evidence_hash,
        rate_card_version=calc.rate_card_version, currency=calc.currency or "UNSET",
        eligible_tokens=calc.eligible_tokens, credit_quantity=calc.credit_quantity, raw_debit=calc.raw_debit,
        reserve_debit=calc.reserve_debit, calculation_hash=canonical_hash(body),
        supersedes_calculation_id=supersedes, created_by=actor_id)
    db.add(calculation)
    db.flush()
    for ordinal, line in enumerate(calc.lines, start=1):
        db.add(PoolClaimCalculationLine(
            provider_org_id=claim.provider_org_id, calculation_id=calculation.calculation_id, ordinal=ordinal,
            call_ref=line.call_ref, provider=line.provider, model=line.model, token_category=line.token_category,
            tokens=line.tokens, eligible=line.eligible, exclusion_reason=line.exclusion_reason,
            rate_per_million=line.rate_per_million, cost=line.cost))
    claim.current_calculation_id = calculation.calculation_id
    return calculation


def _record_decision(db: Session, claim: PoolClaim, *, kind: str, outcome: str, decided_by: str, decider_type: str,
                     role: str, rationale: str, evidence_refs: list | None = None,
                     excluded: list | None = None, calculation: PoolClaimCalculation | None = None) -> PoolClaimDecision:
    decision = PoolClaimDecision(
        provider_org_id=claim.provider_org_id, claim_id=claim.claim_id, decision_kind=kind, outcome=outcome,
        decided_by=decided_by, decider_type=decider_type, role_snapshot=role, rationale=rationale,
        evidence_refs=evidence_refs or [], excluded_call_refs=sorted(excluded or []),
        calculation_id=calculation.calculation_id if calculation else None, policy_hash=claim.policy_hash,
        evidence_hash=claim.evidence_hash, calculation_hash=calculation.calculation_hash if calculation else None,
        claim_state_version=claim.state_version)
    db.add(decision)
    db.flush()
    if kind == "FINAL":
        claim.final_decision_id = decision.decision_id
        claim.decision_notified_at = utcnow()
    return decision


def submit_claim(db: Session, actor: ProviderActor, *, export_id: str, claim_token: str,
                 idempotency_key: str | None, now: datetime | None = None) -> dict:
    actor.require("CLAIMANT")
    request = {"export_id": export_id, "claim_token_hash": sha256_hex(claim_token or "")}
    return idempotent(db, actor, idempotency_key, "claim.submit", request,
                      lambda: _submit_claim(db, actor, export_id, claim_token, idempotency_key, now or utcnow()))


def _submit_claim(db: Session, actor: ProviderActor, export_id: str, claim_token: str, key: str | None,
                  now: datetime) -> dict:
    export = db.get(EvidenceExport, export_id)
    # The one-time claim token proves the claimant is the Core user who consented: anything else is 404.
    if export is None or not claim_token or sha256_hex(claim_token) != export.claimant_binding_hash:
        raise PoolError(404, "NOT_FOUND")
    if export.revoked_at is not None:
        raise PoolError(409, "CONSENT_REVOKED")
    integration = db.get(ProviderIntegration, export.integration_id)
    if integration is None or integration.status != "ACTIVE":
        raise PoolError(409, "INTEGRATION_INACTIVE")
    payload = _export_payload(db, export_id)
    policy_version = active_policy(db)
    policy = policy_version.config_json if policy_version else None
    terminal_at = _parse_time(payload["task"]["terminal_at"])
    deadline = terminal_at + timedelta(hours=int((policy or rules.default_policy_config())["claim_window_hours"]))
    intent = f"{export.task_ref}:{policy_version.policy_version_id if policy_version else 'none'}:{actor.user_id}"
    duplicate = db.scalar(select(PoolClaim.claim_id).where(
        (PoolClaim.intent_key == intent) | (PoolClaim.export_id == export_id)))
    if duplicate:
        raise PoolError(409, "DUPLICATE_CLAIM")
    claim = PoolClaim(provider_org_id=actor.provider_org_id, export_id=export_id,
                      integration_id=integration.integration_id, claimant_id=actor.user_id,
                      client_ref=integration.client_ref, task_ref=export.task_ref,
                      policy_version_id=policy_version.policy_version_id if policy_version else None,
                      policy_hash=policy_version.policy_hash if policy_version else None,
                      evidence_hash=export.payload_hash, category=payload.get("failure", {}).get("category"),
                      status="SUBMITTED", state_version=1, idempotency_key=key, intent_key=intent,
                      task_terminal_at=terminal_at, submitted_at=now, deadline_at=deadline)
    db.add(claim)
    db.flush()
    db.add(PoolClaimTransition(provider_org_id=claim.provider_org_id, claim_id=claim.claim_id, from_state=None,
                               to_state="SUBMITTED", actor_type="HUMAN", actor_id=actor.user_id, state_version=1,
                               reason_code=None, policy_hash=claim.policy_hash, evidence_hash=claim.evidence_hash))
    _transition(db, claim, "EVIDENCE_VALIDATING", "SERVICE", SYSTEM_ACTOR_ID, None, emit=False)
    ctx, _ = _gate_context(db, claim, payload, policy, submitted_at=now, deadline_at=deadline, duplicate=False,
                           export=export, client_ref=integration.client_ref, claimant_ok=True,
                           suspicion=bool(payload.get("flags", {}).get("duplicate_suspected")))
    routing = rules.route_claim(payload, ctx, policy)
    _store_routing(claim, routing)
    if routing.calculation is not None and policy_version is not None:
        calculation = _record_calculation(db, claim, routing.calculation, policy_version, SYSTEM_ACTOR_ID)
    else:
        calculation = None
    if routing.state == "REJECTED":
        _record_decision(db, claim, kind="FINAL", outcome="REJECT", decided_by=SYSTEM_ACTOR_ID,
                         decider_type="POLICY_ENGINE", role="POOL_POLICY_ENGINE", rationale=routing.reason_code,
                         calculation=calculation)
        _transition(db, claim, "REJECTED", "SERVICE", SYSTEM_ACTOR_ID, routing.reason_code)
    elif routing.state == "EVIDENCE_ONLY":
        _transition(db, claim, "EVIDENCE_ONLY", "SERVICE", SYSTEM_ACTOR_ID, routing.reason_code)
    elif routing.state == "AUTO_APPROVED":
        _record_decision(db, claim, kind="FINAL", outcome="APPROVE", decided_by=SYSTEM_ACTOR_ID,
                         decider_type="POLICY_ENGINE", role="POOL_POLICY_ENGINE", rationale=routing.reason_code,
                         calculation=calculation)
        _transition(db, claim, "AUTO_APPROVED", "SERVICE", SYSTEM_ACTOR_ID, routing.reason_code)
        _transition(db, claim, "SETTLEMENT_PENDING", "SERVICE", SYSTEM_ACTOR_ID, "SETTLEMENT_READY")
    else:
        _transition(db, claim, "MANUAL_REVIEW", "SERVICE", SYSTEM_ACTOR_ID, "REVIEW_REQUIRED")
        _auto_assign(db, claim, appeal=None)
    audit(db, actor, "claim.submit", "pool_claim", claim.claim_id, claim.status, state_version=claim.state_version,
          policy_hash=claim.policy_hash, evidence_hash=claim.evidence_hash)
    db.flush()
    return claim_view(db, actor, claim)


def _store_routing(claim: PoolClaim, routing: rules.Routing) -> None:
    claim.reason_code = routing.reason_code
    claim.gate_results_json = routing.gates
    claim.manual_triggers_json = routing.triggers
    claim.requires_two_person = routing.requires_two_person
    claim.suspicion_flag = "SUSPICION_FLAG" in routing.triggers
    if routing.score is not None:
        stored = routing.score.stored()
        claim.score_integrity, claim.score_causal = stored["I"], stored["C"]
        claim.score_deterministic, claim.score_usage, claim.score_total = stored["D"], stored["U"], stored["S"]


# ----------------------------------------------------------------------- assignment
def _reviewer_candidates(db: Session, *, roles: tuple[str, ...], exclude: set[str]) -> list[dict]:
    now = utcnow()
    wanted = set(roles) | ({"PROVIDER_ORG_OWNER"} if set(roles) & set(OWNER_DUTIES) else set())
    grants = db.scalars(select(ProviderRoleGrant).where(ProviderRoleGrant.role.in_(wanted),
                                                         ProviderRoleGrant.revoked_at.is_(None))).all()
    reviewer_roles: dict[str, set[str]] = {}
    for grant in grants:
        if grant.valid_from <= now and (grant.expires_at is None or grant.expires_at > now):
            held_roles = {grant.role} | (set(OWNER_DUTIES) if grant.role == "PROVIDER_ORG_OWNER" else set())
            reviewer_roles.setdefault(grant.provider_user_id, set()).update(held_roles)
    candidates = []
    for reviewer_id, held in sorted(reviewer_roles.items()):
        if reviewer_id in exclude:
            continue
        user = db.get(ProviderUser, reviewer_id)
        if user is None or user.status != "ACTIVE":
            continue
        open_count = db.scalar(select(func.count()).select_from(PoolClaimAssignment).where(
            PoolClaimAssignment.reviewer_id == reviewer_id, PoolClaimAssignment.status.in_(("OPEN", "IN_REVIEW"))))
        last = db.scalar(select(func.max(PoolClaimAssignment.assigned_at)).where(
            PoolClaimAssignment.reviewer_id == reviewer_id))
        candidates.append({"reviewer_id": reviewer_id, "open_assignments": open_count, "last_assigned_at": last,
                           "role": "SENIOR_REVIEWER" if "SENIOR_REVIEWER" in held else "CLAIM_REVIEWER"})
    return candidates


def _assign(db: Session, claim: PoolClaim, reviewer: dict, assigned_by: str, appeal_id: str | None) -> None:
    db.add(PoolClaimAssignment(provider_org_id=claim.provider_org_id, claim_id=claim.claim_id, appeal_id=appeal_id,
                               reviewer_id=reviewer["reviewer_id"], role_snapshot=reviewer["role"],
                               assigned_by=assigned_by))
    db.flush()


def _assigned_ids(db: Session, claim_id: str, appeal_id: str | None) -> set[str]:
    query = select(PoolClaimAssignment.reviewer_id).where(PoolClaimAssignment.claim_id == claim_id,
                                                          PoolClaimAssignment.status.in_(("OPEN", "IN_REVIEW")))
    query = query.where(PoolClaimAssignment.appeal_id == appeal_id) if appeal_id else \
        query.where(PoolClaimAssignment.appeal_id.is_(None))
    return set(db.scalars(query).all())


def _deciders(db: Session, claim_id: str) -> set[str]:
    return set(db.scalars(select(PoolClaimDecision.decided_by).where(PoolClaimDecision.claim_id == claim_id)).all())


def _max_open(db: Session, claim: PoolClaim) -> int:
    version = db.get(ProviderPolicyVersion, claim.policy_version_id) if claim.policy_version_id else None
    return int((version.config_json.get("max_open_assignments") if version else None) or 10)


def _auto_assign(db: Session, claim: PoolClaim, appeal: PoolClaimAppeal | None) -> bool:
    """Least-loaded assignment honouring quorum composition. Returns False if the queue stays unassigned."""
    max_open = _max_open(db, claim)
    appeal_id = appeal.appeal_id if appeal else None
    current = _assigned_ids(db, claim.claim_id, appeal_id)
    exclude = {claim.claimant_id} | current
    if appeal is not None:
        exclude |= _deciders(db, claim.claim_id)  # original decision makers never review the appeal
    needed, senior_required = rules.quorum_requirement("appeal" if appeal else "claim", claim.requires_two_person)
    picks: list[dict] = []
    if senior_required:
        senior = rules.pick_reviewer(_reviewer_candidates(db, roles=("SENIOR_REVIEWER",), exclude=exclude), max_open)
        if senior is None:
            return _mark_unassigned(db, claim, appeal)
        picks.append(senior)
        exclude.add(senior["reviewer_id"])
    while len(current) + len(picks) < needed:
        # Fill non-senior slots with CLAIM_REVIEWERs first, so an independent senior stays available
        # for conflict escalation; fall back to any reviewer only if none is free.
        other = rules.pick_reviewer(_reviewer_candidates(db, roles=("CLAIM_REVIEWER",), exclude=exclude), max_open)             or rules.pick_reviewer(_reviewer_candidates(db, roles=REVIEWER_ROLES, exclude=exclude), max_open)
        if other is None:
            return _mark_unassigned(db, claim, appeal)
        picks.append(other)
        exclude.add(other["reviewer_id"])
    for pick in picks:
        _assign(db, claim, pick, SYSTEM_ACTOR_ID, appeal_id)
    if appeal is None and claim.status == "REVIEW_QUEUE_UNASSIGNED":
        _transition(db, claim, "MANUAL_REVIEW", "SERVICE", SYSTEM_ACTOR_ID, "ASSIGNED")
    return True


def _mark_unassigned(db: Session, claim: PoolClaim, appeal: PoolClaimAppeal | None) -> bool:
    if appeal is None and claim.status == "MANUAL_REVIEW":
        _transition(db, claim, "REVIEW_QUEUE_UNASSIGNED", "SERVICE", SYSTEM_ACTOR_ID, "NO_ELIGIBLE_REVIEWER")
    return False


def assign_reviewer(db: Session, actor: ProviderActor, claim_id: str, reviewer_id: str,
                    appeal_id: str | None = None) -> dict:
    actor.require("POOL_ADMIN", "PROVIDER_ORG_OWNER")
    claim = _claim_for_update(db, claim_id)
    if claim.status not in ("MANUAL_REVIEW", "REVIEW_QUEUE_UNASSIGNED", "ESCALATED", "APPEAL_REVIEW"):
        raise PoolError(409, "INVALID_STATE", "Claim is not awaiting review")
    if reviewer_id == claim.claimant_id:
        raise PoolError(403, "SELF_REVIEW_FORBIDDEN")
    if appeal_id is not None:
        appeal = db.get(PoolClaimAppeal, appeal_id)
        if appeal is None or appeal.claim_id != claim_id:
            raise PoolError(404, "NOT_FOUND")
        # Owners decide appeals too, including on claims they decided: appeals are recorded separately.
    candidates = {c["reviewer_id"]: c for c in _reviewer_candidates(db, roles=REVIEWER_ROLES, exclude=set())}
    candidate = candidates.get(reviewer_id)
    if candidate is None:
        raise PoolError(422, "INVALID_INPUT", "User is not an eligible reviewer")
    if candidate["open_assignments"] >= _max_open(db, claim):
        raise PoolError(409, "REVIEWER_AT_CAPACITY")
    if reviewer_id in _assigned_ids(db, claim_id, appeal_id):
        raise PoolError(409, "ALREADY_ASSIGNED")
    _assign(db, claim, candidate, actor.user_id, appeal_id)
    if claim.status == "REVIEW_QUEUE_UNASSIGNED":
        _transition(db, claim, "MANUAL_REVIEW", actor.actor_type, actor.user_id, "ASSIGNED")
    audit(db, actor, "claim.assign", "pool_claim", claim_id, "OK", state_version=claim.state_version,
          metadata={"reviewer_id": reviewer_id, "appeal_id": appeal_id})
    db.commit()
    return claim_view(db, actor, claim)


def take_next_claim(db: Session, actor: ProviderActor) -> dict:
    """A reviewer pulls the oldest claim nobody is reviewing (senior reviewers also take escalations). Claims they
    filed or already decided are skipped; two reviewers pressing at once never get the same claim."""
    actor.require(*REVIEWER_ROLES)
    statuses = ["MANUAL_REVIEW", "REVIEW_QUEUE_UNASSIGNED"] + (["ESCALATED"] if actor.has("SENIOR_REVIEWER") else [])
    open_assignment = select(PoolClaimAssignment.claim_id).where(PoolClaimAssignment.status.in_(("OPEN", "IN_REVIEW")),
                                                                 PoolClaimAssignment.appeal_id.is_(None))
    if actor.has("SENIOR_REVIEWER"):  # an escalated claim still lists its first reviewer's (completed) assignment
        open_assignment = open_assignment.where(PoolClaimAssignment.role_snapshot == "SENIOR_REVIEWER")
    candidates = {c["reviewer_id"]: c for c in _reviewer_candidates(db, roles=REVIEWER_ROLES, exclude=set())}
    me = candidates.get(actor.user_id)
    if me is None:
        raise PoolError(403, "FORBIDDEN", "Only active reviewers take claims")
    for claim in db.scalars(select(PoolClaim).where(PoolClaim.status.in_(statuses),
                                                    PoolClaim.claimant_id != actor.user_id,
                                                    PoolClaim.claim_id.not_in(open_assignment))
                            .order_by(PoolClaim.submitted_at).with_for_update(skip_locked=True).limit(20)).all():
        if actor.user_id in _deciders(db, claim.claim_id):
            continue
        if me["open_assignments"] >= _max_open(db, claim):
            raise PoolError(409, "REVIEWER_AT_CAPACITY", "Finish an open review before taking another")
        _assign(db, claim, me, actor.user_id, None)
        if claim.status == "REVIEW_QUEUE_UNASSIGNED":
            _transition(db, claim, "MANUAL_REVIEW", actor.actor_type, actor.user_id, "ASSIGNED")
        audit(db, actor, "claim.take", "pool_claim", claim.claim_id, "OK", state_version=claim.state_version)
        db.commit()
        return claim_view(db, actor, claim)
    raise PoolError(404, "QUEUE_EMPTY", "No claim is waiting for a reviewer right now")


def review_queue_size(db: Session, actor: ProviderActor) -> dict:
    actor.require(*REVIEWER_ROLES, "POOL_ADMIN", "PROVIDER_ORG_OWNER")
    open_assignment = select(PoolClaimAssignment.claim_id).where(PoolClaimAssignment.status.in_(("OPEN", "IN_REVIEW")))
    waiting = db.scalar(select(func.count()).select_from(PoolClaim).where(
        PoolClaim.status.in_(("MANUAL_REVIEW", "REVIEW_QUEUE_UNASSIGNED")), PoolClaim.claim_id.not_in(open_assignment)))
    escalated = db.scalar(select(func.count()).select_from(PoolClaim).where(PoolClaim.status == "ESCALATED"))
    return {"waiting": waiting or 0, "escalated": escalated or 0}


def escalate_claim(db: Session, actor: ProviderActor, claim_id: str, *, reason: str, expected_version: int) -> dict:
    """An assigned reviewer hands a hard claim to a senior reviewer, with the reason."""
    actor.require(*REVIEWER_ROLES)
    claim = _claim_for_update(db, claim_id)
    _check_version(claim, expected_version)
    if claim.status != "MANUAL_REVIEW":
        raise PoolError(409, "INVALID_STATE", "Only claims under review can be escalated")
    _require_assignment(db, actor, claim, None)
    _complete_assignments(db, claim_id, None)
    _transition(db, claim, "ESCALATED", actor.actor_type, actor.user_id, "REVIEWER_ESCALATED")
    audit(db, actor, "claim.escalate", "pool_claim", claim_id, "OK", state_version=claim.state_version,
          metadata={"text": reason[:2000]})
    db.commit()
    return claim_view(db, actor, claim)


NOTE_ROLES = (*REVIEWER_ROLES, "POOL_ADMIN", "PROVIDER_ORG_OWNER", "POOL_AUDITOR")


def add_claim_note(db: Session, actor: ProviderActor, claim_id: str, *, text: str, flag: bool = False) -> dict:
    """An internal note on a claim (never shown to the claimant). Auditors and admins may raise a flag: the note
    is marked for the pool admins' attention."""
    actor.require(*NOTE_ROLES)
    if flag:
        actor.require("POOL_AUDITOR", "POOL_ADMIN", "PROVIDER_ORG_OWNER")
    claim = db.get(PoolClaim, claim_id)
    if claim is None or not _can_read(db, actor, claim) or claim.claimant_id == actor.user_id:
        raise PoolError(404, "NOT_FOUND")
    audit(db, actor, "claim.flag" if flag else "claim.note", "pool_claim", claim_id, "OK",
          state_version=claim.state_version, metadata={"text": text[:2000]})
    db.commit()
    return {"claim_id": claim_id, "notes": claim_notes(db, claim_id)}


def claim_notes(db: Session, claim_id: str) -> list[dict]:
    rows = db.scalars(select(ProviderAuditEvent).where(
        ProviderAuditEvent.entity_type == "pool_claim", ProviderAuditEvent.entity_id == claim_id,
        ProviderAuditEvent.action.in_(("claim.note", "claim.flag", "claim.escalate")))
        .order_by(ProviderAuditEvent.occurred_at)).all()
    names = {u.provider_user_id: u.display_name for u in db.scalars(select(ProviderUser).where(
        ProviderUser.provider_user_id.in_({r.actor_id for r in rows if r.actor_id})))}
    return [{"kind": {"claim.note": "note", "claim.flag": "flag", "claim.escalate": "escalation"}[r.action],
             "text": (r.metadata_json or {}).get("text", ""), "by": names.get(r.actor_id or "", "system"),
             "at": r.occurred_at.isoformat()} for r in rows]


def _claim_for_update(db: Session, claim_id: str) -> PoolClaim:
    claim = db.scalar(select(PoolClaim).where(PoolClaim.claim_id == claim_id).with_for_update())
    if claim is None:
        raise PoolError(404, "NOT_FOUND")
    return claim


def _require_assignment(db: Session, actor: ProviderActor, claim: PoolClaim, appeal_id: str | None) -> str:
    assignment = db.scalar(select(PoolClaimAssignment).where(
        PoolClaimAssignment.claim_id == claim.claim_id, PoolClaimAssignment.reviewer_id == actor.user_id,
        PoolClaimAssignment.status.in_(("OPEN", "IN_REVIEW")),
        (PoolClaimAssignment.appeal_id == appeal_id) if appeal_id else PoolClaimAssignment.appeal_id.is_(None)))
    if actor.user_id == claim.claimant_id:
        raise PoolError(403, "SELF_REVIEW_FORBIDDEN")
    if assignment is None:
        raise PoolError(403, "FORBIDDEN", "Reviewer is not assigned to this claim")
    return "SENIOR_REVIEWER" if "SENIOR_REVIEWER" in actor.roles else assignment.role_snapshot


def _complete_assignments(db: Session, claim_id: str, appeal_id: str | None) -> None:
    query = select(PoolClaimAssignment).where(PoolClaimAssignment.claim_id == claim_id,
                                              PoolClaimAssignment.status.in_(("OPEN", "IN_REVIEW")))
    query = query.where(PoolClaimAssignment.appeal_id == appeal_id) if appeal_id else \
        query.where(PoolClaimAssignment.appeal_id.is_(None))
    for assignment in db.scalars(query).all():
        assignment.status, assignment.completed_at = "COMPLETED", utcnow()


# ----------------------------------------------------------------------- manual decisions
def _reroute(db: Session, claim: PoolClaim, excluded: frozenset[str]) -> tuple[rules.Routing, ProviderPolicyVersion]:
    """Recompute gates and calculation under the claim's pinned policy (never a newer one)."""
    policy_version = db.get(ProviderPolicyVersion, claim.policy_version_id) if claim.policy_version_id else None
    if policy_version is None:
        raise PoolError(409, "POLICY_NOT_ACTIVE")
    export = db.get_one(EvidenceExport, claim.export_id)
    payload = _export_payload(db, claim.export_id)
    ctx, _ = _gate_context(db, claim, payload, policy_version.config_json, submitted_at=claim.submitted_at,
                           deadline_at=claim.deadline_at, duplicate=False, export=export,
                           client_ref=claim.client_ref, claimant_ok=True, suspicion=claim.suspicion_flag)
    return rules.route_claim(payload, ctx, policy_version.config_json, excluded_call_refs=excluded), policy_version


def _approvable(routing: rules.Routing) -> rules.Calculation:
    """Raise unless the routing can be approved; return its (present, usable) calculation."""
    blockers = rules.approval_blockers(routing.gates)
    if routing.state == "REJECTED":
        blockers.append(routing.reason_code)
    calc = routing.calculation
    if calc is None or {"RATE_CARD_MISSING", "RATE_NOT_FOUND", "CURRENCY_MISMATCH"} & set(calc.issues):
        blockers.append("CALCULATION_UNAVAILABLE")
    elif calc.eligible_tokens <= 0:
        blockers.append("NO_ELIGIBLE_TOKENS")
    if blockers or calc is None:
        raise PoolError(409, "HARD_GATE_FAILED", "Cannot approve: " + ", ".join(sorted(set(blockers))))
    return calc


def decide(db: Session, actor: ProviderActor, claim_id: str, *, outcome: str, rationale: str,
           evidence_refs: list[str], expected_version: int, excluded_call_refs: list[str] | None = None) -> dict:
    actor.require(*REVIEWER_ROLES)
    if outcome not in ("APPROVE", "PARTIAL_APPROVE", "REJECT", "WITHHOLD"):
        raise PoolError(422, "INVALID_INPUT", "Unknown outcome")
    if not rationale or not rationale.strip() or not evidence_refs:
        raise PoolError(422, "INVALID_INPUT", "A rationale and evidence references are required")
    excluded = sorted(set(excluded_call_refs or []))
    if (outcome == "PARTIAL_APPROVE") != bool(excluded):
        raise PoolError(422, "INVALID_INPUT", "PARTIAL_APPROVE requires excluded call refs (and only it)")
    claim = _claim_for_update(db, claim_id)
    role = _require_assignment(db, actor, claim, None)
    if claim.status not in ("MANUAL_REVIEW", "ESCALATED"):
        raise PoolError(409, "INVALID_STATE", "Claim is not awaiting a decision")
    _check_version(claim, expected_version)
    routing = None
    if outcome in ("APPROVE", "PARTIAL_APPROVE"):
        routing, _ = _reroute(db, claim, frozenset(excluded))
        _approvable(routing)
    try:
        with db.begin_nested():
            _record_decision(db, claim, kind="VOTE", outcome=outcome, decided_by=actor.user_id, decider_type="HUMAN",
                             role=role, rationale=rationale.strip(), evidence_refs=evidence_refs, excluded=excluded)
    except IntegrityError:
        raise PoolError(409, "DUPLICATE_VOTE", "Reviewer already voted on this claim version")
    votes = db.scalars(select(PoolClaimDecision).where(
        PoolClaimDecision.claim_id == claim_id, PoolClaimDecision.decision_kind == "VOTE",
        PoolClaimDecision.claim_state_version == claim.state_version)).all()
    needed, senior = (1, True) if claim.status == "ESCALATED" else rules.quorum_requirement(
        "claim", claim.requires_two_person)
    keyed = [rules.Vote(v.decided_by, v.role_snapshot, f"{v.outcome}:{','.join(v.excluded_call_refs)}") for v in votes]
    state, final = rules.evaluate_quorum(keyed, needed, senior)
    if state == "PENDING":
        audit(db, actor, "claim.vote", "pool_claim", claim_id, "QUORUM_NOT_MET", state_version=claim.state_version)
        db.commit()
        return {**claim_view(db, actor, claim), "quorum": "PENDING"}
    if state == "CONFLICT":
        _complete_assignments(db, claim_id, None)
        _transition(db, claim, "ESCALATED", "SERVICE", SYSTEM_ACTOR_ID, "SENIOR_ESCALATION")
        voters = {v.decided_by for v in votes}
        candidates = _reviewer_candidates(db, roles=("SENIOR_REVIEWER",), exclude=voters | {claim.claimant_id})
        senior_pick = rules.pick_reviewer(candidates, 10)
        if senior_pick:
            _assign(db, claim, senior_pick, SYSTEM_ACTOR_ID, None)
        audit(db, actor, "claim.vote", "pool_claim", claim_id,
              "SENIOR_ESCALATION" if senior_pick else "SENIOR_ESCALATION_UNASSIGNED", state_version=claim.state_version)
        db.commit()
        return {**claim_view(db, actor, claim), "quorum": "CONFLICT"}
    if final is None:
        raise PoolError(500, "INTERNAL_ERROR", "Quorum reached without an outcome")
    final_outcome = final.split(":", 1)[0]
    _finalize_claim(db, actor, claim, final_outcome, rationale.strip(), evidence_refs, excluded, routing)
    audit(db, actor, "claim.decide", "pool_claim", claim_id, claim.status, state_version=claim.state_version,
          policy_hash=claim.policy_hash, evidence_hash=claim.evidence_hash)
    db.commit()
    return {**claim_view(db, actor, claim), "quorum": "FINAL"}


def _finalize_claim(db: Session, actor: ProviderActor, claim: PoolClaim, outcome: str, rationale: str,
                    evidence_refs: list[str], excluded: list[str], routing: rules.Routing | None) -> None:
    _complete_assignments(db, claim.claim_id, None)
    if outcome in ("APPROVE", "PARTIAL_APPROVE"):
        if routing is None:
            routing, _ = _reroute(db, claim, frozenset(excluded))
        approved_calc = _approvable(routing)
        policy_version = db.get_one(ProviderPolicyVersion, claim.policy_version_id)
        calculation = _record_calculation(db, claim, approved_calc, policy_version, actor.user_id,
                                          supersedes=claim.current_calculation_id)
        _record_decision(db, claim, kind="FINAL", outcome=outcome, decided_by=actor.user_id, decider_type="HUMAN",
                         role="SENIOR_REVIEWER" if "SENIOR_REVIEWER" in actor.roles else "CLAIM_REVIEWER",
                         rationale=rationale, evidence_refs=evidence_refs, excluded=excluded, calculation=calculation)
        _transition(db, claim, "MANUALLY_APPROVED", actor.actor_type, actor.user_id, outcome)
        _transition(db, claim, "SETTLEMENT_PENDING", "SERVICE", SYSTEM_ACTOR_ID, "SETTLEMENT_READY")
    else:
        _record_decision(db, claim, kind="FINAL", outcome=outcome, decided_by=actor.user_id, decider_type="HUMAN",
                         role="SENIOR_REVIEWER" if "SENIOR_REVIEWER" in actor.roles else "CLAIM_REVIEWER",
                         rationale=rationale, evidence_refs=evidence_refs)
        _transition(db, claim, "REJECTED" if outcome == "REJECT" else "WITHHELD", actor.actor_type, actor.user_id,
                    outcome)


def request_information(db: Session, actor: ProviderActor, claim_id: str, *, reason: str, categories: list[str],
                        expected_version: int) -> dict:
    actor.require(*REVIEWER_ROLES)
    claim = _claim_for_update(db, claim_id)
    _require_assignment(db, actor, claim, None)
    if claim.status not in ("MANUAL_REVIEW", "ESCALATED"):
        raise PoolError(409, "INVALID_STATE")
    _check_version(claim, expected_version)
    if not reason.strip() or not categories:
        raise PoolError(422, "INVALID_INPUT", "Reason and requested evidence categories are required")
    _transition(db, claim, "MORE_INFO_REQUESTED", actor.actor_type, actor.user_id, "INFO_REQUESTED")
    audit(db, actor, "claim.request_information", "pool_claim", claim_id, "OK", state_version=claim.state_version,
          metadata={"categories": sorted(categories)})
    db.commit()
    return claim_view(db, actor, claim)


def respond_information(db: Session, actor: ProviderActor, claim_id: str, *, statement: str,
                        expected_version: int) -> dict:
    """Claimant reply. It is reviewer context only: signed evidence and gates are never altered by it."""
    claim = _own_claim(db, actor, claim_id, lock=True)
    if claim.status != "MORE_INFO_REQUESTED":
        raise PoolError(409, "INVALID_STATE")
    _check_version(claim, expected_version)
    content = {"statement": statement[:4000]}
    db.add(PoolClaimEvidence(provider_org_id=claim.provider_org_id, export_id=claim.export_id,
                             claim_id=claim.claim_id, evidence_kind="INFO_RESPONSE", content_json=content,
                             content_hash=canonical_hash(content), submitted_by=actor.user_id))
    _transition(db, claim, "MANUAL_REVIEW", actor.actor_type, actor.user_id, "INFO_PROVIDED")
    audit(db, actor, "claim.respond_information", "pool_claim", claim_id, "OK", state_version=claim.state_version)
    db.commit()
    return claim_view(db, actor, claim)


def withdraw_claim(db: Session, actor: ProviderActor, claim_id: str, expected_version: int) -> dict:
    claim = _own_claim(db, actor, claim_id, lock=True)
    if claim.status not in WITHDRAWABLE_STATES:
        raise PoolError(409, "INVALID_STATE", "Claim can no longer be withdrawn")
    _check_version(claim, expected_version)
    _complete_assignments(db, claim_id, None)
    _transition(db, claim, "WITHDRAWN", actor.actor_type, actor.user_id, "CLAIMANT_WITHDREW")
    audit(db, actor, "claim.withdraw", "pool_claim", claim_id, "OK", state_version=claim.state_version)
    db.commit()
    return claim_view(db, actor, claim)


# ----------------------------------------------------------------------- settlement (§B5)
def settle(db: Session, actor: ProviderActor, claim_id: str) -> dict:
    """SYSTEM_LEDGER only. All-or-nothing; idempotent per claim + decision."""
    actor.require("SYSTEM_LEDGER")
    claim = _claim_for_update(db, claim_id)                    # lock 1: claim
    if claim.status == "SETTLED" or claim.status.startswith("APPEAL_"):
        return claim_view(db, actor, claim)
    if claim.status not in ("SETTLEMENT_PENDING", "SETTLEMENT_BLOCKED"):
        raise PoolError(409, "INVALID_STATE", "Claim is not ready for settlement")
    calculation = db.get(PoolClaimCalculation, claim.current_calculation_id) if claim.current_calculation_id else None
    if calculation is None or claim.final_decision_id is None:
        raise PoolError(409, "HARD_GATE_FAILED", "No approved calculation")
    now = utcnow()
    reserve = current_reserve(db, claim.client_ref, now, lock=True)  # lock 2: reserve
    claim.settlement_attempts += 1
    if reserve is None or reserve.currency != calculation.currency:
        return _block(db, actor, claim, "CURRENCY_MISMATCH" if reserve else "RESERVE_INSUFFICIENT")
    if reserve.balance < calculation.reserve_debit:
        return _block(db, actor, claim, "RESERVE_INSUFFICIENT")  # no partial settlement, ever
    if claim.status == "SETTLEMENT_BLOCKED":
        _transition(db, claim, "SETTLEMENT_PENDING", "SERVICE", actor.user_id, "RESERVE_REVALIDATED")
    prefix = f"pool:settle:{claim.claim_id}:{claim.final_decision_id}"
    common = {"claim_id": claim.claim_id, "decision_id": claim.final_decision_id,
                  "calculation_id": calculation.calculation_id, "correlation_key": prefix, "policy_hash": claim.policy_hash,
                  "evidence_hash": claim.evidence_hash, "calculation_hash": calculation.calculation_hash}
    _post(db, actor.user_id, reserve, account="RESERVE", entry_type="SETTLEMENT_DEBIT",       # lock 3: ledger
          reserve_delta=-calculation.reserve_debit, idempotency_key=f"{prefix}:reserve-debit", **common)
    _post(db, actor.user_id, reserve, account="CLAIMANT_CREDIT", entry_type="SETTLEMENT_CREDIT",
          claimant_id=claim.claimant_id, credit_delta=calculation.credit_quantity,
          idempotency_key=f"{prefix}:claimant-credit", **common)
    reserve.balance -= calculation.reserve_debit
    reserve.state_version += 1
    _credit(db, claim.provider_org_id, claim.claimant_id, calculation.credit_quantity)
    claim.decision_notified_at = now
    _transition(db, claim, "SETTLED", "SERVICE", actor.user_id, "SETTLED_SIMULATED")
    audit(db, actor, "claim.settle", "pool_claim", claim_id, "SETTLED_SIMULATED", state_version=claim.state_version,
          policy_hash=claim.policy_hash, evidence_hash=claim.evidence_hash)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()  # the ledger idempotency key already exists: a concurrent settle won
        return claim_view(db, actor, db.get_one(PoolClaim, claim_id))
    return claim_view(db, actor, claim)


def _block(db: Session, actor: ProviderActor, claim: PoolClaim, reason: str) -> dict:
    if claim.status != "SETTLEMENT_BLOCKED":
        _transition(db, claim, "SETTLEMENT_BLOCKED", "SERVICE", actor.user_id, reason)
    audit(db, actor, "claim.settle", "pool_claim", claim.claim_id, reason, state_version=claim.state_version)
    db.commit()
    return claim_view(db, actor, claim)


def _credit(db: Session, org_id: str, claimant_id: str, delta: int) -> None:
    account = db.scalar(select(ClaimantCreditAccount).where(
        ClaimantCreditAccount.claimant_id == claimant_id).with_for_update())
    if account is None:
        account = ClaimantCreditAccount(provider_org_id=org_id, claimant_id=claimant_id, credit_balance=0)
        db.add(account)
    account.credit_balance = (account.credit_balance or 0) + delta
    if account.credit_balance < 0:
        raise PoolError(409, "HARD_GATE_FAILED", "Credit balance cannot become negative")


def settle_pending(db: Session, actor: ProviderActor) -> list[dict]:
    """Settlement worker sweep for one tenant (SETTLEMENT_PENDING and re-checks of BLOCKED)."""
    actor.require("SYSTEM_LEDGER")
    ids = db.scalars(select(PoolClaim.claim_id).where(
        PoolClaim.status.in_(("SETTLEMENT_PENDING", "SETTLEMENT_BLOCKED"))).order_by(PoolClaim.submitted_at)).all()
    db.commit()
    return [settle(db, actor, claim_id) for claim_id in ids]


# ----------------------------------------------------------------------- appeals (§B7)
def submit_appeal(db: Session, actor: ProviderActor, claim_id: str, *, grounds: str, idempotency_key: str | None,
                  now: datetime | None = None) -> dict:
    actor.require("CLAIMANT")
    return idempotent(db, actor, idempotency_key, "appeal.submit", {"claim_id": claim_id, "grounds": grounds},
                      lambda: _submit_appeal(db, actor, claim_id, grounds, idempotency_key, now or utcnow()))


def _submit_appeal(db: Session, actor: ProviderActor, claim_id: str, grounds: str, key: str | None,
                   now: datetime) -> dict:
    claim = _own_claim(db, actor, claim_id, lock=True)
    if db.scalar(select(PoolClaimAppeal.appeal_id).where(PoolClaimAppeal.claim_id == claim_id)):
        raise PoolError(409, "DUPLICATE_CLAIM", "An appeal already exists for this claim")
    if claim.status not in APPEALABLE_STATES or claim.final_decision_id is None:
        raise PoolError(409, "INVALID_STATE", "Claim has no appealable decision")
    if not grounds or not grounds.strip():
        raise PoolError(422, "INVALID_INPUT", "Grounds are required")
    if claim.decision_notified_at is None:
        raise PoolError(409, "INVALID_STATE", "The decision has not been notified yet")
    policy = db.get_one(ProviderPolicyVersion, claim.policy_version_id).config_json
    deadline = rules.appeal_deadline(_as_utc(claim.decision_notified_at), policy)
    if not rules.within_window(now, deadline):
        raise PoolError(409, "APPEAL_WINDOW_CLOSED")
    calculation = db.get(PoolClaimCalculation, claim.current_calculation_id) if claim.current_calculation_id else None
    appeal = PoolClaimAppeal(provider_org_id=claim.provider_org_id, claim_id=claim_id,
                             original_decision_id=claim.final_decision_id,
                             original_calculation_hash=calculation.calculation_hash if calculation else None,
                             policy_version_id=claim.policy_version_id, grounds=grounds.strip()[:4000],
                             submitted_by=actor.user_id, submitted_at=now, deadline_at=deadline,
                             idempotency_key=key)
    db.add(appeal)
    db.flush()
    _transition(db, claim, "APPEAL_OPEN", actor.actor_type, actor.user_id, "APPEAL_SUBMITTED")
    _transition(db, claim, "APPEAL_REVIEW", "SERVICE", SYSTEM_ACTOR_ID, "APPEAL_ASSIGNMENT")
    _auto_assign(db, claim, appeal)
    audit(db, actor, "appeal.submit", "pool_claim_appeal", appeal.appeal_id, "APPEAL_REVIEW",
          state_version=claim.state_version)
    db.flush()
    return appeal_view(db, appeal)


APPEAL_FINAL_STATE = {"UPHELD": "APPEAL_UPHELD", "CHANGED": "APPEAL_CHANGED",
                      "PARTIALLY_CHANGED": "APPEAL_PARTIAL", "DISMISSED_DUPLICATE": "APPEAL_DISMISSED"}


def vote_appeal(db: Session, actor: ProviderActor, appeal_id: str, *, outcome: str, rationale: str,
                expected_version: int, excluded_call_refs: list[str] | None = None) -> dict:
    actor.require(*REVIEWER_ROLES)
    if outcome not in ("UPHELD", "CHANGED", "PARTIALLY_CHANGED", "RETURNED_FOR_INFORMATION", "DISMISSED_DUPLICATE"):
        raise PoolError(422, "INVALID_INPUT")
    if not rationale or not rationale.strip():
        raise PoolError(422, "INVALID_INPUT", "A rationale is required")
    excluded = sorted(set(excluded_call_refs or []))
    if (outcome == "PARTIALLY_CHANGED") != bool(excluded):
        raise PoolError(422, "INVALID_INPUT", "PARTIALLY_CHANGED requires excluded call refs (and only it)")
    appeal = db.scalar(select(PoolClaimAppeal).where(PoolClaimAppeal.appeal_id == appeal_id))
    if appeal is None:
        raise PoolError(404, "NOT_FOUND")
    claim = _claim_for_update(db, appeal.claim_id)          # claim lock first (lock order)
    appeal = db.execute(select(PoolClaimAppeal).where(PoolClaimAppeal.appeal_id == appeal_id)
                        .with_for_update()).scalar_one()
    # Owners may decide the appeal of a claim they decided (two roles only); the claimant never decides.
    if actor.user_id == claim.claimant_id:
        raise PoolError(403, "SELF_REVIEW_FORBIDDEN", "A claimant cannot decide their own appeal")
    role = _require_assignment(db, actor, claim, appeal_id)
    if appeal.status not in ("APPEAL_REVIEW", "ESCALATED"):
        raise PoolError(409, "INVALID_STATE")
    _check_version(appeal, expected_version)
    try:
        with db.begin_nested():
            db.add(AppealDecision(provider_org_id=appeal.provider_org_id, appeal_id=appeal_id, decision_kind="VOTE",
                                  outcome=outcome, decided_by=actor.user_id, role_snapshot=role,
                                  rationale=rationale.strip(), excluded_call_refs=excluded,
                                  appeal_state_version=appeal.state_version))
            db.flush()
    except IntegrityError:
        raise PoolError(409, "DUPLICATE_VOTE")
    votes = db.scalars(select(AppealDecision).where(AppealDecision.appeal_id == appeal_id,
                                                    AppealDecision.decision_kind == "VOTE",
                                                    AppealDecision.appeal_state_version == appeal.state_version)).all()
    needed, senior = (1, True) if appeal.status == "ESCALATED" else rules.quorum_requirement("appeal", False)
    state, final = rules.evaluate_quorum(
        [rules.Vote(v.decided_by, v.role_snapshot, f"{v.outcome}:{','.join(v.excluded_call_refs)}") for v in votes],
        needed, senior)
    if state == "PENDING":
        db.commit()
        return {**appeal_view(db, appeal), "quorum": "PENDING"}
    if state == "CONFLICT":
        _complete_assignments(db, claim.claim_id, appeal_id)
        appeal.status = "ESCALATED"
        appeal.state_version += 1
        exclude = {v.decided_by for v in votes} | _deciders(db, claim.claim_id) | {claim.claimant_id}
        pick = rules.pick_reviewer(_reviewer_candidates(db, roles=("SENIOR_REVIEWER",), exclude=exclude), 10)
        if pick:
            _assign(db, claim, pick, SYSTEM_ACTOR_ID, appeal_id)
        audit(db, actor, "appeal.vote", "pool_claim_appeal", appeal_id, "SENIOR_ESCALATION")
        db.commit()
        return {**appeal_view(db, appeal), "quorum": "CONFLICT"}
    if final is None:
        raise PoolError(500, "INTERNAL_ERROR", "Quorum reached without an outcome")
    final_outcome = final.split(":", 1)[0]
    db.add(AppealDecision(provider_org_id=appeal.provider_org_id, appeal_id=appeal_id, decision_kind="FINAL",
                          outcome=final_outcome, decided_by=actor.user_id, role_snapshot=role,
                          rationale=rationale.strip(), excluded_call_refs=excluded,
                          appeal_state_version=appeal.state_version))
    if final_outcome == "RETURNED_FOR_INFORMATION":
        appeal.status = "RETURNED_FOR_INFORMATION"
        appeal.state_version += 1
    else:
        _resolve_appeal(db, actor, claim, appeal, final_outcome, excluded, rationale.strip())
    audit(db, actor, "appeal.decide", "pool_claim_appeal", appeal_id, appeal.status,
          state_version=claim.state_version)
    db.commit()
    return {**appeal_view(db, appeal), "quorum": "FINAL"}


def _resolve_appeal(db: Session, actor: ProviderActor, claim: PoolClaim, appeal: PoolClaimAppeal, outcome: str,
                    excluded: list[str], rationale: str) -> None:
    _complete_assignments(db, claim.claim_id, appeal.appeal_id)
    appeal.status = {"UPHELD": "UPHELD", "CHANGED": "CHANGED", "PARTIALLY_CHANGED": "PARTIALLY_CHANGED",
                     "DISMISSED_DUPLICATE": "DISMISSED_DUPLICATE"}[outcome]
    appeal.state_version += 1
    if outcome in ("CHANGED", "PARTIALLY_CHANGED"):
        original = db.get_one(PoolClaimDecision, appeal.original_decision_id)
        originally_paid = claim.status == "APPEAL_REVIEW" and (db.scalar(select(func.count()).select_from(
            SimulatedLedgerEntry).where(SimulatedLedgerEntry.claim_id == claim.claim_id,
                                        SimulatedLedgerEntry.entry_type == "SETTLEMENT_DEBIT")) or 0) > 0
        old_debit, old_credits = _paid_totals(db, claim.claim_id)
        if outcome == "CHANGED" and original.outcome in ("APPROVE", "PARTIAL_APPROVE") and originally_paid:
            new_debit, new_credits, calculation, new_outcome = Decimal(0), 0, None, "REJECT"
        else:
            routing, policy_version = _reroute(db, claim, frozenset(excluded))
            approved_calc = _approvable(routing)
            calculation = _record_calculation(db, claim, approved_calc, policy_version, actor.user_id,
                                              supersedes=claim.current_calculation_id)
            new_debit, new_credits = calculation.reserve_debit, calculation.credit_quantity
            new_outcome = "PARTIAL_APPROVE" if excluded else "APPROVE"
        successor = _record_decision(db, claim, kind="FINAL", outcome=new_outcome, decided_by=actor.user_id,
                                     decider_type="HUMAN", role="SENIOR_REVIEWER", rationale=rationale,
                                     excluded=excluded, calculation=calculation)
        _adjust(db, actor, claim, appeal, successor, new_debit - old_debit, new_credits - old_credits, calculation)
    _transition(db, claim, APPEAL_FINAL_STATE[outcome], actor.actor_type, actor.user_id, outcome)


def _paid_totals(db: Session, claim_id: str) -> tuple[Decimal, int]:
    debit = db.scalar(select(func.coalesce(func.sum(SimulatedLedgerEntry.reserve_delta), 0)).where(
        SimulatedLedgerEntry.claim_id == claim_id, SimulatedLedgerEntry.account == "RESERVE"))
    credits = db.scalar(select(func.coalesce(func.sum(SimulatedLedgerEntry.credit_delta), 0)).where(
        SimulatedLedgerEntry.claim_id == claim_id, SimulatedLedgerEntry.account == "CLAIMANT_CREDIT"))
    return -Decimal(debit if debit is not None else 0), int(credits or 0)


def _adjust(db: Session, actor: ProviderActor, claim: PoolClaim, appeal: PoolClaimAppeal,
            decision: PoolClaimDecision, debit_delta: Decimal, credit_delta: int,
            calculation: PoolClaimCalculation | None) -> None:
    """Compensating entries only; history is never rewritten. Lock order: claim (held) -> reserve -> ledger."""
    if debit_delta == 0 and credit_delta == 0:
        return
    reserve = current_reserve(db, claim.client_ref, utcnow(), lock=True)
    if reserve is None:
        raise PoolError(409, "RESERVE_INSUFFICIENT")
    if debit_delta > 0 and reserve.balance < debit_delta:
        raise PoolError(409, "RESERVE_INSUFFICIENT", "Reserve cannot fund the changed appeal outcome")
    prefix = f"pool:appeal:{appeal.appeal_id}:{decision.decision_id}"
    common = {"claim_id": claim.claim_id, "decision_id": decision.decision_id,
                  "calculation_id": calculation.calculation_id if calculation else None, "correlation_key": prefix,
                  "policy_hash": claim.policy_hash, "evidence_hash": claim.evidence_hash,
                  "calculation_hash": calculation.calculation_hash if calculation else None}
    reversal = debit_delta < 0
    _post(db, "SYSTEM_LEDGER", reserve, account="RESERVE",
          entry_type="COMPENSATING_REVERSAL" if reversal else "ADJUSTMENT_DEBIT", reserve_delta=-debit_delta,
          idempotency_key=f"{prefix}:reserve-adjust", **common)
    _post(db, "SYSTEM_LEDGER", reserve, account="CLAIMANT_CREDIT",
          entry_type="COMPENSATING_REVERSAL" if credit_delta < 0 else "ADJUSTMENT_CREDIT",
          claimant_id=claim.claimant_id, credit_delta=credit_delta, idempotency_key=f"{prefix}:claimant-adjust",
          **common)
    reserve.balance -= debit_delta
    reserve.state_version += 1
    _credit(db, claim.provider_org_id, claim.claimant_id, credit_delta)


def appeal_view(db: Session, appeal: PoolClaimAppeal) -> dict:
    return {"appeal_id": appeal.appeal_id, "claim_id": appeal.claim_id, "status": appeal.status,
            "state_version": appeal.state_version, "deadline_at": appeal.deadline_at.isoformat(),
            "original_decision_id": appeal.original_decision_id,
            "assigned_reviewers": sorted(_assigned_ids(db, appeal.claim_id, appeal.appeal_id))}


# ----------------------------------------------------------------------- read models
def _own_claim(db: Session, actor: ProviderActor, claim_id: str, *, lock: bool = False) -> PoolClaim:
    query = select(PoolClaim).where(PoolClaim.claim_id == claim_id)
    claim = db.scalar(query.with_for_update() if lock else query)
    if claim is None or claim.claimant_id != actor.user_id:
        raise PoolError(404, "NOT_FOUND")
    return claim


def _can_read(db: Session, actor: ProviderActor, claim: PoolClaim) -> bool:
    if actor.has(*OVERSIGHT_ROLES, "SYSTEM_LEDGER"):
        return True
    if claim.claimant_id == actor.user_id:
        return True
    if actor.has("CLAIM_REVIEWER"):
        return db.scalar(select(PoolClaimAssignment.assignment_id).where(
            PoolClaimAssignment.claim_id == claim.claim_id,
            PoolClaimAssignment.reviewer_id == actor.user_id)) is not None
    return False


def get_claim(db: Session, actor: ProviderActor, claim_id: str) -> dict:
    claim = db.get(PoolClaim, claim_id)
    if claim is None or not _can_read(db, actor, claim):
        raise PoolError(404, "NOT_FOUND")
    return claim_view(db, actor, claim, detailed=True)


def claim_view(db: Session, actor: ProviderActor, claim: PoolClaim, *, detailed: bool = False) -> dict:
    calculation = db.get(PoolClaimCalculation, claim.current_calculation_id) if claim.current_calculation_id else None
    view = {"claim_id": claim.claim_id, "status": claim.status, "state_version": claim.state_version,
            "reason_code": claim.reason_code, "deadline_at": claim.deadline_at.isoformat(),
            "submitted_at": claim.submitted_at.isoformat(), "export_id": claim.export_id,
            "policy_version_id": claim.policy_version_id, "simulated": True,
            "credit_quantity": calculation.credit_quantity if calculation else None,
            "decision_notified_at": claim.decision_notified_at.isoformat() if claim.decision_notified_at else None}
    paid_debit, settled = _paid_totals(db, claim.claim_id)
    view.update({"settled_credits": settled, "paid_debit": str(paid_debit),
                 "settlement_currency": calculation.currency if calculation else None})
    payload = db.scalar(select(PoolClaimEvidence.content_json).where(
        PoolClaimEvidence.export_id == claim.export_id, PoolClaimEvidence.evidence_kind == "EXPORT_PAYLOAD"))
    context = (payload or {}).get("claim_context") or {}
    view["claim_context"] = {"claim_type": context.get("claim_type"), "reason": context.get("reason"),
                             "note_to_reviewer": context.get("note_to_reviewer"),
                             "evidence_categories": ((payload or {}).get("consent") or {}).get("categories")}
    reviewer_view = actor.user_id != claim.claimant_id or actor.has(*OVERSIGHT_ROLES)
    if reviewer_view:
        view.update({
            "claimant_id": claim.claimant_id, "category": claim.category, "policy_hash": claim.policy_hash,
            "evidence_hash": claim.evidence_hash, "gates": claim.gate_results_json,
            "manual_triggers": claim.manual_triggers_json, "requires_two_person": claim.requires_two_person,
            "score": {"I": _s(claim.score_integrity), "C": _s(claim.score_causal),
                      "D": _s(claim.score_deterministic), "U": _s(claim.score_usage), "S": _s(claim.score_total)},
            "reserve_debit": str(calculation.reserve_debit) if calculation else None,
            "currency": calculation.currency if calculation else None,
            "assigned_reviewers": sorted(_assigned_ids(db, claim.claim_id, None)),
        })
    if detailed and reviewer_view:
        view["transitions"] = [
            {"from": t.from_state, "to": t.to_state, "state_version": t.state_version, "reason": t.reason_code,
             "actor_type": t.actor_type, "at": t.occurred_at.isoformat()}
            for t in db.scalars(select(PoolClaimTransition).where(PoolClaimTransition.claim_id == claim.claim_id)
                                .order_by(PoolClaimTransition.state_version)).all()]
        view["decisions"] = [
            {"decision_id": d.decision_id, "kind": d.decision_kind, "outcome": d.outcome, "decided_by": d.decided_by,
             "decider_type": d.decider_type, "rationale": d.rationale, "excluded_call_refs": d.excluded_call_refs,
             "claim_state_version": d.claim_state_version}
            for d in db.scalars(select(PoolClaimDecision).where(PoolClaimDecision.claim_id == claim.claim_id)
                                .order_by(PoolClaimDecision.created_at)).all()]
        if calculation:
            view["calculation_lines"] = [
                {"call_ref": line.call_ref, "category": line.token_category, "tokens": line.tokens,
                 "eligible": line.eligible, "exclusion_reason": line.exclusion_reason, "cost": str(line.cost)}
                for line in db.scalars(select(PoolClaimCalculationLine).where(
                    PoolClaimCalculationLine.calculation_id == calculation.calculation_id)
                    .order_by(PoolClaimCalculationLine.ordinal)).all()]
    if detailed and reviewer_view and actor.has(*NOTE_ROLES):
        view["notes"] = claim_notes(db, claim.claim_id)
    if detailed:
        view["ledger"] = [
            {"entry_type": e.entry_type, "account": e.account, "reserve_delta": str(e.reserve_delta),
             "credit_delta": e.credit_delta, "currency": e.currency, "created_at": e.created_at.isoformat()}
            for e in db.scalars(select(SimulatedLedgerEntry).where(SimulatedLedgerEntry.claim_id == claim.claim_id)
                                .order_by(SimulatedLedgerEntry.created_at)).all()]
    appeal = db.scalar(select(PoolClaimAppeal).where(PoolClaimAppeal.claim_id == claim.claim_id))
    view["appeal"] = appeal_view(db, appeal) if appeal else None
    return view


def _s(value) -> str | None:
    return None if value is None else str(value)


def list_claims(db: Session, actor: ProviderActor, status: str | None = None) -> list[dict]:
    query = select(PoolClaim).order_by(PoolClaim.submitted_at.desc())
    if status:
        query = query.where(PoolClaim.status == status)
    if not actor.has(*OVERSIGHT_ROLES, "SYSTEM_LEDGER"):
        if actor.has("CLAIM_REVIEWER"):
            assigned = select(PoolClaimAssignment.claim_id).where(PoolClaimAssignment.reviewer_id == actor.user_id)
            query = query.where((PoolClaim.claim_id.in_(assigned)) | (PoolClaim.claimant_id == actor.user_id))
        else:
            query = query.where(PoolClaim.claimant_id == actor.user_id)
    return [claim_view(db, actor, claim) for claim in db.scalars(query.limit(200)).all()]


def list_ledger(db: Session, actor: ProviderActor, *, limit: int = 100, offset: int = 0) -> list[dict]:
    """The owner sees the whole ledger; a claimant sees the entries of their own claims."""
    actor.require("POOL_AUDITOR", "POOL_ADMIN", "PROVIDER_ORG_OWNER", "CLAIMANT")
    query = select(SimulatedLedgerEntry)
    if not actor.has("PROVIDER_ORG_OWNER", "POOL_AUDITOR", "POOL_ADMIN"):
        own = select(PoolClaim.claim_id).where(PoolClaim.claimant_id == actor.user_id)
        query = query.where(SimulatedLedgerEntry.claim_id.in_(own))
    entries = db.scalars(query.order_by(SimulatedLedgerEntry.created_at, SimulatedLedgerEntry.entry_id)
                         .limit(min(limit, 500)).offset(max(offset, 0))).all()
    return [{"entry_id": e.entry_id, "account": e.account, "entry_type": e.entry_type, "claim_id": e.claim_id,
             "reserve_delta": str(e.reserve_delta), "credit_delta": e.credit_delta, "currency": e.currency,
             "idempotency_key": e.idempotency_key, "created_at": e.created_at.isoformat(), "simulated": True}
            for e in entries]


def list_audit(db: Session, actor: ProviderActor, *, limit: int = 100) -> list[dict]:
    actor.require("POOL_AUDITOR", "POOL_ADMIN", "PROVIDER_ORG_OWNER")
    from .models import ProviderAuditEvent
    events = db.scalars(select(ProviderAuditEvent).order_by(ProviderAuditEvent.occurred_at.desc())
                        .limit(min(limit, 500))).all()
    return [{"event_id": e.event_id, "action": e.action, "entity_type": e.entity_type, "entity_id": e.entity_id,
             "result_code": e.result_code, "actor_type": e.actor_type, "actor_id": e.actor_id,
             "state_version": e.state_version, "occurred_at": e.occurred_at.isoformat()} for e in events]


def reconcile(db: Session, actor: ProviderActor) -> dict:
    """Ledger reconciliation: projections must equal the sum of their append-only entries."""
    actor.require("SYSTEM_LEDGER", "POOL_AUDITOR", "POOL_ADMIN", "PROVIDER_ORG_OWNER")
    drift: list[dict[str, object]] = []
    for reserve in db.scalars(select(PoolReserve)).all():
        derived = Decimal(db.scalar(select(func.coalesce(func.sum(SimulatedLedgerEntry.reserve_delta), 0)).where(
            SimulatedLedgerEntry.reserve_id == reserve.reserve_id, SimulatedLedgerEntry.account == "RESERVE")) or 0)
        if derived != reserve.balance:
            drift.append({"reserve_id": reserve.reserve_id, "projected": str(reserve.balance), "ledger": str(derived)})
    for account in db.scalars(select(ClaimantCreditAccount)).all():
        credits = int(db.scalar(select(func.coalesce(func.sum(SimulatedLedgerEntry.credit_delta), 0)).where(
            SimulatedLedgerEntry.claimant_id == account.claimant_id,
            SimulatedLedgerEntry.account == "CLAIMANT_CREDIT")) or 0)
        if credits != account.credit_balance:
            drift.append({"claimant_id": account.claimant_id, "projected": account.credit_balance, "ledger": credits})
    return {"balanced": not drift, "drift": drift}
