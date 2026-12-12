"""Provider API — /api/provider/v1 (child 16 §D). Provider audience only.

Authentication: provider session cookie (+ CSRF header on unsafe methods) or a service bearer
token. Core sessions are a different cookie and are never accepted here. Every mutation requires
an Idempotency-Key; state-changing calls also take the expected state_version.
"""
from __future__ import annotations

import os
from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel, Field

from ..rate_limit import RateLimited, SharedRateLimiter
from . import auth, service
from .auth import PoolError, ProviderActor
from .db import tenant_scope

router = APIRouter(prefix="/api/provider/v1", tags=["pool-provider"])
SESSION_COOKIE = "st_provider_session"
CSRF_COOKIE = "st_provider_csrf"
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}

# ------------------------------------------------------------------ rate limits (§E, configurable)
RATE_LIMITS = {
    "claims": int(os.getenv("ST_POOL_RATE_CLAIMS", "10")),
    "appeals": int(os.getenv("ST_POOL_RATE_APPEALS", "5")),
    "decisions": int(os.getenv("ST_POOL_RATE_DECISIONS", "30")),
    "exports": int(os.getenv("ST_POOL_RATE_EXPORTS", "30")),
}


# Shared through PostgreSQL so the limit holds across every API instance (not per process).
limiter = SharedRateLimiter()


def limit(bucket: str, key: str) -> None:
    try:
        limiter.check(f"pool:{bucket}", key, RATE_LIMITS[bucket])
    except RateLimited as exc:
        raise PoolError(429, "RATE_LIMITED", "Too many requests",
                        headers={"Retry-After": str(exc.retry_after)}) from exc


# ------------------------------------------------------------------ authentication
def provider_actor(request: Request) -> ProviderActor:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        actor = auth.resolve_service_token(header[7:].strip())
        if actor is None:
            raise PoolError(401, "AUTHENTICATION_REQUIRED")
        return actor
    actor = auth.resolve_session(request.cookies.get(SESSION_COOKIE), request.headers.get("x-csrf-token"),
                                 require_csrf=request.method in UNSAFE)
    if actor is None:
        raise PoolError(401, "AUTHENTICATION_REQUIRED")
    return actor


def tenant_db(actor: ProviderActor = Depends(provider_actor)):
    with tenant_scope(actor.provider_org_id) as db:
        yield db


def idem(key: str | None = Header(default=None, alias="Idempotency-Key")) -> str:
    if not key:
        raise PoolError(400, "IDEMPOTENCY_KEY_REQUIRED", "Idempotency-Key header is required")
    return key


def _once(db, actor: ProviderActor, key: str, operation: str, request: dict, run):
    return service.idempotent(db, actor, key, operation, request, run)


# ------------------------------------------------------------------ request bodies
class LoginIn(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=256)


class UserIn(BaseModel):
    email: str = Field(max_length=320)
    display_name: str = Field(min_length=1, max_length=255)
    roles: list[str]
    password: str | None = Field(default=None, max_length=256)


class RoleIn(BaseModel):
    role: str


class IntegrationIn(BaseModel):
    core_issuer: str
    client_ref: str
    allowed_project_refs: list[str]
    callback_url: str | None = None
    core_key_id: str
    core_public_key: str
    processing_region: str = "sim-1"


class EnvelopeIn(BaseModel):
    manifest: dict
    payload: dict
    signature: str


class ClaimIn(BaseModel):
    export_id: str
    claim_token: str


class AssignIn(BaseModel):
    reviewer_id: str
    appeal_id: str | None = None


class InfoRequestIn(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)
    categories: list[str]
    expected_state_version: int


class InfoResponseIn(BaseModel):
    statement: str = Field(min_length=1, max_length=4000)
    expected_state_version: int


class DecisionIn(BaseModel):
    outcome: str
    rationale: str = Field(min_length=1, max_length=4000)
    evidence_refs: list[str]
    expected_state_version: int
    excluded_call_refs: list[str] = []


class VersionIn(BaseModel):
    expected_state_version: int


class AppealIn(BaseModel):
    grounds: str = Field(min_length=1, max_length=4000)


class AppealVoteIn(BaseModel):
    outcome: str
    rationale: str = Field(min_length=1, max_length=4000)
    expected_state_version: int
    excluded_call_refs: list[str] = []


class PolicyIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    config: dict


class ReserveIn(BaseModel):
    client_ref: str
    currency: str
    monthly_limit: Decimal
    funding: Decimal
    cycle_start: datetime
    cycle_end: datetime


