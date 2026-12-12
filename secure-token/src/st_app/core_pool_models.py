"""Core side of the Pool boundary (child 13 core_evidence_export*, child 16 §16.6–16.7, §B9).

Core owns: its signing keys (public halves here, private halves in the key directory), the
per-project integration record, explicit consent, the signed bounded export, the callback inbox
(dedupe) and a status-only claim projection. None of these can change task outcomes,
requirements, evaluations or token telemetry.
"""
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import utcnow, uuid_string


class CoreSigningKey(Base):
    __tablename__ = "core_signing_key"
    key_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    algorithm: Mapped[str] = mapped_column(String(16), nullable=False, default="Ed25519")
    public_key: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint("status IN ('ACTIVE', 'RETIRING', 'RETIRED')", name="ck_core_signing_key_status"),
        CheckConstraint("algorithm = 'Ed25519'", name="ck_core_signing_key_algorithm"),
    )


class CorePoolIntegration(Base):
    __tablename__ = "core_pool_integration"
    integration_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)  # the export audience
    provider_integration_id: Mapped[str] = mapped_column(String(36), nullable=False)
    provider_name: Mapped[str] = mapped_column(String(255), nullable=False)
    provider_base_url: Mapped[str] = mapped_column(Text, nullable=False)
    processing_region: Mapped[str] = mapped_column(String(32), nullable=False)
    client_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    callback_public_keys: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    service_token_encrypted: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING")
    simulation_acknowledged: Mapped[bool] = mapped_column(nullable=False, default=False)
    enabled_by_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    core_owner_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # last pool balance the provider reported in a signed callback (the client's reserve for the current cycle)
    reported_reserve_balance: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    reported_reserve_currency: Mapped[str | None] = mapped_column(String(16))
    reported_reserve_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        CheckConstraint("status IN ('PENDING', 'ACTIVE', 'REVOKED')", name="ck_core_pool_integration_status"),
        UniqueConstraint("project_id", "provider_integration_id", name="uq_core_pool_integration_provider"),
    )


class ExportConsent(Base):
    """Explicit consent by the project OWNER and by the claimant (never implied by membership)."""
    __tablename__ = "export_consent"
    consent_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    integration_id: Mapped[str] = mapped_column(String(36), ForeignKey("core_pool_integration.integration_id"),
                                                nullable=False)
    consenter_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    consenter_capacity: Mapped[str] = mapped_column(String(16), nullable=False)
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)
    evidence_categories: Mapped[list] = mapped_column(JSON, nullable=False)
    retention_schedule: Mapped[str] = mapped_column(String(64), nullable=False)
    consent_version: Mapped[str] = mapped_column(String(16), nullable=False)
    consent_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    granted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint("consenter_capacity IN ('PROJECT_OWNER', 'CLAIMANT')", name="ck_export_consent_capacity"),
        CheckConstraint("purpose IN ('CLAIM_ADJUDICATION')", name="ck_export_consent_purpose"),
    )


class CoreEvidenceExport(Base):
    __tablename__ = "core_evidence_export"
    export_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    claimant_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    integration_id: Mapped[str] = mapped_column(String(36), ForeignKey("core_pool_integration.integration_id"),
                                                nullable=False)
    schema_version: Mapped[str] = mapped_column(String(32), nullable=False)
    issuer: Mapped[str] = mapped_column(String(128), nullable=False)
    audience: Mapped[str] = mapped_column(String(36), nullable=False)
    nonce: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    key_id: Mapped[str] = mapped_column(String(64), ForeignKey("core_signing_key.key_id"), nullable=False)
    payload_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    claimant_binding_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    owner_consent_id: Mapped[str] = mapped_column(String(36), ForeignKey("export_consent.consent_id"), nullable=False)
    claimant_consent_id: Mapped[str] = mapped_column(String(36), ForeignKey("export_consent.consent_id"),
                                                     nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="SIGNED")
    delivery_error: Mapped[str | None] = mapped_column(String(64))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        CheckConstraint("status IN ('SIGNED', 'DELIVERED', 'REVOKED', 'EXPIRED')", name="ck_core_export_status"),
        Index("ix_core_export_task", "project_id", "task_id"),
    )
    claim_context: Mapped[dict | None] = mapped_column(JSON)

class CoreEvidenceExportItem(Base):
    __tablename__ = "core_evidence_export_item"
    export_id: Mapped[str] = mapped_column(String(36), ForeignKey("core_evidence_export.export_id"), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    evidence_type: Mapped[str] = mapped_column(String(32), nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    evidence_hash: Mapped[str | None] = mapped_column(String(64))
    permitted_purpose: Mapped[str] = mapped_column(String(32), nullable=False)
    redaction_status: Mapped[str] = mapped_column(String(16), nullable=False)


class PoolCallbackInbox(Base):
    __tablename__ = "pool_callback_inbox"
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    integration_id: Mapped[str] = mapped_column(String(36), ForeignKey("core_pool_integration.integration_id"),
                                                nullable=False)
    claim_ref: Mapped[str] = mapped_column(String(36), nullable=False)
    state_version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PoolClaimStatusProjection(Base):
    """Status-only mirror of a provider claim. Never read by Core outcome/usage logic."""
    __tablename__ = "pool_claim_status_projection"
    claim_ref: Mapped[str] = mapped_column(String(36), primary_key=True)
    integration_id: Mapped[str] = mapped_column(String(36), ForeignKey("core_pool_integration.integration_id"),
                                                nullable=False)
    export_id: Mapped[str | None] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    state_version: Mapped[int] = mapped_column(Integer, nullable=False)
    decision_ref: Mapped[str | None] = mapped_column(String(36))
    credit_quantity: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    settled_credits: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    currency: Mapped[str | None] = mapped_column(String(16))
    reason_code: Mapped[str | None] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
