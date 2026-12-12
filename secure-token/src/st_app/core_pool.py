"""Core side of the simulated Pool boundary (child 16 §16.6–16.7, §B9; child 13 export tables).

Core never adjudicates claims and the Pool never changes Core: this module only (1) records the
per-project integration and explicit consent, (2) builds a bounded, signed evidence export from
existing Core records, (3) delivers it to the provider over HTTP outside any DB transaction, and
(4) accepts signed status callbacks into an inbox + status-only projection. No function here
writes to task, requirement, evaluation, model_call or token usage tables.
"""
from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .authz import Principal, current_principal, require_project_role
from .core_pool_models import (
    CoreEvidenceExport,
    CoreEvidenceExportItem,
    CorePoolIntegration,
    CoreSigningKey,
    ExportConsent,
    PoolCallbackInbox,
    PoolClaimStatusProjection,
)
from .crypto_primitives import (
    canonical_hash,
    canonical_json,
    decrypt_secret,
    encrypt_secret,
    generate_ed25519,
    new_token,
    sha256_hex,
    sign_detached,
    store_private_key,
    utcnow,
    verify_detached,
)
from .database import get_db
from .identity import IdentityError, audit
from .models import (
    AcceptanceCriterion,
    CriterionEvaluation,
    EvaluationRun,
    FailureCause,
    FailureInvestigation,
    ModelCall,
    ProjectSnapshot,
    RequirementVersion,
    Task,
    TokenUsageSnapshot,
    WorkflowExecution,
)
from .pool.rules import SCHEMA_VERSION

ISSUER = os.getenv("ST_CORE_ISSUER", "st-core-local")
MANIFEST_VERSION = "st-export-manifest/1"
EXPORT_TTL = timedelta(hours=48)
CONSENT_VERSION = "consent-v1"
EVIDENCE_CATEGORIES = ["TASK_OUTCOME", "REQUIREMENT_HASH", "SNAPSHOT_HASHES", "AC_RESULTS", "USAGE",
                       "FAILURE_ATTRIBUTION"]
RETENTION_SCHEDULE = "payload-90d-metadata-365d"
TERMINAL_OUTCOMES = {"FAIL": "FAILED", "PASS": "SUCCEEDED", "INCONCLUSIVE": "FAILED", "NOT_ASSESSED": "FAILED"}
CERTAINTY = {"CONFIRMED": "CERTAIN", "CERTAIN": "CERTAIN", "PROBABLE": "PROBABLE", "LIKELY": "PROBABLE",
             "MIXED": "MIXED", "CONTESTED": "CONTESTED"}
USAGE_STATUS = {"REPORTED": "VERIFIED", "VERIFIED": "VERIFIED", "ZERO": "VERIFIED"}

# (method, url, json body, headers) -> (http status or None, response json or None)
Sender = Callable[[str, str, dict, dict], tuple[int | None, dict | None]]


def http_sender(method: str, url: str, body: dict, headers: dict) -> tuple[int | None, dict | None]:
    import httpx
    try:
        response = httpx.request(method, url, json=body, headers=headers, timeout=15.0)
    except httpx.HTTPError:
        return None, None
    try:
        return response.status_code, response.json()
    except ValueError:
        return response.status_code, None


def _error(status: int, code: str, message: str | None = None) -> IdentityError:
    return IdentityError(status, code, message)


# ------------------------------------------------------------------ Core signing key
def active_signing_key(db: Session) -> CoreSigningKey:
    key = db.scalar(select(CoreSigningKey).where(CoreSigningKey.status == "ACTIVE").order_by(CoreSigningKey.created_at))
    if key is not None:
        return key
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('core_signing_key'))"))
    key = db.scalar(select(CoreSigningKey).where(CoreSigningKey.status == "ACTIVE"))
    if key is None:
        key_id = "core-" + new_token(12).replace("-", "x").replace("_", "y")[:16]
        pem, public = generate_ed25519()
        store_private_key(key_id, pem)  # private half never enters the database
        key = CoreSigningKey(key_id=key_id, public_key=public)
        db.add(key)
        db.flush()
    return key


# ------------------------------------------------------------------ integration + consent
def _integration(db: Session, project_id: str, integration_id: str) -> CorePoolIntegration:
    integration = db.get(CorePoolIntegration, integration_id)
    if integration is None or integration.project_id != project_id:
        raise _error(404, "NOT_FOUND")
    return integration


def enable_integration(db: Session, principal: Principal, project_id: str, body: dict,
                       send: Sender) -> dict:
    if not body.get("simulation_acknowledged"):
        raise _error(422, "SIMULATION_ACK_REQUIRED",
                     "The Pool is an internal simulation: acknowledge that no real money or insurance is involved")
    integration = CorePoolIntegration(
        project_id=project_id, provider_org_id=body["provider_org_id"],
        provider_integration_id=body["provider_integration_id"], provider_name=body["provider_name"],
        provider_base_url=body["provider_base_url"].rstrip("/"), processing_region=body.get("processing_region", "sim-1"),
        client_ref=body["client_ref"], callback_public_keys=[{"key_id": body["callback_key_id"],
                                                              "public_key": body["callback_public_key"]}],
        service_token_encrypted=encrypt_secret(body["service_token"]), simulation_acknowledged=True,
        enabled_by_user_id=principal.user_id, core_owner_confirmed_at=utcnow())
    db.add(integration)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise _error(409, "INTEGRATION_EXISTS")
    audit(db, "pool_integration.enable", "core_pool_integration", integration.integration_id,
          actor_id=principal.user_id, project_id=project_id)
    db.commit()
    status, _ = send("POST", f"{integration.provider_base_url}/api/provider/v1/integrations/"
                             f"{integration.provider_integration_id}/confirm", {},
                     _service_headers(integration, f"confirm-{integration.integration_id}"))
    if status == 200:
        integration.status, integration.provider_confirmed_at = "ACTIVE", utcnow()
        db.commit()
    return integration_view(integration)


def _service_headers(integration: CorePoolIntegration, idempotency_key: str) -> dict:
    token = decrypt_secret(integration.service_token_encrypted or "")
    if not token:
        raise _error(409, "INTEGRATION_CREDENTIAL_UNAVAILABLE")
    return {"Authorization": f"Bearer {token}", "Idempotency-Key": idempotency_key}


