"""Core identity, membership, agent-grant and audit tables (spec 02, spec 13 §13.5).

The Pool provider identity domain is deliberately separate (see pool/models.py).
"""
from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import utcnow, uuid_string

ACCOUNT_STATUSES = ("INVITED", "ACTIVE", "LOCKED", "SUSPENDED", "CLOSED")
PROJECT_ROLES = ("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")
MEMBERSHIP_STATUSES = ("ACTIVE", "SUSPENDED", "REMOVED")
AGENT_TYPES = (
    "COORDINATOR", "REQUIREMENT_ANALYST", "CONTEXT_CURATOR", "PLANNER",
    "IMPLEMENTER", "TESTER", "REVIEWER", "DOC_GENERATOR",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class AuthCredential(Base):
    __tablename__ = "auth_credential"
    credential_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    hash_algorithm: Mapped[str] = mapped_column(String(24), nullable=False, default="ARGON2ID")
    password_changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    must_rotate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    totp_secret_encrypted: Mapped[str | None] = mapped_column(Text)
    totp_pending_secret_encrypted: Mapped[str | None] = mapped_column(Text)
    totp_enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    __table_args__ = (CheckConstraint("hash_algorithm = 'ARGON2ID'", name="ck_auth_credential_argon2id"),)


class AuthSession(Base):
    __tablename__ = "auth_session"
    session_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    csrf_token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    idle_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    absolute_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reauthenticated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoke_reason: Mapped[str | None] = mapped_column(String(64))
    user_agent_hash: Mapped[str | None] = mapped_column(String(64))
    ip_prefix_hash: Mapped[str | None] = mapped_column(String(64))
    __table_args__ = (
        Index("ix_auth_session_user_active", "user_id", "absolute_expires_at",
              postgresql_where=text("revoked_at IS NULL")),
    )


class AuthLoginEvent(Base):
    __tablename__ = "auth_login_event"
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("user_account.user_id"))
    normalized_email_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ip_prefix_hash: Mapped[str | None] = mapped_column(String(64))
    user_agent_hash: Mapped[str | None] = mapped_column(String(64))
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    __table_args__ = (
        CheckConstraint(_in("outcome", ("SUCCESS", "INVALID_CREDENTIAL", "LOCKED", "INVITE_REQUIRED",
                                        "ACCOUNT_DISABLED", "MFA_REQUIRED", "MFA_INVALID")),
                        name="ck_auth_login_event_outcome"),
        Index("ix_auth_login_event_email_time", "normalized_email_hash", "occurred_at"),
        Index("ix_auth_login_event_ip_time", "ip_prefix_hash", "occurred_at"),
    )


class ProjectMembership(Base):
    __tablename__ = "project_membership"
    membership_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    membership_status: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE")
    invited_by_user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("user_account.user_id"))
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    __table_args__ = (
        UniqueConstraint("project_id", "user_id", name="uq_project_membership_project_user"),
        CheckConstraint(_in("role", PROJECT_ROLES), name="ck_project_membership_role"),
        CheckConstraint(_in("membership_status", MEMBERSHIP_STATUSES), name="ck_project_membership_status"),
        # Exactly one active OWNER per project (child 13 §13.6).
        Index("uq_project_single_active_owner", "project_id", unique=True,
              postgresql_where=text("role = 'OWNER' AND membership_status = 'ACTIVE'")),
        Index("ix_project_membership_project_role_status", "project_id", "role", "membership_status"),
    )


class ProjectInvitation(Base):
    __tablename__ = "project_invitation"
    invitation_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    email_normalized: Mapped[str] = mapped_column(String(320), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    invited_by_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_by_user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("user_account.user_id"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING")
    __table_args__ = (
        CheckConstraint("role IN ('ADMIN', 'REVIEWER', 'MEMBER', 'VIEWER')", name="ck_project_invitation_role_not_owner"),
        CheckConstraint(_in("status", ("PENDING", "ACCEPTED", "REVOKED", "EXPIRED")),
                        name="ck_project_invitation_status"),
        Index("uq_project_invitation_pending_email", "project_id", "email_normalized", unique=True,
              postgresql_where=text("status = 'PENDING'")),
    )


class AgentIdentity(Base):
    __tablename__ = "agent_identity"
    agent_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    agent_name: Mapped[str] = mapped_column(String(128), nullable=False)
    agent_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE")
    created_by_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    # Custom agents: the owner's instructions (typed or an uploaded .md), placed in the agent's prompt. They guide
    # how the agent works; they can never widen its tools, paths or budgets.
    instructions_md: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    __table_args__ = (
        CheckConstraint(_in("agent_type", AGENT_TYPES), name="ck_agent_identity_type"),
        CheckConstraint(_in("status", ("ACTIVE", "PAUSED", "REVOKED", "RETIRED")), name="ck_agent_identity_status"),
        UniqueConstraint("project_id", "agent_id", name="uq_agent_identity_project_agent"),
    )


class AgentGrant(Base):
    __tablename__ = "agent_grant"
    grant_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    agent_id: Mapped[str] = mapped_column(String(36), nullable=False)
    project_id: Mapped[str] = mapped_column(String(36), nullable=False)
    task_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("task.task_id"))
    scopes: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    allowed_tools: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    allowed_paths: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    model_classes: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    central_token_cap: Mapped[int | None] = mapped_column(BigInteger)
    local_token_cap: Mapped[int | None] = mapped_column(BigInteger)
    max_calls: Mapped[int | None] = mapped_column(Integer)
    max_tool_calls: Mapped[int | None] = mapped_column(Integer)
    network_policy: Mapped[str] = mapped_column(String(16), nullable=False, default="NONE")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by_user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("user_account.user_id"))
    grant_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        # Composite same-project reference: a grant can never point at another project's agent.
        ForeignKeyConstraint(
            ["project_id", "agent_id"], ["agent_identity.project_id", "agent_identity.agent_id"],
            name="fk_agent_grant_same_project_agent"),
        Index("ix_agent_grant_project_active", "project_id", "agent_id",
              postgresql_where=text("revoked_at IS NULL")),
    )


class SecurityEvent(Base):
    """Authentication/session/invitation/role/grant/denial events (child 02, 13)."""
    __tablename__ = "security_event"
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(36))
    project_id: Mapped[str | None] = mapped_column(String(36))
    target_type: Mapped[str | None] = mapped_column(String(48))
    target_id: Mapped[str | None] = mapped_column(String(64))
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(64))
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        CheckConstraint(_in("actor_type", ("HUMAN", "AGENT", "SYSTEM", "TOOL", "PROVIDER", "ANONYMOUS")),
                        name="ck_security_event_actor_type"),
        Index("ix_security_event_project_time", "project_id", "occurred_at"),
    )


class AuditEvent(Base):
    """Append-only domain audit (child 13: no free-text secret payloads)."""
    __tablename__ = "audit_event"
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(36))
    project_id: Mapped[str | None] = mapped_column(String(36))
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(48), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(64))
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (Index("ix_audit_event_project_time", "project_id", "occurred_at"),)