class ReplenishIn(BaseModel):
    amount: Decimal


# ------------------------------------------------------------------ auth routes
@router.post("/auth/login")
def login(payload: LoginIn, response: Response):
    issued = auth.login(payload.email, payload.password)
    secure = os.getenv("ST_COOKIE_SECURE", "false").lower() == "true"
    response.set_cookie(SESSION_COOKIE, issued.token, httponly=True, samesite="strict", secure=secure,
                        path="/api/provider/v1")
    response.set_cookie(CSRF_COOKIE, issued.csrf_token, httponly=False, samesite="strict", secure=secure,
                        path="/")
    return {"provider_org_id": issued.actor.provider_org_id, "provider_user_id": issued.actor.user_id,
            "roles": sorted(issued.actor.roles), "csrf_token": issued.csrf_token, "simulated": True}


@router.post("/auth/logout")
def logout(response: Response, actor: ProviderActor = Depends(provider_actor)):
    if actor.session_id:
        auth.logout(actor)
    response.delete_cookie(SESSION_COOKIE, path="/api/provider/v1")
    response.delete_cookie(CSRF_COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(actor: ProviderActor = Depends(provider_actor)):
    return {"provider_org_id": actor.provider_org_id, "provider_user_id": actor.user_id, "kind": actor.kind,
            "roles": sorted(actor.roles), "simulated": True}


# ------------------------------------------------------------------ administration
@router.post("/users")
def create_user(payload: UserIn, key: str = Depends(idem), actor: ProviderActor = Depends(provider_actor),
                db=Depends(tenant_db)):
    request = payload.model_dump(exclude={"password"})
    return _once(db, actor, key, "user.create", request,
                 lambda: auth.create_user(db, actor, payload.email, payload.display_name, payload.roles,
                                          payload.password))


@router.post("/users/{user_id}/roles")
def grant_role(user_id: str, payload: RoleIn, key: str = Depends(idem),
               actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    def run():
        auth.grant_role(db, actor, user_id, payload.role)
        return {"provider_user_id": user_id, "granted": payload.role}
    return _once(db, actor, key, "role.grant", {"user_id": user_id, "role": payload.role}, run)


@router.delete("/users/{user_id}/roles/{role}")
def revoke_role(user_id: str, role: str, key: str = Depends(idem), actor: ProviderActor = Depends(provider_actor),
                db=Depends(tenant_db)):
    def run():
        auth.revoke_role(db, actor, user_id, role)
        return {"provider_user_id": user_id, "revoked": role}
    return _once(db, actor, key, "role.revoke", {"user_id": user_id, "role": role}, run)


@router.post("/integrations")
def register_integration(payload: IntegrationIn, key: str = Depends(idem),
                         actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    return _once(db, actor, key, "integration.register", payload.model_dump(),
                 lambda: service.register_integration(db, actor, **payload.model_dump()))


@router.post("/integrations/{integration_id}/confirm")
def confirm_integration(integration_id: str, key: str = Depends(idem), actor: ProviderActor = Depends(provider_actor),
                        db=Depends(tenant_db)):
    return _once(db, actor, key, "integration.confirm", {"id": integration_id},
                 lambda: service.confirm_integration(db, actor, integration_id))


@router.post("/integrations/{integration_id}/revoke")
def revoke_integration(integration_id: str, key: str = Depends(idem), actor: ProviderActor = Depends(provider_actor),
                       db=Depends(tenant_db)):
    return _once(db, actor, key, "integration.revoke", {"id": integration_id},
                 lambda: service.revoke_integration(db, actor, integration_id))


# ------------------------------------------------------------------ exports
@router.post("/exports/verify")
def verify_export(payload: EnvelopeIn, key: str = Depends(idem), actor: ProviderActor = Depends(provider_actor),
                  db=Depends(tenant_db)):
    limit("exports", actor.user_id)
    return _once(db, actor, key, "export.verify", {"export_id": payload.manifest.get("export_id"),
                                                   "signature": payload.signature},
                 lambda: service.verify_export(db, actor, payload.model_dump()))


@router.post("/exports/{export_id}/revoke")
def revoke_export(export_id: str, key: str = Depends(idem), actor: ProviderActor = Depends(provider_actor),
                  db=Depends(tenant_db)):
    return _once(db, actor, key, "export.revoke", {"export_id": export_id},
                 lambda: service.revoke_export(db, actor, export_id))


# ------------------------------------------------------------------ claims
@router.post("/claims")
def submit_claim(payload: ClaimIn, key: str = Depends(idem), actor: ProviderActor = Depends(provider_actor),
                 db=Depends(tenant_db)):
    limit("claims", actor.user_id)
    return service.submit_claim(db, actor, export_id=payload.export_id, claim_token=payload.claim_token,
                                idempotency_key=key)


@router.get("/claims")
def list_claims(status: str | None = None, actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    return service.list_claims(db, actor, status)


@router.post("/claims/take-next")
def take_next(key: str = Depends(idem), actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    return _once(db, actor, key, "claim.take", {}, lambda: service.take_next_claim(db, actor))


@router.get("/review-queue")
def review_queue(actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    return service.review_queue_size(db, actor)


class EscalateIn(BaseModel):
    reason: str = Field(min_length=3, max_length=2000)
    expected_state_version: int


class NoteIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    flag: bool = False


@router.post("/claims/{claim_id}/escalate")
def escalate(claim_id: str, payload: EscalateIn, key: str = Depends(idem),
             actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    return _once(db, actor, key, "claim.escalate", {"claim_id": claim_id, **payload.model_dump()},
                 lambda: service.escalate_claim(db, actor, claim_id, reason=payload.reason,
                                                expected_version=payload.expected_state_version))


@router.post("/claims/{claim_id}/notes")
def add_note(claim_id: str, payload: NoteIn, key: str = Depends(idem), actor: ProviderActor = Depends(provider_actor),
             db=Depends(tenant_db)):
    return _once(db, actor, key, "claim.note", {"claim_id": claim_id, **payload.model_dump()},
                 lambda: service.add_claim_note(db, actor, claim_id, text=payload.text, flag=payload.flag))


@router.get("/claims/{claim_id}")
def get_claim(claim_id: str, actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    return service.get_claim(db, actor, claim_id)


@router.post("/claims/{claim_id}/assign")
def assign(claim_id: str, payload: AssignIn, key: str = Depends(idem), actor: ProviderActor = Depends(provider_actor),
           db=Depends(tenant_db)):
    return _once(db, actor, key, "claim.assign", {"claim_id": claim_id, **payload.model_dump()},
                 lambda: service.assign_reviewer(db, actor, claim_id, payload.reviewer_id, payload.appeal_id))


@router.post("/claims/{claim_id}/request-information")
def request_information(claim_id: str, payload: InfoRequestIn, key: str = Depends(idem),
                        actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    limit("decisions", actor.user_id)
    return _once(db, actor, key, "claim.request_information", {"claim_id": claim_id, **payload.model_dump()},
                 lambda: service.request_information(db, actor, claim_id, reason=payload.reason,
                                                     categories=payload.categories,
                                                     expected_version=payload.expected_state_version))


@router.post("/claims/{claim_id}/respond-information")
def respond_information(claim_id: str, payload: InfoResponseIn, key: str = Depends(idem),
                        actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    return _once(db, actor, key, "claim.respond_information", {"claim_id": claim_id, **payload.model_dump()},
                 lambda: service.respond_information(db, actor, claim_id, statement=payload.statement,
                                                     expected_version=payload.expected_state_version))


@router.post("/claims/{claim_id}/decision")
def decide(claim_id: str, payload: DecisionIn, key: str = Depends(idem), actor: ProviderActor = Depends(provider_actor),
           db=Depends(tenant_db)):
    limit("decisions", actor.user_id)
    return _once(db, actor, key, "claim.decide", {"claim_id": claim_id, **payload.model_dump()},
                 lambda: service.decide(db, actor, claim_id, outcome=payload.outcome, rationale=payload.rationale,
                                        evidence_refs=payload.evidence_refs,
                                        expected_version=payload.expected_state_version,
                                        excluded_call_refs=payload.excluded_call_refs))


@router.post("/claims/{claim_id}/withdraw")
def withdraw(claim_id: str, payload: VersionIn, key: str = Depends(idem), actor: ProviderActor = Depends(provider_actor),
             db=Depends(tenant_db)):
    return _once(db, actor, key, "claim.withdraw", {"claim_id": claim_id, **payload.model_dump()},
                 lambda: service.withdraw_claim(db, actor, claim_id, payload.expected_state_version))


@router.post("/claims/{claim_id}/settle")
def settle(claim_id: str, key: str = Depends(idem), actor: ProviderActor = Depends(provider_actor),
           db=Depends(tenant_db)):
    return _once(db, actor, key, "claim.settle", {"claim_id": claim_id},
                 lambda: service.settle(db, actor, claim_id))


@router.post("/claims/{claim_id}/appeals")
def submit_appeal(claim_id: str, payload: AppealIn, key: str = Depends(idem),
                  actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    limit("appeals", actor.user_id)
    return service.submit_appeal(db, actor, claim_id, grounds=payload.grounds, idempotency_key=key)


@router.post("/appeals/{appeal_id}/votes")
def vote_appeal(appeal_id: str, payload: AppealVoteIn, key: str = Depends(idem),
                actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    limit("decisions", actor.user_id)
    return _once(db, actor, key, "appeal.vote", {"appeal_id": appeal_id, **payload.model_dump()},
                 lambda: service.vote_appeal(db, actor, appeal_id, outcome=payload.outcome,
                                             rationale=payload.rationale,
                                             expected_version=payload.expected_state_version,
                                             excluded_call_refs=payload.excluded_call_refs))


# ------------------------------------------------------------------ reserves, ledger, audit
@router.post("/reserves")
def open_reserve(payload: ReserveIn, key: str = Depends(idem), actor: ProviderActor = Depends(provider_actor),
                 db=Depends(tenant_db)):
    return _once(db, actor, key, "reserve.open", payload.model_dump(mode="json"),
                 lambda: service.open_reserve_cycle(db, actor, **payload.model_dump()))


@router.post("/reserves/{reserve_id}/replenish")
def replenish(reserve_id: str, payload: ReplenishIn, key: str = Depends(idem),
              actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    return _once(db, actor, key, "reserve.replenish", {"reserve_id": reserve_id, "amount": str(payload.amount)},
                 lambda: service.replenish_reserve(db, actor, reserve_id, payload.amount, key))


@router.get("/reserves")
def reserves(actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    return service.list_reserves(db, actor)


@router.post("/reserves/{reserve_id}/fund")
def fund(reserve_id: str, payload: ReplenishIn, key: str = Depends(idem),
         actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    return _once(db, actor, key, "reserve.fund", {"reserve_id": reserve_id, "amount": str(payload.amount)},
                 lambda: service.fund_reserve(db, actor, reserve_id, payload.amount, key))


@router.get("/users")
def users(actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    return service.list_users(db, actor)


@router.get("/integrations")
def integrations(actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    return service.list_integrations(db, actor)


@router.get("/reserves/{client_ref}/summary")
def reserve_summary(client_ref: str, actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    return service.reserve_summary(db, actor, client_ref)


@router.get("/ledger")
def ledger(page_size: int = 100, offset: int = 0, actor: ProviderActor = Depends(provider_actor),
           db=Depends(tenant_db)):
    return service.list_ledger(db, actor, limit=page_size, offset=offset)


@router.get("/reconciliation")
def reconciliation(actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    return service.reconcile(db, actor)


@router.get("/audit/events")
def audit_events(actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    return service.list_audit(db, actor)


# ------------------------------------------------------------------ policies
@router.post("/policies")
def create_policy(payload: PolicyIn, key: str = Depends(idem), actor: ProviderActor = Depends(provider_actor),
                  db=Depends(tenant_db)):
    return _once(db, actor, key, "policy.draft", payload.model_dump(),
                 lambda: service.create_policy_draft(db, actor, payload.name, payload.config))


@router.get("/policies")
def list_policies(actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    return service.list_policies(db, actor)


POLICY_ACTIONS = {"submit": service.submit_policy, "approve": service.approve_policy, "return": service.return_policy,
                  "activate": service.activate_policy, "disable": service.disable_policy}


@router.post("/policies/{version_id}/{action}")
def policy_action(version_id: str, action: str, payload: VersionIn, key: str = Depends(idem),
                  actor: ProviderActor = Depends(provider_actor), db=Depends(tenant_db)):
    handler = POLICY_ACTIONS.get(action)
    if handler is None:
        raise PoolError(404, "NOT_FOUND")
    return _once(db, actor, key, f"policy.{action}", {"id": version_id, **payload.model_dump()},
                 lambda: handler(db, actor, version_id, payload.expected_state_version))


# ------------------------------------------------------------------ callbacks
@router.post("/callbacks/replay/{event_id}")
def replay_callback(event_id: str, key: str = Depends(idem), actor: ProviderActor = Depends(provider_actor),
                    db=Depends(tenant_db)):
    from .workers import replay_event
    return _once(db, actor, key, "callback.replay", {"event_id": event_id},
                 lambda: replay_event(db, actor, event_id))
