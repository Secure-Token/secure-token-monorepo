"""Transactional outbox and in-app notifications.

``core_outbox`` rows are written in the same transaction as the change they describe, so an event exists if and
only if the change committed. A dispatcher (the worker loop) delivers each event at least once; handlers are
idempotent. ``notification`` is one in-app message per (event, recipient): the unique key makes a redelivered
event harmless.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import utcnow, uuid_string


class OutboxEvent(Base):
    __tablename__ = "core_outbox"
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("project.project_id"))
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dead_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (
        Index("ix_core_outbox_pending", "available_at", postgresql_where="dispatched_at IS NULL AND dead_at IS NULL"),
    )


class Notification(Base):
    __tablename__ = "notification"
    notification_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    recipient_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    project_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("project.project_id"))
    event_id: Mapped[str] = mapped_column(String(36), nullable=False)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    body: Mapped[str | None] = mapped_column(Text)
    link: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("event_id", "recipient_id", name="uq_notification_event_recipient"),
        Index("ix_notification_recipient", "recipient_id", "read_at", "created_at"),
    )
