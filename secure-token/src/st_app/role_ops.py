"""Role operations: escalation chain, monthly budgets, project archive, exports and reviewer comments.

Escalation chain (who handles what):
  VIEWER / MEMBER / REVIEWER  --raise-->  project ADMINs  --escalate-->  project OWNER
  ADMIN                       --raise-->  project OWNER
The OWNER may act on any escalation in the project. Nobody acts on an escalation they raised, except to
withdraw or comment on it.
"""
from __future__ import annotations

import csv
import io
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import mailer
from .escalation_models import Escalation, EscalationEvent
from .identity import audit
from .identity_models import ProjectMembership
from .models import ModelCall, Project, TokenUsageSnapshot, UserAccount, utcnow
from .outbox import emit

RAISE_TIER = {"VIEWER": "ADMIN", "MEMBER": "ADMIN", "REVIEWER": "ADMIN", "ADMIN": "OWNER"}
OPEN_STATES = ("OPEN", "ACKNOWLEDGED")
REQUESTABLE_ROLES = ("VIEWER", "REVIEWER", "MEMBER", "ADMIN")


class RoleOpsError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# ===================================================================== escalations
def _event(db: Session, esc: Escalation, *, actor_id: str, actor_role: str, action: str, from_state: str | None,
           from_tier: str | None, note: str | None) -> None:
    db.add(EscalationEvent(escalation_id=esc.escalation_id, actor_id=actor_id, actor_role=actor_role, action=action,
                           from_state=from_state, to_state=esc.state, from_tier=from_tier, to_tier=esc.tier,
                           note=note))


def tier_recipients(db: Session, project_id: str, tier: str) -> list[UserAccount]:
    return list(db.scalars(select(UserAccount).join(ProjectMembership, ProjectMembership.user_id == UserAccount.user_id)
                           .where(ProjectMembership.project_id == project_id, ProjectMembership.role == tier,
                                  ProjectMembership.membership_status == "ACTIVE")))


def _notify(db: Session, esc: Escalation, headline: str) -> int:
    project = db.get(Project, esc.project_id)
    sent = 0
    for user in tier_recipients(db, esc.project_id, esc.tier):
        if user.email and user.user_id != esc.raised_by:
            mailer.send(user.email, f"[{project.name if project else 'ST'}] {headline}: {esc.subject}",
                        f"{esc.kind} raised by a {esc.raised_by_role.lower()}.\n\n{esc.body[:2000]}\n\n"
                        f"Open the Inbox in Secure Token to act on it: {mailer.app_url()}")
            sent += 1
    return sent


def raise_escalation(db: Session, *, project_id: str, user_id: str, role: str, kind: str, subject: str, body: str,
                     task_id: str | None = None, target_type: str | None = None, target_id: str | None = None,
                     requested_role: str | None = None) -> Escalation:
    tier = RAISE_TIER.get(role)
    if tier is None:
        raise RoleOpsError(400, "NO_HIGHER_TIER", "the project owner has no higher tier to escalate to")
    if kind == "APPEAL" and not (target_type and target_id):
        raise RoleOpsError(422, "APPEAL_TARGET_REQUIRED", "an appeal must name what it appeals (target_type, target_id)")
    if kind == "ACCESS_REQUEST" and (requested_role not in REQUESTABLE_ROLES or requested_role == role):
        raise RoleOpsError(422, "INVALID_REQUESTED_ROLE",
                           "request a different project role: VIEWER, REVIEWER, MEMBER or ADMIN (never OWNER)")
    esc = Escalation(project_id=project_id, task_id=task_id, kind=kind, raised_by=user_id, raised_by_role=role,
                     tier=tier, subject=subject, body=body, target_type=target_type, target_id=target_id,
                     requested_role=requested_role if kind == "ACCESS_REQUEST" else None)
    db.add(esc)
    db.flush()
    _event(db, esc, actor_id=user_id, actor_role=role, action="RAISE", from_state=None, from_tier=None, note=None)
    audit(db, "ESCALATION_RAISED", "escalation", esc.escalation_id, actor_id=user_id, project_id=project_id,
          metadata={"kind": kind, "tier": tier})
    headline = f"New {kind.lower().replace('_', ' ')}"
    _notify(db, esc, headline)
    _emit_raised(db, esc, headline)
    return esc


def may_handle(esc: Escalation, user_id: str, role: str) -> bool:
    if user_id == esc.raised_by:
        return False
    return role == "OWNER" or (role == "ADMIN" and esc.tier == "ADMIN")


