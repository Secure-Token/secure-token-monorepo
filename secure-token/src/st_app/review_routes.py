"""Child 06 APIs: review packets, hash-bound decisions (with optimistic sequence) and usage by stage."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .authz import Principal, require_project_role
from .database import get_db
from .harness import HarnessError
from .harness_models import ExecutionPlan, PlanTask
from .review import (
    decide,
    decision_view,
    plan_task_review_packet,
    resolve_object,
    review_status,
    usage_by_stage,
)
from .review_models import ReviewDecision

router = APIRouter()
READERS = ("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")


class DecisionIn(BaseModel):
    object_type: str = Field(pattern="^(REQUIREMENT|SNAPSHOT|ARTIFACT_DECISION|PLAN_TASK)$")
    object_id: str = Field(min_length=1, max_length=36)
    object_hash: str = Field(min_length=1, max_length=64)
    decision: str = Field(pattern="^(ACCEPT|REQUEST_CHANGE|REJECT|WAIVE|DEFER|ESCALATE)$")
    expected_sequence: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=4000)
    item_code: str | None = Field(default=None, max_length=128)
    item_class: str | None = Field(default=None, max_length=48)
    waiver_scope: str | None = Field(default=None, max_length=255)
    waiver_days: int | None = Field(default=None, ge=1, le=90)
    assigned_reviewer_id: str | None = Field(default=None, max_length=36)


def _fail(error: HarnessError):
    raise HTTPException(error.status, f"{error.code}: {error}")


@router.get("/api/v1/tasks/{task_id}/plan-tasks/{plan_task_id}/review-packet")
def review_packet(task_id: str, plan_task_id: str, principal: Principal = Depends(require_project_role(*READERS)),
                  db: Session = Depends(get_db)):
    row = db.get(PlanTask, plan_task_id)
    if row is None or db.get_one(ExecutionPlan, row.plan_id).task_id != task_id:
        raise HTTPException(404, "NOT_FOUND")
    return plan_task_review_packet(db, row)


@router.get("/api/v1/tasks/{task_id}/review-items/{object_type}/{object_id}")
def review_item(task_id: str, object_type: str, object_id: str,
                principal: Principal = Depends(require_project_role(*READERS)), db: Session = Depends(get_db)):
    try:
        _project, current = resolve_object(db, task_id, object_type, object_id)
    except HarnessError as error:
        _fail(error)
    rows = db.scalars(select(ReviewDecision).where(ReviewDecision.object_type == object_type,
                                                   ReviewDecision.object_id == object_id)
                      .order_by(ReviewDecision.sequence_no)).all()
    return {"object_type": object_type, "object_id": object_id, "object_hash": current, "sequence": len(rows),
            "review_status": review_status(db, object_type, object_id, current),
            "decisions": [decision_view(r) for r in rows]}


@router.post("/api/v1/tasks/{task_id}/review-decisions", status_code=201)
def record_decision(task_id: str, body: DecisionIn,
                    principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "REVIEWER", "MEMBER")),
                    db: Session = Depends(get_db)):
    try:
        row = decide(db, task_id=task_id, actor_user_id=principal.user_id, actor_role=principal.role,
                     **body.model_dump())
    except HarnessError as error:
        db.rollback()
        _fail(error)
    db.commit()
    return decision_view(row)


@router.get("/api/v1/tasks/{task_id}/review-decisions")
def list_decisions(task_id: str, principal: Principal = Depends(require_project_role(*READERS)),
                   db: Session = Depends(get_db)):
    rows = db.scalars(select(ReviewDecision).where(ReviewDecision.task_id == task_id)
                      .order_by(ReviewDecision.created_at)).all()
    return [{**decision_view(r), "object_type": r.object_type, "object_id": r.object_id} for r in rows]


@router.get("/api/v1/tasks/{task_id}/usage-by-stage")
def task_usage(task_id: str, principal: Principal = Depends(require_project_role(*READERS)),
               db: Session = Depends(get_db)):
    return usage_by_stage(db, task_id=task_id)
