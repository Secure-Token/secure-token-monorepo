"""Child 06 review decisions: append-only, bound to an exact object id + version hash, optimistic sequence."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import utcnow, uuid_string

REVIEW_OBJECTS = ("REQUIREMENT", "SNAPSHOT", "ARTIFACT_DECISION", "PLAN_TASK")
REVIEW_DECISIONS = ("ACCEPT", "REQUEST_CHANGE", "REJECT", "WAIVE", "DEFER", "ESCALATE")


class ReviewDecision(Base):
    __tablename__ = "review_decision"
    decision_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    object_type: Mapped[str] = mapped_column(String(24), nullable=False)
    object_id: Mapped[str] = mapped_column(String(36), nullable=False)
    object_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    item_code: Mapped[str | None] = mapped_column(String(128))
    item_class: Mapped[str | None] = mapped_column(String(48))
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    waiver_scope: Mapped[str | None] = mapped_column(String(255))
    waiver_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    assigned_reviewer_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("user_account.user_id"))
    actor_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(16), nullable=False)
    supersedes_decision_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("review_decision.decision_id"))
    outcome: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (
        UniqueConstraint("object_type", "object_id", "sequence_no", name="uq_review_decision_sequence"),
        CheckConstraint("object_type IN ('REQUIREMENT','SNAPSHOT','ARTIFACT_DECISION','PLAN_TASK')",
                        name="ck_review_object_type"),
        CheckConstraint("decision IN ('ACCEPT','REQUEST_CHANGE','REJECT','WAIVE','DEFER','ESCALATE')",
                        name="ck_review_decision"),
        CheckConstraint("decision <> 'WAIVE' OR (item_code IS NOT NULL AND waiver_scope IS NOT NULL "
                        "AND waiver_expires_at IS NOT NULL AND actor_role IN ('OWNER','ADMIN'))",
                        name="ck_review_waiver"),
        CheckConstraint("decision <> 'ESCALATE' OR assigned_reviewer_id IS NOT NULL", name="ck_review_escalate"),
        CheckConstraint("length(reason) > 0", name="ck_review_reason"),
    )
