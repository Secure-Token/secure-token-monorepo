"""Local services an owner or admin registered for a project (a dev server, a docs preview)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import utcnow, uuid_string


class ProjectService(Base):
    __tablename__ = "project_service"
    service_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    command: Mapped[list] = mapped_column(JSON, nullable=False)
    working_dir: Mapped[str] = mapped_column(String(512), nullable=False, default=".")
    port: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="STOPPED")
    pid: Mapped[int | None] = mapped_column(Integer)
    exit_code: Mapped[int | None] = mapped_column(Integer)
    created_by_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_project_service_name"),
        CheckConstraint("status IN ('STOPPED','RUNNING','EXITED')", name="ck_project_service_status"),
        CheckConstraint("port IS NULL OR port BETWEEN 1024 AND 65535", name="ck_project_service_port"),
    )