def integration_view(integration: CorePoolIntegration) -> dict:
    return {"integration_id": integration.integration_id, "project_id": integration.project_id,
            "provider_name": integration.provider_name, "provider_org_id": integration.provider_org_id,
            "client_ref": integration.client_ref, "status": integration.status,
            "processing_region": integration.processing_region, "simulated": True}


def grant_consent(db: Session, principal: Principal, project_id: str, task_id: str, integration_id: str,
                  capacity: str, *, commit: bool = True) -> dict:
    task = db.get(Task, task_id)
    if task is None or task.project_id != project_id:
        raise _error(404, "NOT_FOUND")
    integration = _integration(db, project_id, integration_id)
    if principal.project_role not in CLAIM_FILERS:
        raise _error(403, "FORBIDDEN", "Only project owners and admins consent to and file insurance claims")
    if capacity not in ("PROJECT_OWNER", "CLAIMANT"):
        raise _error(422, "INVALID_INPUT")
    granted = utcnow()
    record = {"project_id": project_id, "task_id": task_id, "integration_id": integration.integration_id,
              "user_id": principal.user_id, "capacity": capacity, "purpose": "CLAIM_ADJUDICATION",
              "categories": EVIDENCE_CATEGORIES, "retention": RETENTION_SCHEDULE, "version": CONSENT_VERSION,
              "granted_at": granted.isoformat()}
    consent = ExportConsent(project_id=project_id, task_id=task_id, integration_id=integration.integration_id,
                            consenter_user_id=principal.user_id, consenter_capacity=capacity,
                            purpose="CLAIM_ADJUDICATION", evidence_categories=EVIDENCE_CATEGORIES,
                            retention_schedule=RETENTION_SCHEDULE, consent_version=CONSENT_VERSION,
                            consent_hash=canonical_hash(record), granted_at=granted)
    db.add(consent)
    db.flush()
    audit(db, "pool_consent.grant", "export_consent", consent.consent_id, actor_id=principal.user_id,
          project_id=project_id, metadata={"capacity": capacity})
    if commit:
        db.commit()
    return consent_view(consent)


def consent_view(consent: ExportConsent) -> dict:
    return {"consent_id": consent.consent_id, "task_id": consent.task_id, "integration_id": consent.integration_id,
            "capacity": consent.consenter_capacity, "purpose": consent.purpose,
            "evidence_categories": consent.evidence_categories, "retention_schedule": consent.retention_schedule,
            "granted_at": consent.granted_at.isoformat(),
            "withdrawn_at": consent.withdrawn_at.isoformat() if consent.withdrawn_at else None}


def withdraw_consent(db: Session, principal: Principal, project_id: str, consent_id: str, send: Sender) -> dict:
    consent = db.get(ExportConsent, consent_id)
    if consent is None or consent.project_id != project_id:
        raise _error(404, "NOT_FOUND")
    if consent.consenter_user_id != principal.user_id and principal.project_role not in CLAIM_FILERS:
        raise _error(403, "FORBIDDEN")
    consent.withdrawn_at = consent.withdrawn_at or utcnow()
    exports = db.scalars(select(CoreEvidenceExport).where(
        (CoreEvidenceExport.owner_consent_id == consent_id) | (CoreEvidenceExport.claimant_consent_id == consent_id),
        CoreEvidenceExport.revoked_at.is_(None))).all()
    for export in exports:
        export.status, export.revoked_at = "REVOKED", utcnow()
    audit(db, "pool_consent.withdraw", "export_consent", consent_id, actor_id=principal.user_id,
          project_id=project_id)
    db.commit()
    for export in exports:  # provider notified after commit; revocation blocks new processing only
        integration = db.get_one(CorePoolIntegration, export.integration_id)
        send("POST", f"{integration.provider_base_url}/api/provider/v1/exports/{export.export_id}/revoke", {},
             _service_headers(integration, f"revoke-{export.export_id}"))
    return {**consent_view(consent), "revoked_exports": [e.export_id for e in exports]}


def _active_consent(db: Session, task_id: str, integration_id: str, capacity: str, user_id: str | None = None):
    query = select(ExportConsent).where(ExportConsent.task_id == task_id,
                                        ExportConsent.integration_id == integration_id,
                                        ExportConsent.consenter_capacity == capacity,
                                        ExportConsent.withdrawn_at.is_(None))
    if user_id:
        query = query.where(ExportConsent.consenter_user_id == user_id)
    return db.scalar(query.order_by(ExportConsent.granted_at.desc()))


