"""Child 05/14 snapshot lifecycle APIs: list, baseline health, approve exact root hash, reject."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .authz import Principal, require_project_role
from .database import get_db
from .models import ProjectSnapshot
from .snapshots import (
    SnapshotError,
    approve,
    reject,
    run_baseline_health,
    snapshot_view,
    verify_integrity,
)

router = APIRouter()


class ApproveIn(BaseModel):
    root_hash: str = Field(min_length=64, max_length=64)


class RejectIn(BaseModel):
    reason: str = Field(min_length=1, max_length=200)


class HealthIn(BaseModel):
    command: list[str] = Field(min_length=1, max_length=20)
    timeout_seconds: int = Field(default=300, ge=1, le=900)


def _snapshot(db: Session, task_id: str, snapshot_id: str) -> ProjectSnapshot:
    snapshot = db.get(ProjectSnapshot, snapshot_id)
    if snapshot is None or snapshot.task_id != task_id:
        raise HTTPException(404, "NOT_FOUND")
    return snapshot


def _fail(db: Session, error: SnapshotError):
    db.commit()  # persist STALE/CORRUPT transitions discovered while refusing
    raise HTTPException(error.status, f"{error.code}: {error}")


@router.get("/api/v1/tasks/{task_id}/snapshots")
def list_snapshots(task_id: str, principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")),
                   db: Session = Depends(get_db)):
    rows = db.scalars(select(ProjectSnapshot).where(ProjectSnapshot.task_id == task_id)
                      .order_by(ProjectSnapshot.captured_at.desc())).all()
    views = []
    for row in rows:
        verify_integrity(db, row)
        views.append(snapshot_view(row))
    db.commit()
    return views


@router.post("/api/v1/tasks/{task_id}/snapshots/{snapshot_id}/baseline-health")
def baseline_health(task_id: str, snapshot_id: str, body: HealthIn,
                    principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "REVIEWER")), db: Session = Depends(get_db)):
    snapshot = _snapshot(db, task_id, snapshot_id)
    try:
        health = run_baseline_health(db, snapshot, body.command, timeout=body.timeout_seconds)
    except SnapshotError as error:
        _fail(db, error)
    db.commit()
    return {k: v for k, v in health.items() if k != "stdout_tail"} | {"stdout_tail": health["stdout_tail"][-500:]}


@router.post("/api/v1/tasks/{task_id}/snapshots/{snapshot_id}/approve")
def approve_snapshot(task_id: str, snapshot_id: str, body: ApproveIn,
                     principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "REVIEWER")), db: Session = Depends(get_db)):
    snapshot = _snapshot(db, task_id, snapshot_id)
    try:
        approve(db, snapshot, user_id=principal.user_id, role=principal.role, expected_root_hash=body.root_hash)
    except SnapshotError as error:
        _fail(db, error)
    db.commit()
    return snapshot_view(snapshot)


@router.post("/api/v1/tasks/{task_id}/snapshots/{snapshot_id}/reject")
def reject_snapshot(task_id: str, snapshot_id: str, body: RejectIn,
                    principal: Principal = Depends(require_project_role("OWNER", "ADMIN")), db: Session = Depends(get_db)):
    snapshot = _snapshot(db, task_id, snapshot_id)
    try:
        reject(db, snapshot, user_id=principal.user_id, role=principal.role, reason=body.reason)
    except SnapshotError as error:
        _fail(db, error)
    db.commit()
    return snapshot_view(snapshot)
