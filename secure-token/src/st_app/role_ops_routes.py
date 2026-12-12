"""HTTP routes for role operations (see role_ops.py for the rules)."""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import role_ops
from .authz import Principal, require_project_role, task_in_scope
from .database import get_db
from .escalation_models import Escalation, EscalationEvent, ReviewComment
from .identity import audit
from .models import Project, utcnow

router = APIRouter(prefix="/api/v1", tags=["role-operations"])
ANY_ROLE = ("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")


def _http(exc: role_ops.RoleOpsError) -> HTTPException:
    return HTTPException(exc.status, f"{exc.code}: {exc.message}")


def _project(db: Session, project_id: str) -> Project:
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "NOT_FOUND")
    return project


# ===================================================================== escalations
class EscalationIn(BaseModel):
    kind: str = Field(pattern="^(REPORT|APPEAL|ACCESS_REQUEST)$")
    subject: str = Field(min_length=3, max_length=200)
    body: str = Field(min_length=3, max_length=8000)
    task_id: str | None = Field(default=None, max_length=36)
    target_type: str | None = Field(default=None, max_length=32)
    target_id: str | None = Field(default=None, max_length=64)
    requested_role: str | None = Field(default=None, pattern="^(VIEWER|REVIEWER|MEMBER|ADMIN)$")


class EscalationActionIn(BaseModel):
    action: str = Field(pattern="^(ACKNOWLEDGE|RESOLVE|REJECT|ESCALATE|WITHDRAW|COMMENT)$")
    note: str | None = Field(default=None, max_length=4000)


def _escalation(db: Session, project_id: str, escalation_id: str, *, lock: bool = False) -> Escalation:
    query = select(Escalation).where(Escalation.escalation_id == escalation_id)
    if lock:  # serialize handlers: two admins resolving and rejecting at once must not both apply
        query = query.with_for_update().execution_options(populate_existing=True)
    esc = db.scalar(query)
    if esc is None or esc.project_id != project_id:
        raise HTTPException(404, "NOT_FOUND")
    return esc


@router.post("/projects/{project_id}/escalations", status_code=201)
def raise_escalation(project_id: str, body: EscalationIn,
                     principal: Principal = Depends(require_project_role(*ANY_ROLE)), db: Session = Depends(get_db)):
    """Viewers, members and reviewers raise to the project admins; admins raise to the owner."""
    if body.task_id:
        task_in_scope(db, principal, body.task_id)
    try:
        esc = role_ops.raise_escalation(db, project_id=project_id, user_id=principal.user_id,
                                        role=principal.project_role or "VIEWER", **body.model_dump())
    except role_ops.RoleOpsError as exc:
        raise _http(exc) from exc
    db.commit()
    return role_ops.escalation_view(esc)


@router.get("/projects/{project_id}/escalations")
def list_escalations(project_id: str, state: str | None = None,
                     principal: Principal = Depends(require_project_role(*ANY_ROLE)), db: Session = Depends(get_db)):
    rows = role_ops.visible_escalations(db, project_id, principal.user_id, principal.project_role or "VIEWER",
                                        state=state)
    return [dict(role_ops.escalation_view(e), can_act=role_ops.may_handle(e, principal.user_id,
                                                                            principal.project_role or ""))
            for e in rows]


@router.get("/projects/{project_id}/escalations/{escalation_id}")
def get_escalation(project_id: str, escalation_id: str,
                   principal: Principal = Depends(require_project_role(*ANY_ROLE)), db: Session = Depends(get_db)):
    esc = _escalation(db, project_id, escalation_id)
    visible = {e.escalation_id for e in role_ops.visible_escalations(db, project_id, principal.user_id,
                                                                     principal.project_role or "VIEWER")}
    if esc.escalation_id not in visible:
        raise HTTPException(404, "NOT_FOUND")
    events = list(db.scalars(select(EscalationEvent).where(EscalationEvent.escalation_id == escalation_id)
                             .order_by(EscalationEvent.created_at)))
    return role_ops.escalation_view(esc, events)


@router.post("/projects/{project_id}/escalations/{escalation_id}/actions")
def act_on_escalation(project_id: str, escalation_id: str, body: EscalationActionIn,
                      principal: Principal = Depends(require_project_role(*ANY_ROLE)), db: Session = Depends(get_db)):
    esc = _escalation(db, project_id, escalation_id, lock=True)
    try:
        role_ops.act(db, esc, user_id=principal.user_id, role=principal.project_role or "VIEWER",
                     action=body.action, note=body.note)
    except role_ops.RoleOpsError as exc:
        db.rollback()
        raise _http(exc) from exc
    db.commit()
    return role_ops.escalation_view(esc)


# ===================================================================== budgets
class BudgetIn(BaseModel):
    monthly_token_budget: int | None = Field(default=None, ge=1000)
    alert_percent: int = Field(default=80, ge=10, le=99)


@router.get("/projects/{project_id}/budget")
def get_budget(project_id: str, _principal: Principal = Depends(require_project_role(*ANY_ROLE)),
               db: Session = Depends(get_db)):
    return role_ops.budget_status(db, _project(db, project_id))