# ------------------------------------------------------------------ bounded export payload
def build_payload(db: Session, task: Task, integration: CorePoolIntegration, *, export_id: str, nonce: str,
                  issued_at, expires_at, owner_consent: ExportConsent | None, claimant_consent: ExportConsent | None,
                  claimant_user_id: str | None = None) -> dict:
    """Hashes, statuses, criteria outcomes and usage counts only — never source, prompts or secrets."""
    execution = db.scalar(select(WorkflowExecution).where(WorkflowExecution.task_id == task.task_id)
                          .order_by(WorkflowExecution.started_at.desc()))
    if execution is None:
        raise _error(409, "TASK_NOT_TERMINAL", "The task never reached execution")
    terminal_status = TERMINAL_OUTCOMES.get(task.final_outcome or "")
    if task.state == "CANCELLED":
        terminal_status = "CANCELLED"
    if terminal_status is None:
        raise _error(409, "TASK_NOT_TERMINAL", "Only terminal tasks can be exported")
    terminal_at = execution.completed_at or task.updated_at
    version = db.get(RequirementVersion, execution.requirement_version_id) if execution.requirement_version_id else None
    newer = False
    if version is not None:
        newest = db.scalar(select(func.max(RequirementVersion.version_no)).where(
            RequirementVersion.requirement_id == version.requirement_id))
        newer = bool(newest and newest > version.version_no)
    pre = db.get(ProjectSnapshot, execution.pre_snapshot_id) if execution.pre_snapshot_id else None
    post = db.scalar(select(ProjectSnapshot).where(ProjectSnapshot.task_id == task.task_id,
                                                   ProjectSnapshot.snapshot_kind == "POST")
                     .order_by(ProjectSnapshot.captured_at.desc()))
    run = db.scalar(select(EvaluationRun).where(EvaluationRun.execution_id == execution.execution_id)
                    .order_by(EvaluationRun.created_at.desc()))
    acceptance = []
    if run is not None:
        rows = db.execute(select(CriterionEvaluation, AcceptanceCriterion).join(
            AcceptanceCriterion, AcceptanceCriterion.criterion_id == CriterionEvaluation.criterion_id).where(
            CriterionEvaluation.evaluation_run_id == run.evaluation_run_id)
            .order_by(AcceptanceCriterion.criterion_code)).all()
        for evaluation, criterion in rows:
            outcome = evaluation.result_status if evaluation.result_status in ("PASS", "FAIL") else "NOT_ASSESSED"
            deterministic = bool((evaluation.evidence_json or {}).get("deterministic"))
            acceptance.append({"criterion_ref": criterion.criterion_code, "criticality": criterion.criticality,
                               "outcome": outcome, "deterministic": deterministic,
                               "evidence_hash": canonical_hash(_jsonable(evaluation.evidence_json))
                               if deterministic else None})
    cause = None
    investigation = db.scalar(select(FailureInvestigation).where(
        FailureInvestigation.execution_id == execution.execution_id).order_by(FailureInvestigation.created_at.desc()))
    if investigation is not None:
        cause = db.scalar(select(FailureCause).where(FailureCause.investigation_id == investigation.investigation_id)
                          .order_by(FailureCause.cause_role.desc(), FailureCause.confidence.desc()))
    linked_calls = set((cause.evidence_json or {}).get("model_call_ids", [])) if cause else set()
    failure_event = f"cause-{cause.cause_id}" if cause else None
    calls = []
    for call in db.scalars(select(ModelCall).where(ModelCall.execution_id == execution.execution_id)
                           .order_by(ModelCall.started_at, ModelCall.model_call_id)).all():
        usage = db.scalar(select(TokenUsageSnapshot).where(TokenUsageSnapshot.model_call_id == call.model_call_id))
        status = USAGE_STATUS.get(usage.usage_status, usage.usage_status) if usage else "MISSING"
        calls.append({
            "call_ref": call.model_call_id, "execution_ref": execution.execution_id, "provider": call.provider_id,
            "model": call.model_id, "model_version": call.model_id, "execution_class": call.execution_class,
            "started_at": call.started_at.isoformat(), "usage_status": status,
            "usage_payload_hash": canonical_hash(_jsonable(call.raw_usage_json)) if call.raw_usage_json else None,
            "token_categories": {"input": usage.input_tokens if usage else None,
                                 "output": usage.output_tokens if usage else None},
            "causally_linked": call.model_call_id in linked_calls,
            "linked_failure_event_ref": failure_event if call.model_call_id in linked_calls else None,
        })
    return {
        "schema_version": SCHEMA_VERSION, "export_id": export_id, "issuer": ISSUER,
        "audience": integration.provider_org_id, "project_ref": integration.project_id, "task_ref": task.task_id,
        "claimant_ref": sha256_hex(f"{integration.integration_id}:{claimant_user_id or task.user_id}"),
        "issued_at": issued_at.isoformat(), "expires_at": expires_at.isoformat(), "nonce": nonce, "simulated": True,
        "consent": {"owner_consent_hash": owner_consent.consent_hash if owner_consent else "(given when you file)",
                    "claimant_consent_hash": claimant_consent.consent_hash if claimant_consent
                    else "(given when you file)", "purpose": "CLAIM_ADJUDICATION",
                    "categories": EVIDENCE_CATEGORIES, "version": CONSENT_VERSION},
        "task": {"terminal_status": terminal_status, "reached_running": True, "terminal_at": terminal_at.isoformat(),
                 "cancelled_by_user": task.state == "CANCELLED", "requirement_modified_after_r2": newer},
        "requirement": {"approved": bool(version and version.approval_state == "APPROVED"),
                        "readiness": version.readiness_state if version else None,
                        "requirement_hash": version.requirement_hash if version else None},
        "snapshots": {"pre": {"hash": pre.snapshot_hash if pre else None, "valid": pre is not None,
                              "defect_attribution": "NONE" if pre else "UNKNOWN"},
                      "post": {"hash": post.snapshot_hash if post else None, "present": post is not None}},
        "acceptance": acceptance,
        "failure": {"category": cause.cause_category if cause else None,
                    "attribution_certainty": CERTAINTY.get(cause.attribution_status, "UNKNOWN") if cause else "UNKNOWN",
                    "causal_event_refs": [failure_event] if failure_event else []},
        "model_calls": calls,
        "flags": {"duplicate_suspected": False},
    }


def _jsonable(value):
    """Canonical JSON forbids floats; hash a string-normalised copy of arbitrary Core JSON."""
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    if isinstance(value, float):
        return repr(value)
    return value


CLAIM_TYPES = {  # failure category family -> claim type shown to the claimant and the reviewer
    "MODEL": "MODEL_FAILURE", "OUTPUT": "MODEL_FAILURE", "TOOL": "TOOL_FAILURE", "TIMEOUT": "TIMEOUT",
    "BUDGET": "BUDGET_EXHAUSTED", "CONTEXT": "CONTEXT_FAILURE", "VERIFICATION": "VERIFICATION_FAILURE",
}


CLAIM_FILERS = ("OWNER", "ADMIN")  # claims are filed on behalf of the project
MANDATORY_CATEGORIES = ("TASK_OUTCOME", "REQUIREMENT_HASH", "SNAPSHOT_HASHES")
OPTIONAL_CATEGORIES = ("AC_RESULTS", "USAGE", "FAILURE_ATTRIBUTION", "USER_FEEDBACK")


@dataclass(frozen=True)
class ClaimOptions:
    """What the filer can change before anything is signed or sent."""
    reason: str = ""
    claim_type: str | None = None
    categories: tuple[str, ...] = OPTIONAL_CATEGORIES
    model_calls: str = "ALL"  # ALL | LINKED (only calls linked to the failure)
    note: str = ""


