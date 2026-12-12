"""Escalations: reports, appeals and access requests that travel up the role chain.

VIEWER, MEMBER and REVIEWER raise to the project's ADMINs; ADMINs raise to the OWNER. An ADMIN may forward an
item to the OWNER. Every state change is an ``escalation_event`` row (append-only history).
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import utcnow, uuid_string

ESCALATION_KINDS = ("REPORT", "APPEAL", "ACCESS_REQUEST")
ESCALATION_STATES = ("OPEN", "ACKNOWLEDGED", "RESOLVED", "REJECTED", "WITHDRAWN")
ESCALATION_TIERS = ("ADMIN", "OWNER")
ESCALATION_ACTIONS = ("ACKNOWLEDGE", "RESOLVE", "REJECT", "ESCALATE", "WITHDRAW", "COMMENT")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Escalation(Base):
    __tablename__ = "escalation"
    escalation_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    task_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("task.task_id"))
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    raised_by: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    raised_by_role: Mapped[str] = mapped_column(String(16), nullable=False)
    tier: Mapped[str] = mapped_column(String(8), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="OPEN")
    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    target_type: Mapped[str | None] = mapped_column(String(32))
    target_id: Mapped[str | None] = mapped_column(String(64))
    requested_role: Mapped[str | None] = mapped_column(String(16))
    resolution_note: Mapped[str | None] = mapped_column(Text)
    handled_by: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(_in("kind", ESCALATION_KINDS), name="ck_escalation_kind"),
        CheckConstraint(_in("state", ESCALATION_STATES), name="ck_escalation_state"),
        CheckConstraint(_in("tier", ESCALATION_TIERS), name="ck_escalation_tier"),
        Index("ix_escalation_project_tier_state", "project_id", "tier", "state"),
        Index("ix_escalation_raised_by", "raised_by"),
    )


class EscalationEvent(Base):
    __tablename__ = "escalation_event"
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    escalation_id: Mapped[str] = mapped_column(String(36), ForeignKey("escalation.escalation_id"), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(36), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(16), nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    from_state: Mapped[str | None] = mapped_column(String(16))
    to_state: Mapped[str] = mapped_column(String(16), nullable=False)
    from_tier: Mapped[str | None] = mapped_column(String(8))
    to_tier: Mapped[str] = mapped_column(String(8), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    __table_args__ = (Index("ix_escalation_event_escalation", "escalation_id", "created_at"),)


class ReviewComment(Base):
    """A reviewer's inline note on one file (and optionally one line) of a task's change."""
    __tablename__ = "review_comment"
    comment_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    author_id: Mapped[str] = mapped_column(String(36), nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    line: Mapped[int | None] = mapped_column()
    body: Mapped[str] = mapped_column(Text, nullable=False)
    verdict: Mapped[str] = mapped_column(String(16), nullable=False, default="COMMENT")
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    __table_args__ = (
        CheckConstraint("verdict IN ('COMMENT', 'REQUEST_CHANGES', 'APPROVE_FILE')", name="ck_review_comment_verdict"),
        Index("ix_review_comment_task", "task_id", "path"),
    )
