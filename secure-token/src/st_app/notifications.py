"""In-app notifications, fed by outbox events.

Who is told what:
- ``escalation.raised`` / escalated: the handling tier (ADMINs or the OWNER), never the person who raised it.
- ``escalation.changed``: the person who raised it, when someone else acted.
- ``budget.alert``: the project's OWNERs and ADMINs.
- ``task.failed``: the person who asked for the work, and the project's ADMINs.
- ``review.decided``: the person who asked for the work, unless they decided it themselves.

Email for escalations and budget alerts is still sent where the change happens (role_ops); these handlers only
write in-app rows, so nobody gets the same email twice. Inserts use ON CONFLICT DO NOTHING on
(event_id, recipient_id): a redelivered event never duplicates a notification.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .authz import Principal, current_principal
from .database import get_db
from .models import Task, utcnow
from .notification_models import Notification, OutboxEvent
from .outbox import handler


def _members(db: Session, project_id: str, *roles: str) -> list[str]:
    from .identity_models import ProjectMembership

    return list(db.scalars(select(ProjectMembership.user_id).where(
        ProjectMembership.project_id == project_id, ProjectMembership.role.in_(roles),
        ProjectMembership.membership_status == "ACTIVE")))


def _deliver(db: Session, event: OutboxEvent, recipients: list[str], *, title: str, body: str | None = None,
             link: str | None = None, exclude: str | None = None) -> int:
    rows: list[dict[str, object]] = [{"recipient_id": r, "project_id": event.project_id, "event_id": event.event_id,
             "kind": event.event_type, "title": title[:300], "body": body, "link": link}
            for r in dict.fromkeys(recipients) if r and r != exclude]
    if not rows:
        return 0
    from .models import uuid_string

    for row in rows:
        row["notification_id"] = uuid_string()
        row["created_at"] = utcnow()
    db.execute(insert(Notification).values(rows).on_conflict_do_nothing(
        constraint="uq_notification_event_recipient"))
    return len(rows)


@handler("escalation.raised")
def _escalation_raised(db: Session, event: OutboxEvent) -> None:
    p = event.payload
    assert event.project_id is not None
    _deliver(db, event, _members(db, event.project_id, p["tier"]), exclude=p.get("raised_by"),
             title=f"{p.get('headline', 'New escalation')}: {p.get('subject', '')}",
             link=f"/projects/{event.project_id}/inbox")


@handler("escalation.changed")
def _escalation_changed(db: Session, event: OutboxEvent) -> None:
    p = event.payload
    _deliver(db, event, [p["raised_by"]], exclude=p.get("actor_id"),
             title=f"Your {p.get('kind', 'escalation').lower().replace('_', ' ')} is now {p['state'].lower()}",
             body=p.get("note"), link=f"/projects/{event.project_id}/inbox")


@handler("budget.alert")
def _budget_alert(db: Session, event: OutboxEvent) -> None:
    p = event.payload
    assert event.project_id is not None
    _deliver(db, event, _members(db, event.project_id, "OWNER", "ADMIN"),
             title=f"{p.get('percent_used')}% of the monthly token budget used",
             body=f"{p.get('central_tokens_used')} of {p.get('monthly_token_budget')} central tokens in {p.get('month')}.")


@handler("task.failed")
def _task_failed(db: Session, event: OutboxEvent) -> None:
    p = event.payload
    assert event.project_id is not None
    task = db.get(Task, p["task_id"]) if p.get("task_id") else None
    recipients = ([task.user_id] if task else []) + _members(db, event.project_id, "ADMIN")
    _deliver(db, event, recipients, title=f"Step failed: {p.get('title', 'a task step')}",
             body=p.get("reason"), link=f"/tasks/{p.get('task_id')}" if p.get("task_id") else None)


@handler("review.decided")
def _review_decided(db: Session, event: OutboxEvent) -> None:
    p = event.payload
    task = db.get(Task, p["task_id"])
    if task is None:
        return
    _deliver(db, event, [task.user_id], exclude=p.get("actor_user_id"),
             title=f"Review {p['decision'].lower()}: {p.get('object_type', 'change').lower()}",
             body=p.get("reason"), link=f"/tasks/{p['task_id']}")


# ===================================================================== API
router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])


def _view(n: Notification) -> dict:
    return {"notification_id": n.notification_id, "project_id": n.project_id, "kind": n.kind, "title": n.title,
            "body": n.body, "link": n.link, "created_at": n.created_at.isoformat(),
            "read_at": n.read_at.isoformat() if n.read_at else None}


@router.get("")
def list_notifications(unread_only: bool = False, limit: int = 50,
                       principal: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> dict:
    limit = max(1, min(limit, 200))
    query = select(Notification).where(Notification.recipient_id == principal.user_id)
    if unread_only:
        query = query.where(Notification.read_at.is_(None))
    rows = db.scalars(query.order_by(Notification.created_at.desc()).limit(limit)).all()
    unread = db.scalar(select(func.count()).select_from(Notification).where(
        Notification.recipient_id == principal.user_id, Notification.read_at.is_(None))) or 0
    return {"unread": unread, "items": [_view(n) for n in rows]}


@router.post("/{notification_id}/read")
def mark_read(notification_id: str, principal: Principal = Depends(current_principal),
              db: Session = Depends(get_db)) -> dict:
    row = db.get(Notification, notification_id)
    if row is None or row.recipient_id != principal.user_id:
        raise HTTPException(404, "NOT_FOUND")  # never confirm another user's notification exists
    if row.read_at is None:
        row.read_at = utcnow()
        db.commit()
    return _view(row)


@router.post("/read-all")
def mark_all_read(principal: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> dict:
    result = db.execute(update(Notification).where(Notification.recipient_id == principal.user_id,
                                                   Notification.read_at.is_(None)).values(read_at=utcnow()))
    db.commit()
    return {"marked": getattr(result, "rowcount", 0) or 0}