def apply_claim_options(db: Session, payload: dict, task: Task, options: ClaimOptions, derived_type: str | None) -> dict:
    """Shape the bounded payload to the filer's choices. Mandatory sections always stay; leaving out an optional
    category empties its section (the provider then scores without it)."""
    chosen = set(options.categories) & set(OPTIONAL_CATEGORIES)
    if "AC_RESULTS" not in chosen:
        payload["acceptance"] = []
    if "USAGE" not in chosen:
        payload["model_calls"] = []
    elif options.model_calls == "LINKED":
        payload["model_calls"] = [c for c in payload["model_calls"] if c["causally_linked"]]
    if "FAILURE_ATTRIBUTION" not in chosen:
        payload["failure"] = {"category": None, "attribution_certainty": "UNKNOWN", "causal_event_refs": []}
    feedback: list[dict] = []
    if "USER_FEEDBACK" in chosen:
        from .feedback_models import FeedbackEvent

        feedback = [{"category": f.category, "severity": f.severity, "target_type": f.target_type,
                     "reason_hash": sha256_hex(f.reason)}
                    for f in db.scalars(select(FeedbackEvent).where(FeedbackEvent.task_id == task.task_id)
                                        .order_by(FeedbackEvent.created_at)).all()]
    payload["consent"]["categories"] = [*MANDATORY_CATEGORIES, *sorted(chosen)]
    payload["claim_context"] = {
        "claim_type": options.claim_type or derived_type or "TASK_FAILURE",
        "reason": options.reason.strip()[:1000],
        "note_to_reviewer": options.note.strip()[:1000] or None,
        "model_calls_included": options.model_calls if "USAGE" in chosen else "NONE",
        "user_feedback": feedback,
    }
    return payload


def draft_payload(db: Session, principal: Principal, project_id: str, task_id: str, integration_id: str,
                  options: ClaimOptions) -> dict:
    """Exactly what would be sent, before signing: same builder and same options as create_export."""
    task = db.get(Task, task_id)
    if task is None or task.project_id != project_id:
        raise _error(404, "NOT_FOUND")
    integration = _integration(db, project_id, integration_id)
    issued = utcnow()
    payload = build_payload(db, task, integration, export_id="(assigned when you file)", nonce="(random)",
                            issued_at=issued, expires_at=issued + EXPORT_TTL, owner_consent=None,
                            claimant_consent=None, claimant_user_id=principal.user_id)
    derived = claim_preview(db, principal, project_id, task_id)["failure"]["claim_type"]
    return apply_claim_options(db, payload, task, options, derived)


def claim_preview(db: Session, principal: Principal, project_id: str, task_id: str) -> dict:
    """Everything a claim needs, captured automatically: who claims, which task, its outcome, the failure
    category and the token evidence. The claimant only adds a reason."""
    from .models import UserAccount

    task = db.get(Task, task_id)
    if task is None or task.project_id != project_id:
        raise _error(404, "NOT_FOUND")
    claimant = db.get(UserAccount, principal.user_id)
    task_user = db.get(UserAccount, task.user_id)
    execution = db.scalar(select(WorkflowExecution).where(WorkflowExecution.task_id == task_id)
                          .order_by(WorkflowExecution.started_at.desc()))
    terminal_status = "CANCELLED" if task.state == "CANCELLED" else TERMINAL_OUTCOMES.get(task.final_outcome or "")
    cause = None
    pre_hash = None
    input_tokens = output_tokens = calls = unreported = 0
    if execution is not None:
        investigation = db.scalar(select(FailureInvestigation).where(
            FailureInvestigation.execution_id == execution.execution_id).order_by(FailureInvestigation.created_at.desc()))
        if investigation is not None:
            cause = db.scalar(select(FailureCause).where(FailureCause.investigation_id == investigation.investigation_id)
                              .order_by(FailureCause.cause_role.desc(), FailureCause.confidence.desc()))
        pre = db.get(ProjectSnapshot, execution.pre_snapshot_id) if execution.pre_snapshot_id else None
        pre_hash = pre.snapshot_hash if pre else None
    for call, usage in db.execute(select(ModelCall, TokenUsageSnapshot).outerjoin(
            TokenUsageSnapshot, TokenUsageSnapshot.model_call_id == ModelCall.model_call_id)
            .where(ModelCall.task_id == task_id)).all():
        calls += 1
        if usage is None or usage.input_tokens is None:
            unreported += 1
            continue
        input_tokens += usage.input_tokens or 0
        output_tokens += usage.output_tokens or 0
    category = cause.cause_category if cause else None
    family = (category or "").split("_", 1)[0]
    problems = []
    if execution is None:
        problems.append("The task never reached execution.")
    elif terminal_status is None:
        problems.append("The task has not finished yet; only finished tasks can be claimed.")
    if principal.project_role not in CLAIM_FILERS:
        problems.append("Only project owners and admins can file insurance claims.")
    return {
        "claimant": {"user_id": principal.user_id, "display_name": claimant.display_name if claimant else None,
                     "email": claimant.email if claimant else None, "role": principal.project_role},
        "task_user": {"user_id": task.user_id, "display_name": task_user.display_name if task_user else None},
        "task": {"task_id": task.task_id, "request": task.raw_request[:300], "state": task.state,
                 "terminal_status": terminal_status, "kind": getattr(task, "task_kind", None)},
        "project_id": project_id,
        "execution_id": execution.execution_id if execution else None,
        "failure": {"category": category, "claim_type": CLAIM_TYPES.get(family, "TASK_FAILURE" if category else None),
                    "attribution": cause.attribution_status if cause else None},
        "usage": {"model_calls": calls, "input_tokens": input_tokens, "output_tokens": output_tokens,
                  "calls_without_reported_usage": unreported},
        "snapshot_hash": pre_hash,
        "eligible": not problems, "problems": problems,
        "claim_types": sorted(set(CLAIM_TYPES.values()) | {"TASK_FAILURE"}),
        "categories": {"mandatory": list(MANDATORY_CATEGORIES), "optional": list(OPTIONAL_CATEGORIES)},
    }


