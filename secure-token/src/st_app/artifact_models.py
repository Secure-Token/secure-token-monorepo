"""Child 07 selective artifact generation: decision manifest, decision items and bound, immutable artifacts."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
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

ARTIFACT_TYPES = ("PRD", "UX_JOURNEY", "ADR", "SECURITY_DECISION", "API_CONTRACT", "DATA_CONTRACT",
                  "IMPLEMENTATION_PLAN", "TEST_PLAN", "RUNBOOK", "DOCUMENT_BRIEF", "NO_ARTIFACT")


class ArtifactDecisionManifest(Base):
    __tablename__ = "artifact_decision_manifest"
    manifest_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    requirement_version_id: Mapped[str] = mapped_column(String(36), ForeignKey("requirement_version.requirement_version_id"),
                                                        nullable=False)
    requirement_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    classifier_version: Mapped[str] = mapped_column(String(32), nullable=False)
    features: Mapped[dict] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="DRAFT")
    manifest_hash: Mapped[str | None] = mapped_column(String(64))
    created_by_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    accepted_by_user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("user_account.user_id"))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (
        CheckConstraint("status IN ('DRAFT','ACCEPTED','SUPERSEDED')", name="ck_artifact_manifest_status"),
        CheckConstraint("status <> 'ACCEPTED' OR (accepted_by_user_id IS NOT NULL AND manifest_hash IS NOT NULL)",
                        name="ck_artifact_manifest_accept"),
    )


class ArtifactDecisionItem(Base):
    __tablename__ = "artifact_decision_item"
    item_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    manifest_id: Mapped[str] = mapped_column(String(36), ForeignKey("artifact_decision_manifest.manifest_id"),
                                             nullable=False)
    artifact_type: Mapped[str] = mapped_column(String(24), nullable=False)
    decision: Mapped[str] = mapped_column(String(8), nullable=False)
    reason_code: Mapped[str] = mapped_column(String(48), nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    mandatory: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    audience: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    sections: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    template_version: Mapped[str] = mapped_column(String(16), nullable=False)
    estimated_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    source: Mapped[str] = mapped_column(String(12), nullable=False, default="CLASSIFIER")
    waived_by_user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("user_account.user_id"))
    waive_reason: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (
        UniqueConstraint("manifest_id", "artifact_type", name="uq_artifact_decision_type"),
        CheckConstraint("decision IN ('GENERATE','SKIP')", name="ck_artifact_decision"),
        CheckConstraint("NOT (mandatory AND decision = 'SKIP')", name="ck_artifact_mandatory_not_skipped"),
        CheckConstraint("source IN ('CLASSIFIER','USER')", name="ck_artifact_decision_source"),
    )


class GeneratedArtifact(Base):
    __tablename__ = "generated_artifact"
    artifact_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    item_id: Mapped[str] = mapped_column(String(36), ForeignKey("artifact_decision_item.item_id"), nullable=False)
    artifact_type: Mapped[str] = mapped_column(String(24), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="DRAFT")
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    requirement_version_id: Mapped[str] = mapped_column(String(36), ForeignKey("requirement_version.requirement_version_id"),
                                                        nullable=False)
    requirement_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("project_snapshot.project_snapshot_id"))
    snapshot_hash: Mapped[str | None] = mapped_column(String(64))
    template_version: Mapped[str] = mapped_column(String(16), nullable=False)
    generator: Mapped[str] = mapped_column(String(32), nullable=False)
    source_refs: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    unresolved: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    content_markdown: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    central_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    local_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reuse_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    supersedes_artifact_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("generated_artifact.artifact_id"))
    change_reason: Mapped[str | None] = mapped_column(String(255))
    created_by_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    accepted_by_user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("user_account.user_id"))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (
        UniqueConstraint("task_id", "artifact_type", "version_no", name="uq_generated_artifact_version"),
        CheckConstraint("status IN ('DRAFT','ACCEPTED','REJECTED','STALE','SUPERSEDED')",
                        name="ck_generated_artifact_status"),
        CheckConstraint("status <> 'ACCEPTED' OR accepted_by_user_id IS NOT NULL", name="ck_generated_artifact_accept"),
    )
