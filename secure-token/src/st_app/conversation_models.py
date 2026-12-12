"""Stored chat threads: one workspace thread per person per project, and one shared thread per task."""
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


class Conversation(Base):
    __tablename__ = "conversation"
    conversation_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    owner_user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("user_account.user_id"))
    task_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("task.task_id"))
    last_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        CheckConstraint("kind IN ('WORKSPACE','TASK')", name="ck_conversation_kind"),
        CheckConstraint("(kind = 'WORKSPACE' AND owner_user_id IS NOT NULL AND task_id IS NULL) OR "
                        "(kind = 'TASK' AND task_id IS NOT NULL)", name="ck_conversation_scope"),
    )


class ConversationMessage(Base):
    __tablename__ = "conversation_message"
    message_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    conversation_id: Mapped[str] = mapped_column(String(36), ForeignKey("conversation.conversation_id"),
                                                 nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    author_id: Mapped[str | None] = mapped_column(String(36))
    text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    task_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("task.task_id"))
    model_call_id: Mapped[str | None] = mapped_column(String(36))
    meta_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        UniqueConstraint("conversation_id", "seq", name="uq_conversation_message_seq"),
        CheckConstraint("role IN ('user','assistant','event')", name="ck_conversation_message_role"),
    )