def create_export(db: Session, principal: Principal, project_id: str, task_id: str, integration_id: str,
                  reason: str | None = None, options: ClaimOptions | None = None) -> dict:
    task = db.get(Task, task_id)
    if task is None or task.project_id != project_id:
        raise _error(404, "NOT_FOUND")
    if principal.project_role not in CLAIM_FILERS:
        raise _error(403, "FORBIDDEN", "Only project owners and admins can file insurance claims")
    options = options or ClaimOptions(reason=reason or "")
    if not options.reason.strip():
        raise _error(422, "REASON_REQUIRED", "Say why you are claiming")
    integration = _integration(db, project_id, integration_id)
    if integration.status != "ACTIVE":
        raise _error(409, "INTEGRATION_INACTIVE")
    # Filing is the consent: the filer confirmed the shown payload, purpose and retention for the project.
    for capacity in ("PROJECT_OWNER", "CLAIMANT"):
        if _active_consent(db, task_id, integration_id, capacity, principal.user_id) is None:
            grant_consent(db, principal, project_id, task_id, integration_id, capacity, commit=False)
    owner_consent = _active_consent(db, task_id, integration_id, "PROJECT_OWNER", principal.user_id)
    claimant_consent = _active_consent(db, task_id, integration_id, "CLAIMANT", principal.user_id)
    assert owner_consent is not None and claimant_consent is not None
    key = active_signing_key(db)
    issued = utcnow()
    expires = issued + EXPORT_TTL
    from .models import uuid_string
    export_id, nonce = uuid_string(), new_token(24)
    payload = build_payload(db, task, integration, export_id=export_id, nonce=nonce, issued_at=issued,
                            expires_at=expires, owner_consent=owner_consent, claimant_consent=claimant_consent,
                            claimant_user_id=principal.user_id)
    derived = claim_preview(db, principal, project_id, task_id)["failure"]["claim_type"]
    payload = apply_claim_options(db, payload, task, options, derived)
    claim_token = "ct_" + new_token()
    binding = sha256_hex(claim_token)
    manifest = {"version": MANIFEST_VERSION, "alg": "Ed25519", "key_id": key.key_id, "issuer": ISSUER,
                "audience": integration.provider_org_id, "export_id": export_id, "nonce": nonce,
                "issued_at": payload["issued_at"], "expires_at": payload["expires_at"],
                "schema_version": SCHEMA_VERSION, "payload_hash": canonical_hash(payload),
                "claimant_binding_hash": binding}
    signature = sign_detached(key.key_id, canonical_json(manifest))
    export = CoreEvidenceExport(
        export_id=export_id, project_id=project_id, task_id=task_id, claimant_user_id=principal.user_id,
        integration_id=integration_id, schema_version=SCHEMA_VERSION, issuer=ISSUER,
        audience=integration.provider_org_id, nonce=nonce, issued_at=issued, expires_at=expires, key_id=key.key_id,
        payload_json={"manifest": manifest, "payload": payload}, payload_hash=manifest["payload_hash"],
        signature=signature, claimant_binding_hash=binding, owner_consent_id=owner_consent.consent_id,
        claimant_consent_id=claimant_consent.consent_id, claim_context=payload["claim_context"])
    db.add(export)
    db.flush()
    items = [("TASK_OUTCOME", task_id, None), ("REQUIREMENT_HASH", task_id, payload["requirement"]["requirement_hash"]),
             ("SNAPSHOT_HASHES", task_id, payload["snapshots"]["pre"]["hash"])]
    items += [("AC_RESULT", ac["criterion_ref"], ac["evidence_hash"]) for ac in payload["acceptance"]]
    items += [("USAGE", call["call_ref"], call["usage_payload_hash"]) for call in payload["model_calls"]]
    for ordinal, (kind, ref, digest) in enumerate(items, start=1):
        db.add(CoreEvidenceExportItem(export_id=export_id, ordinal=ordinal, evidence_type=kind, evidence_ref=ref[:128],
                                      evidence_hash=digest, permitted_purpose="CLAIM_ADJUDICATION",
                                      redaction_status="BOUNDED"))
    audit(db, "pool_export.create", "core_evidence_export", export_id, actor_id=principal.user_id,
          project_id=project_id, metadata={"payload_hash": manifest["payload_hash"], "task_id": task_id,
                                           "claimant_user_id": principal.user_id,
                                           "claim_type": payload["claim_context"]["claim_type"],
                                           "categories": payload["consent"]["categories"],
                                           "reason": payload["claim_context"]["reason"]})
    db.commit()
    return {"export_id": export_id, "status": export.status, "payload_hash": manifest["payload_hash"],
            "expires_at": payload["expires_at"], "claim_token": claim_token, "provider_org_id": integration.provider_org_id,
            "simulated": True}


def deliver_export(db: Session, principal: Principal, project_id: str, export_id: str, send: Sender) -> dict:
    export = db.get(CoreEvidenceExport, export_id)
    if export is None or export.project_id != project_id or export.claimant_user_id != principal.user_id:
        raise _error(404, "NOT_FOUND")
    if export.status not in ("SIGNED", "DELIVERED"):
        raise _error(409, "EXPORT_NOT_DELIVERABLE")
    integration = db.get_one(CorePoolIntegration, export.integration_id)
    envelope = {"manifest": export.payload_json["manifest"], "payload": export.payload_json["payload"],
                "signature": export.signature}
    db.commit()  # no transaction is held across the network call
    status, body = send("POST", f"{integration.provider_base_url}/api/provider/v1/exports/verify", envelope,
                        _service_headers(integration, f"export-{export_id}"))
    if status == 200:
        export.status, export.delivered_at, export.delivery_error = "DELIVERED", utcnow(), None
    else:
        export.delivery_error = (body or {}).get("code") or ("NETWORK_ERROR" if status is None else f"HTTP_{status}")
    db.commit()
    return {"export_id": export_id, "status": export.status, "delivery_error": export.delivery_error}


