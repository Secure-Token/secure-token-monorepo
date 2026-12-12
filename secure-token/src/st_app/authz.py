"""Request-level authentication and project authorization for every Core route (child 02, 14).

Decision order (child 02 "Authorization decision order"): invalid/revoked session -> CSRF/Origin
for unsafe methods -> resolve the requested resource's project through trusted DB links ->
active membership (else non-disclosing 404) -> role permission for the route -> client-supplied
actor fields must equal the session principal. A later allow never overrides an earlier deny.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from .database import get_db
from .identity import (
    active_membership,
    client_context,
    resolve_session,
    security_event,
    verify_csrf,
)
from .models import (
    ClarificationQuestion,
    MemoryEntry,
    Project,
    ProjectContextItem,
    Requirement,
    RequirementsReview,
    RequirementVersion,
    Task,
)

SESSION_COOKIE = "st_session"
CSRF_COOKIE = "st_csrf"
CSRF_HEADER = "x-csrf-token"
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

# Reachable without a Core session. Provider and callback namespaces authenticate themselves.
PUBLIC_PATHS = {
    "/api/health",
    "/api/health/ready",
    "/api/v1/auth/login",
    "/api/v1/auth/register",
    "/api/v1/auth/password-reset/request",
    "/api/v1/auth/password-reset/confirm",
}
SELF_AUTHENTICATING_PREFIXES = ("/api/provider/v1/", "/core/v1/")
# Session required, but no CSRF (the session cookie is being established or read-only).
CSRF_EXEMPT = {"/api/v1/auth/login", "/api/v1/auth/register", "/api/v1/auth/password-reset/request",
               "/api/v1/auth/password-reset/confirm"}

# Every request field through which a client could claim to be someone (audited against schemas.py).
ACTOR_KEYS = {
    "user_id", "actor_user_id", "owner_user_id", "approved_by", "approved_by_user_id",
    "accepted_by", "rejected_by", "rejected_by_user_id", "answered_by", "answered_by_user_id",
    "created_by_user_id", "claimant_id",
}

# Routes where only OWNER/ADMIN or the MEMBER who owns the task may act (child 02 matrix:
# "Approve R2 requirement: MEMBER yes for own submitted task").
TASK_OWNER_OR_ADMIN_ROUTES = {
    ("POST", "/api/requirements/{version_id}/approve"),
    ("POST", "/api/requirements/{version_id}/reject"),
    ("POST", "/api/tools/execute"),
    ("POST", "/api/tasks/{task_id}/snapshot"),
    ("POST", "/api/tasks/{task_id}/snapshots/post"),
    ("POST", "/api/tasks/{task_id}/handoff"),
}
# Legacy (non-/api/v1) mutations a REVIEWER may call: deciding on a spec, its questions and re-evaluation.
REVIEWER_LEGACY_ROUTES = {
    ("POST", "/api/requirements/{version_id}/approve"),
    ("POST", "/api/requirements/{version_id}/reject"),
    ("POST", "/api/requirements/questions/{question_id}/answers"),
}
# The project role contract. Routes enforce it; /api/v1/me sends it to the UI (src/frontend/rbac.ts mirrors it).
CAPABILITIES: dict[str, frozenset[str]] = {
    "OWNER": frozenset({
        "createTask", "connectRepository", "viewMembers", "manageTeam", "inviteAdmin", "transferOwnership",
        "manageAgents", "viewAgents", "approveSnapshot", "waiveArtifact", "acceptArtifact", "createPlan", "review",
        "approveCorrection", "fileClaim", "viewUsage", "viewSecurityEvents", "giveFeedback", "resolveFeedback",
        "raiseEscalation", "handleEscalation", "handleOwnerEscalation", "manageBudget", "archiveProject",
        "exportAudit", "exportUsage", "commentReview", "inspectContext", "manageTemplates", "generateDesign"}),
    "ADMIN": frozenset({
        "createTask", "connectRepository", "viewMembers", "manageTeam", "manageAgents", "viewAgents",
        "approveSnapshot", "waiveArtifact", "acceptArtifact", "createPlan", "review", "approveCorrection",
        "fileClaim", "viewUsage", "viewSecurityEvents", "giveFeedback", "resolveFeedback", "raiseEscalation",
        "handleEscalation", "manageBudget", "exportUsage", "commentReview", "inspectContext", "manageTemplates",
        "generateDesign"}),
    "MEMBER": frozenset({
        "createTask", "viewMembers", "viewAgents", "acceptArtifact", "createPlan", "review", "viewUsage",
        "giveFeedback", "raiseEscalation", "exportUsage", "manageTemplates", "generateDesign"}),
    # REVIEWER: reviews and approves specs, PRE snapshots and agent changes; never starts work, manages people
    # or files claims.
    "REVIEWER": frozenset({
        "viewMembers", "viewAgents", "approveSnapshot", "acceptArtifact", "review", "viewUsage", "giveFeedback",
        "raiseEscalation", "exportUsage", "commentReview"}),
    "VIEWER": frozenset({"viewUsage", "giveFeedback", "raiseEscalation", "exportUsage"}),
}
# Creating projects is an organization-level right (identity.may_create_project), never a project role.

# Removed from the public trust boundary: accounts are created by invitation only.
RETIRED_ROUTES = {("POST", "/api/users"): "ROUTE_RETIRED: accounts are created through project invitations"}
# Child 16: the external provider is the only claim adjudicator. The legacy Core-side claim engine is
# read-only history; its mutations are retired (DEV-POOL-02). Use /api/provider/v1 via a Core export.
LEGACY_POOL_MESSAGE = "ROUTE_RETIRED: claims are filed with the simulated provider (/api/provider/v1)"
for _route in ("/api/claims", "/api/claims/{claim_id}/appeals", "/api/claims/{claim_id}/evaluate",
               "/api/insurance/seed", "/api/insurance/pricing", "/api/claims/{claim_id}/investigations",
               "/api/insurance/investigations/{investigation_id}/decision",
               "/api/insurance/appeals/{appeal_id}/decision", "/api/claims/{claim_id}/simulate-settlement"):
    RETIRED_ROUTES[("POST", _route)] = LEGACY_POOL_MESSAGE
# Retired routes keep a stub so they answer 410 Gone (with the reason) instead of a generic 404/405.
retired_router = APIRouter(include_in_schema=False)


def _retired_stub(request: Request) -> None:
    template = getattr(request.scope.get("route"), "path", request.url.path)
    raise _deny(410, RETIRED_ROUTES[(request.method, template)])


for _method, _path in RETIRED_ROUTES:
    retired_router.add_api_route(_path, _retired_stub, methods=[_method])

ALLOWED_ORIGINS = {
    origin.strip() for origin in os.getenv(
        "ST_ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173,http://testserver"
    ).split(",") if origin.strip()
}


@dataclass
class Principal:
    user_id: str
    session_id: str
    email: str | None
    display_name: str
    project_id: str | None = None
    project_role: str | None = None
    task_owner_id: str | None = None

    @property
    def role(self) -> str:
        """The resolved project role. Routes guarded by require_project_role always have one; anything else is
        refused rather than treated as an empty role."""
        if self.project_role is None:
            raise HTTPException(403, "FORBIDDEN")
        return self.project_role


def _deny(status: int, code: str) -> HTTPException:
    return HTTPException(status, code)


def _task_project(db: Session, task_id: str) -> tuple[str | None, str | None]:
    task = db.get(Task, task_id)
    return (task.project_id, task.user_id) if task else (None, None)


def _resolve_param(db: Session, name: str, value: str) -> tuple[str | None, str | None]:
    """Map a path/body identifier to (project_id, task_owner_user_id) through trusted FKs."""
    if name == "project_id":
        return (value, None) if db.get(Project, value) else (None, None)
    if name == "task_id":
        return _task_project(db, value)
    if name == "review_id":
        review = db.get(RequirementsReview, value)
        return _task_project(db, review.task_id) if review else (None, None)
    if name == "version_id":
        version = db.get(RequirementVersion, value)
        requirement = db.get(Requirement, version.requirement_id) if version else None
        return _task_project(db, requirement.task_id) if requirement else (None, None)
    if name == "question_id":
        question = db.get(ClarificationQuestion, value)
        return _resolve_param(db, "version_id", question.requirement_version_id) if question else (None, None)
    if name == "memory_id":
        memory = db.get(MemoryEntry, value)
        return (memory.project_id, None) if memory else (None, None)
    if name == "context_packet_id":
        from .context_models import ContextPacket
        packet = db.get(ContextPacket, value)
        return _task_project(db, packet.task_id) if packet else (None, None)
    if name == "item_id":
        item = db.get(ProjectContextItem, value)
        return (item.project_id, None) if item else (None, None)
    return (None, None)


# The only changes an archived project accepts: restoring it, and the escalation chain.
ARCHIVED_PROJECT_ALLOWED = {
    "/api/v1/projects/{project_id}/restore",
    "/api/v1/projects/{project_id}/escalations",
    "/api/v1/projects/{project_id}/escalations/{escalation_id}/actions",
}

RESOLVABLE = ("project_id", "task_id", "review_id", "version_id", "question_id", "memory_id", "item_id",
              "context_packet_id")


async def _json_body(request: Request) -> dict:
    if request.method not in UNSAFE_METHODS:
        return {}
    if "application/json" not in request.headers.get("content-type", ""):
        return {}
    raw = await request.body()  # cached by Starlette; the route reads the same bytes
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


async def enforce_core_access(request: Request, db: Session = Depends(get_db)) -> Principal | None:
    """Runs the blocking session and membership checks in the thread pool. Doing them on the event loop froze
    every request under load: a loop blocked waiting for a pooled connection cannot let other requests finish and
    return theirs (found by tests/load with 50 concurrent users)."""
    body = await _json_body(request)  # Starlette caches the bytes; the route reads them again
    principal = await run_in_threadpool(_enforce_core_access_sync, request, db, body)
    if principal is not None:
        from .cancellation import claim, current_run_id

        claim(current_run_id(), principal.user_id)  # only this user may stop the run
    return principal


def _enforce_core_access_sync(request: Request, db: Session, body: dict) -> Principal | None:
    path = request.url.path
    method = request.method
    route = request.scope.get("route")
    template = getattr(route, "path", path)
    if path.startswith(SELF_AUTHENTICATING_PREFIXES) or not path.startswith("/api/"):
        return None
    if (method, template) in RETIRED_ROUTES:
        raise _deny(410, RETIRED_ROUTES[(method, template)])
    if path in PUBLIC_PATHS or method == "OPTIONS":
        return None

    ctx = client_context(request.client.host if request.client else None,
                         request.headers.get("user-agent"), request.headers.get("x-request-id"))
    resolved = resolve_session(db, request.cookies.get(SESSION_COOKIE))
    if resolved is None:
        raise _deny(401, "AUTHENTICATION_REQUIRED")
    if method in UNSAFE_METHODS and path not in CSRF_EXEMPT:
        origin = request.headers.get("origin")
        if origin and origin not in ALLOWED_ORIGINS:
            raise _deny(403, "ORIGIN_REJECTED")
        if not verify_csrf(resolved.session, request.headers.get(CSRF_HEADER)):
            raise _deny(403, "CSRF_TOKEN_INVALID")
    if db.dirty:
        db.commit()  # persist the idle-timeout touch independently of the route's transaction

    principal = Principal(user_id=resolved.user.user_id, session_id=resolved.session.session_id,
                          email=resolved.user.email, display_name=resolved.user.display_name)
    request.state.principal = principal
    request.state.auth_session = resolved
    for source in (request.path_params, request.query_params, body):  # path too: /wallet/{user_id} leaked
        for key in ACTOR_KEYS:
            value = source.get(key) if hasattr(source, "get") else None
            if isinstance(value, str) and value and value != principal.user_id:
                security_event(db, "ACCESS_DENIED", outcome="DENY", actor_id=principal.user_id,
                               reason_code="ACTOR_MISMATCH", target_type="route", target_id=template[:64],
                               correlation_id=ctx.correlation_id)
                db.commit()
                raise _deny(403, "ACTOR_MISMATCH: request actor must be the authenticated user")

    scopes: list[tuple[str | None, str | None]] = []
    for name in RESOLVABLE:
        for source in (request.path_params, body):
            value = source.get(name)
            if isinstance(value, str) and value:
                resolved_scope = _resolve_param(db, name, value)
                if resolved_scope[0] is None:
                    raise _deny(404, "NOT_FOUND")
                scopes.append(resolved_scope)
    project_ids = {scope[0] for scope in scopes if scope[0] is not None}  # None already refused above
    if len(project_ids) > 1:
        raise _deny(404, "NOT_FOUND")  # cross-project reference: never confirm either exists
    if project_ids:
        project_id = project_ids.pop()
        membership = active_membership(db, project_id, principal.user_id)
        if membership is None:
            security_event(db, "ACCESS_DENIED", outcome="DENY", actor_id=principal.user_id,
                           project_id=project_id, reason_code="NO_MEMBERSHIP", target_type="route",
                           target_id=template[:64], correlation_id=ctx.correlation_id)
            db.commit()
            raise _deny(404, "NOT_FOUND")
        principal.project_id = project_id
        principal.project_role = membership.role
        if method in UNSAFE_METHODS and template not in ARCHIVED_PROJECT_ALLOWED:
            project_row = db.get(Project, project_id)
            if project_row is not None and project_row.archived_at is not None:
                raise _deny(409, "PROJECT_ARCHIVED: the project is read-only until its owner restores it")
        principal.task_owner_id = next((owner for _, owner in scopes if owner), None)
        if method in UNSAFE_METHODS and not template.startswith("/api/v1/"):
            # Legacy Core mutations: VIEWER never mutates; some routes need task ownership.
            if membership.role == "VIEWER":
                security_event(db, "ACCESS_DENIED", outcome="DENY", actor_id=principal.user_id,
                               project_id=project_id, reason_code="VIEWER_READ_ONLY", target_type="route",
                               target_id=template[:64])
                db.commit()
                raise _deny(403, "FORBIDDEN: viewers cannot mutate project data")
            if membership.role == "REVIEWER" and (method, template) not in REVIEWER_LEGACY_ROUTES:
                raise _deny(403, "FORBIDDEN: reviewers review and approve; they do not start or change work")
            if (method, template) in TASK_OWNER_OR_ADMIN_ROUTES and membership.role == "MEMBER" \
                    and principal.task_owner_id and principal.task_owner_id != principal.user_id:
                raise _deny(403, "FORBIDDEN: only the task owner or a project OWNER/ADMIN may do this")
    return principal


def current_principal(request: Request) -> Principal:
    principal = getattr(request.state, "principal", None)
    if principal is None:
        raise _deny(401, "AUTHENTICATION_REQUIRED")
    return principal


def require_project_role(*roles: str):
    def dependency(request: Request) -> Principal:
        principal = current_principal(request)
        if principal.project_role is None:
            raise _deny(404, "NOT_FOUND")
        if principal.project_role not in roles:
            raise _deny(403, "FORBIDDEN")
        return principal
    return dependency


def visible_project_ids(db: Session, principal: Principal) -> list[str]:
    from .identity import accessible_project_ids

    return accessible_project_ids(db, principal.user_id)


def task_in_scope(db: Session, principal: Principal, task_id: str) -> Task:
    task = db.get(Task, task_id)
    if task is None or active_membership(db, task.project_id, principal.user_id) is None:
        raise _deny(404, "NOT_FOUND")
    return task


def project_tasks_query(db: Session, principal: Principal):
    return select(Task).where(Task.project_id.in_(visible_project_ids(db, principal)))