def act(db: Session, esc: Escalation, *, user_id: str, role: str, action: str, note: str | None) -> Escalation:
    before_state, before_tier = esc.state, esc.tier
    if action == "COMMENT":
        if not (may_handle(esc, user_id, role) or user_id == esc.raised_by):
            raise RoleOpsError(403, "FORBIDDEN", "only the raiser or a handler may comment")
        if not note:
            raise RoleOpsError(422, "NOTE_REQUIRED", "a comment needs text")
    elif esc.state not in OPEN_STATES:
        raise RoleOpsError(409, "ESCALATION_CLOSED", f"this escalation is already {esc.state.lower()}")
    elif action == "WITHDRAW":
        if user_id != esc.raised_by:
            raise RoleOpsError(403, "FORBIDDEN", "only the person who raised it may withdraw it")
        esc.state = "WITHDRAWN"
    elif not may_handle(esc, user_id, role):
        raise RoleOpsError(403, "FORBIDDEN", f"this escalation is handled by the project {esc.tier.lower()}")
    elif action == "ACKNOWLEDGE":
        esc.state = "ACKNOWLEDGED"
    elif action == "ESCALATE":
        if esc.tier == "OWNER":
            raise RoleOpsError(409, "ALREADY_AT_OWNER", "this escalation is already with the owner")
        esc.tier, esc.state = "OWNER", "OPEN"
    elif action in ("RESOLVE", "REJECT"):
        if action == "REJECT" and not note:
            raise RoleOpsError(422, "NOTE_REQUIRED", "say why when rejecting")
        esc.state = "RESOLVED" if action == "RESOLVE" else "REJECTED"
        if action == "RESOLVE" and esc.kind == "ACCESS_REQUEST" and esc.requested_role:
            _grant_requested_role(db, esc, granted_by_role=role)
    else:
        raise RoleOpsError(422, "UNKNOWN_ACTION", action)
    if action != "COMMENT":
        esc.handled_by = user_id if action != "WITHDRAW" else esc.handled_by
        esc.updated_at = utcnow()
        if esc.state in ("RESOLVED", "REJECTED", "WITHDRAWN"):
            esc.closed_at, esc.resolution_note = utcnow(), note
    _event(db, esc, actor_id=user_id, actor_role=role, action=action, from_state=before_state,
           from_tier=before_tier, note=note)
    audit(db, f"ESCALATION_{action}", "escalation", esc.escalation_id, actor_id=user_id, project_id=esc.project_id,
          metadata={"state": esc.state, "tier": esc.tier})
    if action == "ESCALATE":
        _notify(db, esc, "Escalated to you")
        _emit_raised(db, esc, "Escalated to you")
    if action != "COMMENT":
        emit(db, "escalation.changed", project_id=esc.project_id,
             payload={"escalation_id": esc.escalation_id, "kind": esc.kind, "state": esc.state, "tier": esc.tier,
                      "raised_by": esc.raised_by, "actor_id": user_id, "note": note})
    return esc


def _emit_raised(db: Session, esc: Escalation, headline: str) -> None:
    emit(db, "escalation.raised", project_id=esc.project_id,
         payload={"escalation_id": esc.escalation_id, "tier": esc.tier, "raised_by": esc.raised_by,
                  "subject": esc.subject, "headline": headline})


def _grant_requested_role(db: Session, esc: Escalation, *, granted_by_role: str) -> None:
    if esc.requested_role == "ADMIN" and granted_by_role != "OWNER":
        raise RoleOpsError(403, "OWNER_REQUIRED", "only the owner may grant ADMIN; escalate this request")
    membership = db.scalar(select(ProjectMembership).where(ProjectMembership.project_id == esc.project_id,
                                                           ProjectMembership.user_id == esc.raised_by,
                                                           ProjectMembership.membership_status == "ACTIVE"))
    if membership is None or esc.requested_role is None:
        raise RoleOpsError(409, "NOT_A_MEMBER", "the requester is no longer an active member")
    membership.role = esc.requested_role


def visible_escalations(db: Session, project_id: str, user_id: str, role: str, *, state: str | None = None):
    stmt = select(Escalation).where(Escalation.project_id == project_id)
    if role == "ADMIN":
        stmt = stmt.where((Escalation.tier == "ADMIN") | (Escalation.raised_by == user_id))
    elif role != "OWNER":
        stmt = stmt.where(Escalation.raised_by == user_id)
    if state:
        stmt = stmt.where(Escalation.state == state)
    return list(db.scalars(stmt.order_by(Escalation.created_at.desc()).limit(500)))