# ------------------------------------------------------------------ callbacks (§B9)
def receive_callback(db: Session, body: dict) -> dict:
    payload = body.get("payload") or {}
    integration = db.scalar(select(CorePoolIntegration).where(
        CorePoolIntegration.provider_integration_id == str(payload.get("integration_id")),
        CorePoolIntegration.provider_org_id == str(payload.get("provider_org_id"))))
    keys = {k["key_id"]: k["public_key"] for k in (integration.callback_public_keys if integration else [])}
    public = keys.get(str(body.get("key_id")))
    try:
        message = canonical_json(payload)
    except (TypeError, ValueError):
        message = b""
    if integration is None or public is None or body.get("alg") != "Ed25519" or \
            not verify_detached(public, message, str(body.get("signature", ""))):
        raise _error(401, "CALLBACK_SIGNATURE_INVALID")
    if integration.status != "ACTIVE":
        raise _error(409, "INTEGRATION_INACTIVE")
    try:  # signed but malformed: refuse clearly instead of failing on a missing field
        event_id = str(payload["event_id"])[:64]
        int(payload["state_version"])
        str(payload["claim_id"])
        str(payload["status"])
        for amount in ("credit_quantity", "settled_credits", "reserve_balance"):
            if payload.get(amount) is not None:
                Decimal(str(payload[amount]))
    except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
        raise _error(422, "CALLBACK_PAYLOAD_INVALID") from exc
    if db.get(PoolCallbackInbox, event_id) is not None:
        return {"event_id": event_id, "result": "DUPLICATE"}  # idempotent: acknowledged, not re-applied
    projection = db.get(PoolClaimStatusProjection, payload["claim_id"])
    stale = projection is not None and projection.state_version >= int(payload["state_version"])
    db.add(PoolCallbackInbox(event_id=event_id, integration_id=integration.integration_id,
                             claim_ref=payload["claim_id"], state_version=int(payload["state_version"]),
                             status=str(payload["status"])[:32], outcome="STALE_IGNORED" if stale else "APPLIED"))
    if not stale:
        if projection is None:
            projection = PoolClaimStatusProjection(claim_ref=payload["claim_id"], integration_id=integration.integration_id)
            db.add(projection)
        projection.export_id = payload.get("export_id")
        projection.status = str(payload["status"])[:32]
        projection.state_version = int(payload["state_version"])
        projection.decision_ref = payload.get("decision_id")
        for field_name in ("credit_quantity", "settled_credits"):
            if payload.get(field_name) is not None:
                setattr(projection, field_name, Decimal(str(payload[field_name])))
        projection.currency = payload.get("currency") or projection.currency
        projection.reason_code = (payload.get("reason_code") or projection.reason_code or None)
        projection.updated_at = utcnow()
    if payload.get("reserve_balance") is not None:  # newest signed report wins
        integration.reported_reserve_balance = Decimal(str(payload["reserve_balance"]))
        integration.reported_reserve_currency = str(payload.get("reserve_currency") or "")[:16] or None
        integration.reported_reserve_at = utcnow()
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"event_id": event_id, "result": "DUPLICATE"}
    return {"event_id": event_id, "result": "STALE_IGNORED" if stale else "APPLIED"}


def _amount(value: Decimal | None) -> str | None:
    """Credits are whole numbers; show them without trailing zeros (48000, not 48000.0000)."""
    if value is None:
        return None
    return str(int(value)) if value == value.to_integral_value() else format(value.normalize(), "f")


def _claim_row(p: PoolClaimStatusProjection, e: CoreEvidenceExport) -> dict:
    context = e.claim_context or {}
    return {"claim_ref": p.claim_ref, "export_id": p.export_id, "task_id": e.task_id, "status": p.status,
            "state_version": p.state_version, "updated_at": p.updated_at.isoformat(),
            "claim_type": context.get("claim_type"), "reason": context.get("reason"),
            "filed_by": e.claimant_user_id, "filed_at": e.issued_at.isoformat(),
            "credit_quantity": _amount(p.credit_quantity), "settled_credits": _amount(p.settled_credits),
            "currency": p.currency, "reason_code": p.reason_code, "simulated": True}


def _claims_query(project_id: str, principal: Principal):
    query = select(PoolClaimStatusProjection, CoreEvidenceExport).join(
        CoreEvidenceExport, CoreEvidenceExport.export_id == PoolClaimStatusProjection.export_id).where(
        CoreEvidenceExport.project_id == project_id)
    if principal.project_role not in CLAIM_FILERS:  # members and viewers: claims about their own tasks
        query = query.join(Task, Task.task_id == CoreEvidenceExport.task_id).where(Task.user_id == principal.user_id)
    return query


def project_claims(db: Session, project_id: str, principal: Principal) -> list[dict]:
    rows = db.execute(_claims_query(project_id, principal).order_by(PoolClaimStatusProjection.updated_at.desc()))
    return [_claim_row(p, e) for p, e in rows.all()]


def project_claim_detail(db: Session, project_id: str, claim_ref: str, principal: Principal) -> dict:
    """One claim as Core sees it: what was sent (the signed payload), the status history and the amounts."""
    row = db.execute(_claims_query(project_id, principal).where(
        PoolClaimStatusProjection.claim_ref == claim_ref)).first()
    if row is None:
        raise _error(404, "NOT_FOUND")
    projection, export = row
    history = db.scalars(select(PoolCallbackInbox).where(PoolCallbackInbox.claim_ref == claim_ref)
                         .order_by(PoolCallbackInbox.received_at)).all()
    return {**_claim_row(projection, export),
            "sent_payload": export.payload_json.get("payload"), "payload_hash": export.payload_hash,
            "export_status": export.status, "expires_at": export.expires_at.isoformat(),
            "history": [{"status": h.status, "state_version": h.state_version, "outcome": h.outcome,
                         "received_at": h.received_at.isoformat()} for h in history]}


# ------------------------------------------------------------------ routes
router = APIRouter(tags=["pool-core-bridge"])
SENDER: dict[str, Sender] = {"send": http_sender}  # replaced in tests by an in-process transport


def _send() -> Sender:
    return SENDER["send"]