@router.put("/projects/{project_id}/budget")
def set_budget(project_id: str, body: BudgetIn, principal: Principal = Depends(require_project_role("OWNER", "ADMIN")),
               db: Session = Depends(get_db)):
    project = _project(db, project_id)
    project.monthly_token_budget, project.budget_alert_percent = body.monthly_token_budget, body.alert_percent
    project.budget_alerted_month = None
    audit(db, "BUDGET_SET", "project", project_id, actor_id=principal.user_id, project_id=project_id,
          metadata=body.model_dump())
    db.commit()
    return role_ops.budget_status(db, project)


# ===================================================================== archive / restore (OWNER)
@router.post("/projects/{project_id}/archive")
def archive_project(project_id: str, principal: Principal = Depends(require_project_role("OWNER")),
                    db: Session = Depends(get_db)):
    project = _project(db, project_id)
    if project.archived_at is None:
        project.archived_at, project.archived_by = utcnow(), principal.user_id
        audit(db, "PROJECT_ARCHIVED", "project", project_id, actor_id=principal.user_id, project_id=project_id)
        db.commit()
    return {"project_id": project_id, "archived_at": project.archived_at}


@router.post("/projects/{project_id}/restore")
def restore_project(project_id: str, principal: Principal = Depends(require_project_role("OWNER")),
                    db: Session = Depends(get_db)):
    project = _project(db, project_id)
    if project.archived_at is not None:
        project.archived_at, project.archived_by = None, None
        audit(db, "PROJECT_RESTORED", "project", project_id, actor_id=principal.user_id, project_id=project_id)
        db.commit()
    return {"project_id": project_id, "archived_at": None}


# ===================================================================== exports
@router.get("/projects/{project_id}/exports/usage.csv", response_class=PlainTextResponse)
def export_usage(project_id: str, since: datetime | None = None,
                 principal: Principal = Depends(require_project_role(*ANY_ROLE)), db: Session = Depends(get_db)):
    """Token usage per model call; every role, viewers included, may export it."""
    audit(db, "USAGE_EXPORTED", "project", project_id, actor_id=principal.user_id, project_id=project_id)
    db.commit()
    return PlainTextResponse(role_ops.usage_csv(db, project_id, since), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="usage-{project_id}.csv"'})


@router.get("/projects/{project_id}/exports/audit.csv", response_class=PlainTextResponse)
def export_audit(project_id: str, principal: Principal = Depends(require_project_role("OWNER")),
                 db: Session = Depends(get_db)):
    csv_text = role_ops.audit_csv(db, project_id)
    audit(db, "AUDIT_EXPORTED", "project", project_id, actor_id=principal.user_id, project_id=project_id)
    db.commit()
    return PlainTextResponse(csv_text, media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="audit-{project_id}.csv"'})


# ===================================================================== reviewer inline comments
class CommentIn(BaseModel):
    path: str = Field(min_length=1, max_length=1000)
    line: int | None = Field(default=None, ge=1)
    body: str = Field(min_length=1, max_length=8000)
    verdict: str = Field(default="COMMENT", pattern="^(COMMENT|REQUEST_CHANGES|APPROVE_FILE)$")


def _comment_view(c: ReviewComment) -> dict:
    return {k: getattr(c, k) for k in ("comment_id", "task_id", "author_id", "path", "line", "body", "verdict",
                                       "resolved_at", "created_at")}


@router.post("/tasks/{task_id}/review-comments", status_code=201)
def add_review_comment(task_id: str, body: CommentIn,
                       principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "REVIEWER")),
                       db: Session = Depends(get_db)):
    task = task_in_scope(db, principal, task_id)
    row = ReviewComment(task_id=task_id, project_id=task.project_id, author_id=principal.user_id, **body.model_dump())
    db.add(row)
    db.flush()
    audit(db, "REVIEW_COMMENT", "review_comment", row.comment_id, actor_id=principal.user_id,
          project_id=task.project_id, metadata={"verdict": body.verdict, "path": body.path[:200]})
    db.commit()
    return _comment_view(row)


@router.get("/tasks/{task_id}/review-comments")
def list_review_comments(task_id: str, principal: Principal = Depends(require_project_role(*ANY_ROLE)),
                         db: Session = Depends(get_db)):
    task_in_scope(db, principal, task_id)
    rows = db.scalars(select(ReviewComment).where(ReviewComment.task_id == task_id)
                      .order_by(ReviewComment.path, ReviewComment.line, ReviewComment.created_at))
    comments = [_comment_view(c) for c in rows]
    open_change_requests = sorted({c["path"] for c in comments
                                   if c["verdict"] == "REQUEST_CHANGES" and c["resolved_at"] is None})
    return {"comments": comments, "files_with_open_change_requests": open_change_requests}


@router.post("/tasks/{task_id}/review-comments/{comment_id}/resolve")
def resolve_review_comment(task_id: str, comment_id: str,
                           principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "REVIEWER", "MEMBER")),
                           db: Session = Depends(get_db)):
    task = task_in_scope(db, principal, task_id)
    row = db.get(ReviewComment, comment_id)
    if row is None or row.task_id != task_id:
        raise HTTPException(404, "NOT_FOUND")
    allowed = principal.project_role in ("OWNER", "ADMIN") or principal.user_id in (row.author_id, task.user_id)
    if not allowed:
        raise HTTPException(403, "FORBIDDEN: only the author, the task owner or an admin may resolve this")
    row.resolved_at = row.resolved_at or utcnow()
    db.commit()
    return _comment_view(row)