def escalation_view(esc: Escalation, events: list[EscalationEvent] | None = None) -> dict:
    view = {k: getattr(esc, k) for k in ("escalation_id", "project_id", "task_id", "kind", "raised_by",
                                         "raised_by_role", "tier", "state", "subject", "body", "target_type",
                                         "target_id", "requested_role", "resolution_note", "handled_by",
                                         "created_at", "updated_at", "closed_at")}
    if events is not None:
        view["events"] = [{k: getattr(e, k) for k in ("actor_id", "actor_role", "action", "from_state", "to_state",
                                                       "from_tier", "to_tier", "note", "created_at")} for e in events]
    return view


# ===================================================================== budgets
def month_key(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).strftime("%Y-%m")


def central_tokens_this_month(db: Session, project_id: str, now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    total = db.scalar(select(func.coalesce(func.sum(TokenUsageSnapshot.total_tokens), 0))
                      .join(ModelCall, ModelCall.model_call_id == TokenUsageSnapshot.model_call_id)
                      .where(ModelCall.project_id == project_id, ModelCall.execution_class == "CENTRAL",
                             ModelCall.started_at >= start))
    return int(total or 0)


def budget_status(db: Session, project: Project) -> dict:
    used = central_tokens_this_month(db, project.project_id)
    cap = project.monthly_token_budget
    percent = round(100 * used / cap, 1) if cap else None
    return {"project_id": project.project_id, "month": month_key(), "central_tokens_used": used,
            "monthly_token_budget": cap, "alert_percent": project.budget_alert_percent, "percent_used": percent,
            "exceeded": bool(cap and used >= cap)}


def check_budget(db: Session, project_id: str) -> None:
    """Called before every CENTRAL model call: alert once a month at the threshold; refuse at the cap."""
    project = db.get(Project, project_id)
    if project is None or not project.monthly_token_budget:
        return
    status = budget_status(db, project)
    if status["exceeded"]:
        raise RoleOpsError(402, "MONTHLY_BUDGET_EXCEEDED",
                           f"the project used {status['central_tokens_used']} of its "
                           f"{project.monthly_token_budget} central tokens this month")
    if status["percent_used"] is not None and status["percent_used"] >= project.budget_alert_percent \
            and project.budget_alerted_month != status["month"]:
        project.budget_alerted_month = status["month"]
        for tier in ("OWNER", "ADMIN"):
            for user in tier_recipients(db, project_id, tier):
                if user.email:
                    mailer.send(user.email, f"[{project.name}] {status['percent_used']}% of the monthly token budget used",
                                f"{status['central_tokens_used']} of {project.monthly_token_budget} central tokens "
                                f"used in {status['month']}. Central model calls stop at 100%.")
        audit(db, "BUDGET_ALERT", "project", project_id, actor_id=None, actor_type="SYSTEM", project_id=project_id,
              metadata=status)
        emit(db, "budget.alert", project_id=project_id, payload=dict(status))


# ===================================================================== exports
def usage_csv(db: Session, project_id: str, since: datetime | None = None) -> str:
    stmt = (select(ModelCall, TokenUsageSnapshot)
            .join(TokenUsageSnapshot, TokenUsageSnapshot.model_call_id == ModelCall.model_call_id, isouter=True)
            .where(ModelCall.project_id == project_id))
    if since:
        stmt = stmt.where(ModelCall.started_at >= since)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["started_at", "task_id", "stage", "execution_class", "provider", "model", "status",
                     "input_tokens", "cached_input_tokens", "output_tokens", "total_tokens", "latency_ms"])
    for call, usage in db.execute(stmt.order_by(ModelCall.started_at)).all():
        writer.writerow([call.started_at.isoformat() if call.started_at else "", call.task_id or "", call.stage,
                         call.execution_class, call.provider_id, call.model_id, call.status,
                         *(getattr(usage, k) if usage else "" for k in
                           ("input_tokens", "cached_input_tokens", "output_tokens", "total_tokens")),
                         call.latency_ms or ""])
    return out.getvalue()


def audit_csv(db: Session, project_id: str) -> str:
    import json

    from .identity_models import AuditEvent
    columns = ["occurred_at", "event_id", "actor_type", "actor_id", "action", "entity_type", "entity_id",
               "correlation_id", "metadata_json"]
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(columns)
    for row in db.scalars(select(AuditEvent).where(AuditEvent.project_id == project_id)
                          .order_by(AuditEvent.occurred_at).limit(100_000)):
        writer.writerow([row.occurred_at.isoformat() if row.occurred_at else "", row.event_id, row.actor_type,
                         row.actor_id or "", row.action, row.entity_type, row.entity_id or "",
                         row.correlation_id or "", json.dumps(row.metadata_json or {}, sort_keys=True, default=str)])
    return out.getvalue()