class IntegrationIn(BaseModel):
    provider_org_id: str
    provider_integration_id: str
    provider_name: str = Field(max_length=255)
    provider_base_url: str
    client_ref: str
    callback_key_id: str
    callback_public_key: str
    service_token: str
    processing_region: str = "sim-1"
    simulation_acknowledged: bool = False


class ConsentIn(BaseModel):
    integration_id: str
    capacity: str


class ExportIn(BaseModel):
    integration_id: str
    reason: str | None = Field(default=None, max_length=1000)
    claim_type: str | None = Field(default=None, max_length=32)
    categories: list[str] = Field(default_factory=lambda: list(OPTIONAL_CATEGORIES))
    model_calls: str = Field(default="ALL", pattern="^(ALL|LINKED)$")
    note: str | None = Field(default=None, max_length=1000)

    def options(self) -> ClaimOptions:
        return ClaimOptions(reason=self.reason or "", claim_type=self.claim_type,
                            categories=tuple(c for c in self.categories if c in OPTIONAL_CATEGORIES),
                            model_calls=self.model_calls, note=self.note or "")


@router.get("/api/v1/pool/core-signing-key")
def signing_key(principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    key = active_signing_key(db)
    db.commit()
    return {"key_id": key.key_id, "alg": key.algorithm, "public_key": key.public_key, "issuer": ISSUER}


@router.post("/api/v1/projects/{project_id}/pool-integrations")
def enable(project_id: str, payload: IntegrationIn, principal: Principal = Depends(require_project_role("OWNER")),
           db: Session = Depends(get_db)):
    return enable_integration(db, principal, project_id, payload.model_dump(), _send())


@router.get("/api/v1/projects/{project_id}/pool-integrations")
def integrations(project_id: str, principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "MEMBER")),
                 db: Session = Depends(get_db)):
    rows = db.scalars(select(CorePoolIntegration).where(CorePoolIntegration.project_id == project_id)).all()
    return [integration_view(row) for row in rows]


@router.post("/api/v1/projects/{project_id}/tasks/{task_id}/pool-consents")
def consent(project_id: str, task_id: str, payload: ConsentIn,
            principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "MEMBER")),
            db: Session = Depends(get_db)):
    return grant_consent(db, principal, project_id, task_id, payload.integration_id, payload.capacity)


@router.get("/api/v1/projects/{project_id}/tasks/{task_id}/pool-consents")
def consents(project_id: str, task_id: str,
             principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "MEMBER")),
             db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if task is None or task.project_id != project_id:
        raise _error(404, "NOT_FOUND")
    rows = db.scalars(select(ExportConsent).where(ExportConsent.task_id == task_id)
                      .order_by(ExportConsent.granted_at)).all()
    return [consent_view(row) for row in rows]


@router.post("/api/v1/projects/{project_id}/pool-consents/{consent_id}/withdraw")
def withdraw(project_id: str, consent_id: str,
             principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "MEMBER")),
             db: Session = Depends(get_db)):
    return withdraw_consent(db, principal, project_id, consent_id, _send())


@router.post("/api/v1/projects/{project_id}/tasks/{task_id}/pool-exports")
def export(project_id: str, task_id: str, payload: ExportIn,
           principal: Principal = Depends(require_project_role(*CLAIM_FILERS)),
           db: Session = Depends(get_db)):
    created = create_export(db, principal, project_id, task_id, payload.integration_id, options=payload.options())
    delivered = deliver_export(db, principal, project_id, created["export_id"], _send())
    return {**created, "status": delivered["status"], "delivery_error": delivered["delivery_error"]}


@router.get("/api/v1/projects/{project_id}/tasks/{task_id}/pool-claim-preview")
def preview(project_id: str, task_id: str,
            principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")),
            db: Session = Depends(get_db)):
    return claim_preview(db, principal, project_id, task_id)


@router.post("/api/v1/projects/{project_id}/tasks/{task_id}/pool-claim-draft")
def draft(project_id: str, task_id: str, payload: ExportIn,
          principal: Principal = Depends(require_project_role(*CLAIM_FILERS)), db: Session = Depends(get_db)):
    """The exact payload that filing with these options would sign and send (nothing is stored)."""
    body = draft_payload(db, principal, project_id, task_id, payload.integration_id, payload.options())
    db.rollback()
    return body


@router.get("/api/v1/projects/{project_id}/pool-claims/{claim_ref}")
def claim_detail(project_id: str, claim_ref: str,
                 principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")),
                 db: Session = Depends(get_db)):
    return project_claim_detail(db, project_id, claim_ref, principal)


@router.get("/api/v1/projects/{project_id}/pool-claims")
def claims(project_id: str, principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")),
           db: Session = Depends(get_db)):
    return project_claims(db, project_id, principal)


@router.get("/api/v1/projects/{project_id}/pool-balance")
def pool_balance(project_id: str, principal: Principal = Depends(require_project_role("OWNER", "ADMIN")),
                 db: Session = Depends(get_db)):
    """The project's insurance position: what was claimed, approved, settled and is still pending, plus the pool
    balance the provider last reported in a signed callback. Owners and admins only (they file claims)."""
    rows = db.scalars(select(PoolClaimStatusProjection).join(
        CorePoolIntegration, CorePoolIntegration.integration_id == PoolClaimStatusProjection.integration_id)
        .where(CorePoolIntegration.project_id == project_id)).all()
    settled_states = {"SETTLED", "PAID"}
    approved_states = {"AUTO_APPROVED", "MANUALLY_APPROVED", "APPROVED", "PARTIALLY_APPROVED", *settled_states}
    closed_states = {"REJECTED", "WITHDRAWN", "EXPIRED", "CANCELLED", *settled_states}

    def total(items, field) -> str:
        return str(sum((getattr(r, field) or Decimal(0) for r in items), Decimal(0)))

    integration = db.scalar(select(CorePoolIntegration).where(CorePoolIntegration.project_id == project_id)
                            .order_by(CorePoolIntegration.created_at.desc()).limit(1))
    currencies = sorted({r.currency for r in rows if r.currency})
    return {
        "claims": len(rows),
        "pending": sum(1 for r in rows if r.status not in closed_states),
        "rejected": sum(1 for r in rows if r.status == "REJECTED"),
        "requested_credits": total(rows, "credit_quantity"),
        "approved_credits": total([r for r in rows if r.status in approved_states], "credit_quantity"),
        "settled_credits": total(rows, "settled_credits"),
        "currency": currencies[0] if len(currencies) == 1 else (", ".join(currencies) or None),
        "pool_balance": str(integration.reported_reserve_balance)
        if integration is not None and integration.reported_reserve_balance is not None else None,
        "pool_currency": integration.reported_reserve_currency if integration is not None else None,
        "pool_balance_reported_at": integration.reported_reserve_at if integration is not None else None,
        "provider": integration.provider_name if integration is not None else None,
        "integration_status": integration.status if integration is not None else None,
        "simulated": True,
    }


@router.post("/core/v1/pool-callbacks/claim-status")
async def callback(request: Request, db: Session = Depends(get_db)):
    """Authenticated by the provider's Ed25519 callback signature, not by a Core session."""
    try:
        body = await request.json()
    except ValueError:
        body = {}
    from starlette.concurrency import run_in_threadpool

    # receive_callback does blocking database work; keep it off the event loop
    return await run_in_threadpool(receive_callback, db, body if isinstance(body, dict) else {})


def connect_demo_provider(db: Session, principal: Principal, project_id: str, send: Sender) -> dict:
    """Development only: wire this project to the simulated provider that runs inside this API, in one step.

    Does what an operator does by hand: register the integration on the provider side (as its owner), confirm it
    with the provider's integration service, enable it in Core and open a funded reserve cycle for the project."""
    from .deployment import is_production
    from .pool import service as pool_service
    from .pool.auth import ProviderActor, active_roles, create_user
    from .pool.db import system_scope, tenant_scope
    from .pool.models import ProviderOrganization, ProviderRoleGrant

    if is_production():
        raise _error(404, "NOT_FOUND")
    existing = db.scalar(select(CorePoolIntegration).where(CorePoolIntegration.project_id == project_id,
                                                            CorePoolIntegration.status == "ACTIVE"))
    if existing is not None:
        return integration_view(existing)
    wanted = os.getenv("ST_DEMO_PROVIDER_ORG", "")
    with system_scope() as pdb:
        orgs = pdb.scalars(select(ProviderOrganization).where(ProviderOrganization.status == "ACTIVE")
                           .order_by(ProviderOrganization.name)).all()
    org = next((o for o in orgs if wanted and wanted in (o.provider_org_id, o.name)), None) or \
        next((o for o in orgs if "demo" in o.name.lower()), None) or (orgs[0] if orgs else None)
    if org is None:
        raise _error(409, "NO_DEMO_PROVIDER", "No simulated provider exists yet: run scripts/start.ps1 -Seed first")
    org_id = org.provider_org_id
    with tenant_scope(org_id) as pdb:
        grant = pdb.scalar(select(ProviderRoleGrant).where(ProviderRoleGrant.role == "PROVIDER_ORG_OWNER",
                                                           ProviderRoleGrant.revoked_at.is_(None))
                           .order_by(ProviderRoleGrant.valid_from))
        if grant is None:
            raise _error(409, "NO_DEMO_PROVIDER", "The simulated provider has no owner")
        owner = ProviderActor(org_id, grant.provider_user_id, "HUMAN", active_roles(pdb, org_id, grant.provider_user_id))
    tag = new_token(6).lower().replace("-", "x").replace("_", "y")
    services: dict[str, tuple[ProviderActor, str]] = {}
    for name, role in (("integration", "INTEGRATION_SERVICE"), ("ledger", "SYSTEM_LEDGER")):
        with tenant_scope(org_id) as pdb:
            created = create_user(pdb, owner, f"{name}-{tag}@service.demo.securetoken.local",
                                  f"Demo {name} service", [role], password=None)
        services[name] = (ProviderActor(org_id, created["provider_user_id"], "SERVICE", {role}),
                          created["service_token"])
    key = active_signing_key(db)
    db.commit()
    client_ref = f"demo-{project_id[:8]}-{tag}"
    base = os.getenv("ST_PUBLIC_API_URL", "http://127.0.0.1:8000").rstrip("/")
    with tenant_scope(org_id) as pdb:
        registered = pool_service.register_integration(
            pdb, owner, core_issuer=ISSUER, client_ref=client_ref, allowed_project_refs=[project_id],
            callback_url=f"{base}/core/v1/pool-callbacks/claim-status", core_key_id=key.key_id,
            core_public_key=key.public_key)
    with tenant_scope(org_id) as pdb:  # the provider's half of the two-sided confirmation
        pool_service.confirm_integration(pdb, services["integration"][0], registered["integration_id"])
    now = utcnow()
    with tenant_scope(org_id) as pdb:
        pool_service.open_reserve_cycle(pdb, services["ledger"][0], client_ref=client_ref, currency="SIMCUR",
                                        monthly_limit=Decimal(5000), funding=Decimal(5000),
                                        cycle_start=now - timedelta(days=1), cycle_end=now + timedelta(days=29))
    for row in db.scalars(select(CorePoolIntegration).where(CorePoolIntegration.project_id == project_id)):
        db.delete(row)  # a half-connected earlier attempt is replaced
    db.flush()
    view = enable_integration(db, principal, project_id, {
        "provider_org_id": org_id, "provider_integration_id": registered["integration_id"],
        "provider_name": org.name, "provider_base_url": base, "client_ref": client_ref,
        "callback_key_id": registered["callback_key_id"], "callback_public_key": registered["callback_public_key"],
        "service_token": services["integration"][1], "simulation_acknowledged": True}, send)
    current = db.get(CorePoolIntegration, view["integration_id"])
    if current is not None and current.status != "ACTIVE":  # both sides are confirmed in-process already
        current.status, current.provider_confirmed_at = "ACTIVE", utcnow()
        db.commit()
        view = integration_view(current)
    return view


@router.post("/api/v1/projects/{project_id}/pool-integrations/demo")
def connect_demo(project_id: str, principal: Principal = Depends(require_project_role("OWNER")),
                 db: Session = Depends(get_db)):
    return connect_demo_provider(db, principal, project_id, _send())
