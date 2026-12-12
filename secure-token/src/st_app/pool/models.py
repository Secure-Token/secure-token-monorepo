"""External Insurance Provider (simulated Pool) persistence — child 16 §16.13 / §A / §E.

Every provider-owned row carries provider_org_id; children reference parents by the composite
(provider_org_id, id) key so a row can never point into another tenant. PostgreSQL RLS with
FORCE ROW LEVEL SECURITY is applied by migration c7a1e5d2f903. All simulated amounts are
NUMERIC with an is_simulated = TRUE check. Ledger, decisions, transitions and audit are
append-only (no UPDATE/DELETE grant for the provider role + triggers).

Naming: child 16 calls two entities ``claim`` and ``claim_appeal``. Those names are occupied by
the deprecated Core-side legacy tables, and applied migrations may not be rewritten, so the
canonical tables are ``pool_claim`` and ``pool_claim_appeal`` (deviation DEV-POOL-01).
"""
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from ..database import Base
from ..models import utcnow, uuid_string

# Two human roles: the OWNER runs the pool (policies, claims, appeals, reserves, integrations, users) and the
# CLAIMANT files claims, follows them and appeals. Two service roles are machines, never people.
HUMAN_ROLES = ("PROVIDER_ORG_OWNER", "CLAIMANT")
SERVICE_ROLES = ("INTEGRATION_SERVICE", "SYSTEM_LEDGER")
PROVIDER_ROLES = HUMAN_ROLES + SERVICE_ROLES
# The duties the owner holds. They are no longer granted to anyone; the service code still names them, so an
# owner's role set is expanded to include them (auth.active_roles).
OWNER_DUTIES = ("POOL_ADMIN", "POLICY_AUTHOR", "POLICY_APPROVER", "CLAIM_REVIEWER", "SENIOR_REVIEWER", "POOL_AUDITOR")
CLAIM_STATES = (
    "SUBMITTED", "EVIDENCE_VALIDATING", "REJECTED", "EVIDENCE_ONLY", "MANUAL_REVIEW",
    "REVIEW_QUEUE_UNASSIGNED", "MORE_INFO_REQUESTED", "ESCALATED", "AUTO_APPROVED", "MANUALLY_APPROVED",
    "WITHHELD", "SETTLEMENT_PENDING", "SETTLED", "SETTLEMENT_BLOCKED", "APPEAL_OPEN", "APPEAL_REVIEW",
    "APPEAL_UPHELD", "APPEAL_CHANGED", "APPEAL_PARTIAL", "APPEAL_DISMISSED", "WITHDRAWN",
)
TERMINAL_CLAIM_STATES = (
    "REJECTED", "EVIDENCE_ONLY", "SETTLED", "WITHHELD", "APPEAL_UPHELD", "APPEAL_CHANGED",
    "APPEAL_PARTIAL", "APPEAL_DISMISSED", "WITHDRAWN",
)
POLICY_STATES = ("DRAFT", "SUBMITTED", "APPROVED", "ACTIVE", "DISABLED", "SUPERSEDED")
MONEY = Numeric(24, 6)
MONEY_PRECISE = Numeric(24, 12)
SCORE = Numeric(6, 3)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _tenant_fk(columns: list[str], parent: str, parent_columns: list[str], name: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(["provider_org_id", *columns],
                                [f"{parent}.provider_org_id", *[f"{parent}.{c}" for c in parent_columns]],
                                name=name)


def _tenant_unique(table: str, column: str) -> UniqueConstraint:
    return UniqueConstraint("provider_org_id", column, name=f"uq_{table}_tenant_{column}")


class ProviderOrganization(Base):
    __tablename__ = "provider_organization"
    provider_org_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    legal_country: Mapped[str] = mapped_column(String(2), nullable=False)
    processing_region: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE")
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        CheckConstraint(_in("status", ("ACTIVE", "DISABLED")), name="ck_provider_org_status"),
        CheckConstraint("is_simulated = TRUE", name="ck_provider_org_simulated"),
    )


class ProviderUser(Base):
    __tablename__ = "provider_user"
    provider_user_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    email: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    user_kind: Mapped[str] = mapped_column(String(8), nullable=False, default="HUMAN")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        _tenant_unique("provider_user", "provider_user_id"),
        ForeignKeyConstraint(["provider_org_id"], ["provider_organization.provider_org_id"],
                             name="fk_provider_user_org"),
        CheckConstraint(_in("user_kind", ("HUMAN", "SERVICE")), name="ck_provider_user_kind"),
        CheckConstraint(_in("status", ("ACTIVE", "SUSPENDED", "CLOSED")), name="ck_provider_user_status"),
    )


class ProviderCredential(Base):
    __tablename__ = "provider_credential"
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    provider_user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    password_hash: Mapped[str | None] = mapped_column(Text)  # NULL for service identities
    service_token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    totp_secret_encrypted: Mapped[str | None] = mapped_column(Text)
    totp_enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        _tenant_fk(["provider_user_id"], "provider_user", ["provider_user_id"], "fk_provider_credential_user"),
        CheckConstraint("(password_hash IS NULL) <> (service_token_hash IS NULL)",
                        name="ck_provider_credential_one_kind"),
    )


class ProviderSession(Base):
    __tablename__ = "provider_session"
    session_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    provider_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    csrf_token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    audience: Mapped[str] = mapped_column(String(16), nullable=False, default="PROVIDER")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    idle_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    absolute_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        _tenant_fk(["provider_user_id"], "provider_user", ["provider_user_id"], "fk_provider_session_user"),
        CheckConstraint("audience = 'PROVIDER'", name="ck_provider_session_audience"),
    )


class ProviderMembership(Base):
    __tablename__ = "provider_membership"
    membership_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    provider_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        _tenant_fk(["provider_user_id"], "provider_user", ["provider_user_id"], "fk_provider_membership_user"),
        UniqueConstraint("provider_org_id", "provider_user_id", name="uq_provider_membership_user"),
        CheckConstraint(_in("status", ("ACTIVE", "SUSPENDED", "REMOVED")), name="ck_provider_membership_status"),
    )


class ProviderRoleGrant(Base):
    __tablename__ = "provider_role_grant"
    grant_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    provider_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    scope_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    granted_by: Mapped[str | None] = mapped_column(String(36))
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        _tenant_fk(["provider_user_id"], "provider_user", ["provider_user_id"], "fk_provider_grant_user"),
        # Retired roles survive only on revoked rows (history); live grants are the two human or two service roles.
        CheckConstraint(f"{_in('role', PROVIDER_ROLES + OWNER_DUTIES)} AND "
                        f"(revoked_at IS NOT NULL OR {_in('role', PROVIDER_ROLES)})", name="ck_provider_grant_role"),
        Index("ix_provider_grant_user_active", "provider_org_id", "provider_user_id", "role"),
    )


class ProviderIntegration(Base):
    __tablename__ = "provider_integration"
    integration_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    core_issuer: Mapped[str] = mapped_column(String(128), nullable=False)
    client_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    allowed_project_refs: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    schema_versions: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    scopes: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    callback_url: Mapped[str | None] = mapped_column(Text)
    processing_region: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING")
    provider_owner_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    core_owner_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        _tenant_unique("provider_integration", "integration_id"),
        ForeignKeyConstraint(["provider_org_id"], ["provider_organization.provider_org_id"],
                             name="fk_provider_integration_org"),
        CheckConstraint(_in("status", ("PENDING", "ACTIVE", "REVOKED")), name="ck_provider_integration_status"),
    )


class ProviderSigningKey(Base):
    """Public keys only. CORE_EXPORT = Core's export-verification key; CALLBACK = provider's own."""
    __tablename__ = "provider_signing_key"
    # Surrogate key: one Core key id may legitimately be registered by several tenants/integrations.
    signing_key_row_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    key_id: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    integration_id: Mapped[str] = mapped_column(String(36), nullable=False)
    purpose: Mapped[str] = mapped_column(String(16), nullable=False)
    algorithm: Mapped[str] = mapped_column(String(16), nullable=False, default="Ed25519")
    public_key: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE")
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("provider_org_id", "integration_id", "key_id", name="uq_provider_key_integration_key"),
        _tenant_fk(["integration_id"], "provider_integration", ["integration_id"], "fk_provider_key_integration"),
        CheckConstraint(_in("purpose", ("CORE_EXPORT", "CALLBACK")), name="ck_provider_key_purpose"),
        CheckConstraint(_in("status", ("ACTIVE", "RETIRING", "RETIRED", "REVOKED")), name="ck_provider_key_status"),
        CheckConstraint("algorithm = 'Ed25519'", name="ck_provider_key_algorithm"),
    )


class EvidenceExport(Base):
    """Verified export metadata. The payload itself lives in pool_claim_evidence (retention)."""
    __tablename__ = "evidence_export"
    export_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    integration_id: Mapped[str] = mapped_column(String(36), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(32), nullable=False)
    issuer: Mapped[str] = mapped_column(String(128), nullable=False)
    audience: Mapped[str] = mapped_column(String(36), nullable=False)
    nonce: Mapped[str] = mapped_column(String(64), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    key_id: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    signature: Mapped[str] = mapped_column(Text, nullable=False)
    claimant_binding_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    task_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    project_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    consent_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    verification_status: Mapped[str] = mapped_column(String(16), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        _tenant_unique("evidence_export", "export_id"),
        _tenant_fk(["integration_id"], "provider_integration", ["integration_id"], "fk_evidence_export_integration"),
        # Nonce unique per issuer + audience (child 16 §E): replay is rejected by the database too.
        UniqueConstraint("issuer", "audience", "nonce", name="uq_evidence_export_nonce"),
        CheckConstraint("verification_status = 'VERIFIED'", name="ck_evidence_export_verified_only"),
    )


class ProviderPolicy(Base):
    __tablename__ = "provider_policy"
    policy_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    created_by: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        _tenant_unique("provider_policy", "policy_id"),
        UniqueConstraint("provider_org_id", "name", name="uq_provider_policy_name"),
    )


class ProviderPolicyVersion(Base):
    __tablename__ = "provider_policy_version"
    policy_version_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    policy_id: Mapped[str] = mapped_column(String(36), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="DRAFT")
    config_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    policy_hash: Mapped[str | None] = mapped_column(String(64))
    author_id: Mapped[str] = mapped_column(String(36), nullable=False)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approver_id: Mapped[str | None] = mapped_column(String(36))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    activated_by: Mapped[str | None] = mapped_column(String(36))
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    effective_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        _tenant_unique("provider_policy_version", "policy_version_id"),
        _tenant_fk(["policy_id"], "provider_policy", ["policy_id"], "fk_policy_version_policy"),
        UniqueConstraint("policy_id", "version_no", name="uq_policy_version_no"),
        CheckConstraint(_in("state", POLICY_STATES), name="ck_policy_version_state"),
        CheckConstraint("state IN ('DRAFT') OR policy_hash IS NOT NULL", name="ck_policy_hash_after_submit"),
        Index("uq_policy_single_active", "provider_org_id", unique=True,
              postgresql_where=text("state = 'ACTIVE'")),
    )


class PolicyRule(Base):
    __tablename__ = "policy_rule"
    rule_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    policy_version_id: Mapped[str] = mapped_column(String(36), nullable=False)
    rule_key: Mapped[str] = mapped_column(String(64), nullable=False)
    rule_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    rule_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    __table_args__ = (
        _tenant_fk(["policy_version_id"], "provider_policy_version", ["policy_version_id"], "fk_policy_rule_version"),
        UniqueConstraint("policy_version_id", "rule_key", name="uq_policy_rule_key"),
    )


class PoolReserve(Base):
    __tablename__ = "pool_reserve"
    reserve_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    client_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    cycle_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    cycle_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    monthly_limit: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    balance: Mapped[Decimal] = mapped_column(MONEY, nullable=False)  # projection of the ledger
    state_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        _tenant_unique("pool_reserve", "reserve_id"),
        UniqueConstraint("provider_org_id", "client_ref", "cycle_start", name="uq_pool_reserve_cycle"),
        CheckConstraint("balance >= 0", name="ck_pool_reserve_non_negative"),
        CheckConstraint("monthly_limit >= 0", name="ck_pool_reserve_limit"),
        CheckConstraint("is_simulated = TRUE", name="ck_pool_reserve_simulated"),
    )


class PoolClaim(Base):
    __tablename__ = "pool_claim"
    claim_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    export_id: Mapped[str] = mapped_column(String(36), nullable=False)
    integration_id: Mapped[str] = mapped_column(String(36), nullable=False)
    claimant_id: Mapped[str] = mapped_column(String(36), nullable=False)
    client_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    task_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_version_id: Mapped[str | None] = mapped_column(String(36))
    policy_hash: Mapped[str | None] = mapped_column(String(64))
    evidence_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[str | None] = mapped_column(String(48))
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="SUBMITTED")
    state_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    reason_code: Mapped[str | None] = mapped_column(String(48))
    score_integrity: Mapped[Decimal | None] = mapped_column(SCORE)
    score_causal: Mapped[Decimal | None] = mapped_column(SCORE)
    score_deterministic: Mapped[Decimal | None] = mapped_column(SCORE)
    score_usage: Mapped[Decimal | None] = mapped_column(SCORE)
    score_total: Mapped[Decimal | None] = mapped_column(SCORE)
    gate_results_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    manual_triggers_json: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    requires_two_person: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    suspicion_flag: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    current_calculation_id: Mapped[str | None] = mapped_column(String(36))
    final_decision_id: Mapped[str | None] = mapped_column(String(36))
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    intent_key: Mapped[str] = mapped_column(String(160), nullable=False)
    task_terminal_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decision_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    settlement_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    __table_args__ = (
        _tenant_unique("pool_claim", "claim_id"),
        _tenant_fk(["export_id"], "evidence_export", ["export_id"], "fk_pool_claim_export"),
        _tenant_fk(["claimant_id"], "provider_user", ["provider_user_id"], "fk_pool_claim_claimant"),
        UniqueConstraint("provider_org_id", "idempotency_key", name="uq_pool_claim_idempotency"),
        # One claim per task + policy version + claimant intent (child 16 §2).
        UniqueConstraint("provider_org_id", "intent_key", name="uq_pool_claim_intent"),
        CheckConstraint(_in("status", CLAIM_STATES), name="ck_pool_claim_status"),
        CheckConstraint("is_simulated = TRUE", name="ck_pool_claim_simulated"),
        Index("ix_pool_claim_tenant_status", "provider_org_id", "status"),
    )


class PoolClaimTransition(Base):
    __tablename__ = "pool_claim_transition"
    transition_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    claim_id: Mapped[str] = mapped_column(String(36), nullable=False)
    from_state: Mapped[str | None] = mapped_column(String(32))
    to_state: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(36), nullable=False)
    state_version: Mapped[int] = mapped_column(Integer, nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(48))
    policy_hash: Mapped[str | None] = mapped_column(String(64))
    evidence_hash: Mapped[str | None] = mapped_column(String(64))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        _tenant_fk(["claim_id"], "pool_claim", ["claim_id"], "fk_claim_transition_claim"),
        UniqueConstraint("claim_id", "state_version", name="uq_claim_transition_version"),
    )


class PoolClaimEvidence(Base):
    """Evidence payload store; purged by the retention worker (tombstone keeps the hash)."""
    __tablename__ = "pool_claim_evidence"
    evidence_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    export_id: Mapped[str] = mapped_column(String(36), nullable=False)
    claim_id: Mapped[str | None] = mapped_column(String(36))
    evidence_kind: Mapped[str] = mapped_column(String(24), nullable=False)
    # none_as_null: a purge must store SQL NULL (tombstone), not the JSON literal null.
    content_json: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    submitted_by: Mapped[str] = mapped_column(String(36), nullable=False)
    retention_state: Mapped[str] = mapped_column(String(16), nullable=False, default="RETAINED")
    purge_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        _tenant_fk(["export_id"], "evidence_export", ["export_id"], "fk_claim_evidence_export"),
        CheckConstraint(_in("evidence_kind", ("EXPORT_PAYLOAD", "INFO_RESPONSE", "APPEAL_EVIDENCE")),
                        name="ck_claim_evidence_kind"),
        CheckConstraint(_in("retention_state", ("RETAINED", "PURGED", "DELETE_BLOCKED")),
                        name="ck_claim_evidence_retention"),
        CheckConstraint("(retention_state = 'PURGED') = (content_json IS NULL)", name="ck_claim_evidence_tombstone"),
    )


class PoolClaimAssignment(Base):
    __tablename__ = "claim_assignment"
    assignment_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    claim_id: Mapped[str] = mapped_column(String(36), nullable=False)
    appeal_id: Mapped[str | None] = mapped_column(String(36))
    reviewer_id: Mapped[str] = mapped_column(String(36), nullable=False)
    role_snapshot: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="OPEN")
    assigned_by: Mapped[str] = mapped_column(String(36), nullable=False)
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        _tenant_fk(["claim_id"], "pool_claim", ["claim_id"], "fk_assignment_claim"),
        _tenant_fk(["reviewer_id"], "provider_user", ["provider_user_id"], "fk_assignment_reviewer"),
        CheckConstraint(_in("status", ("OPEN", "IN_REVIEW", "COMPLETED", "REVOKED")), name="ck_assignment_status"),
        Index("ix_assignment_reviewer_open", "provider_org_id", "reviewer_id", "status"),
    )


class PoolClaimInvestigation(Base):
    __tablename__ = "claim_investigation"
    investigation_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    claim_id: Mapped[str] = mapped_column(String(36), nullable=False)
    opened_by: Mapped[str] = mapped_column(String(36), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="OPEN")
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        _tenant_unique("claim_investigation", "investigation_id"),
        _tenant_fk(["claim_id"], "pool_claim", ["claim_id"], "fk_investigation_claim"),
        CheckConstraint(_in("status", ("OPEN", "CLOSED")), name="ck_investigation_status"),
    )


class PoolClaimFinding(Base):
    __tablename__ = "claim_finding"
    finding_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    investigation_id: Mapped[str] = mapped_column(String(36), nullable=False)
    category: Mapped[str] = mapped_column(String(16), nullable=False)
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_refs: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    author_id: Mapped[str] = mapped_column(String(36), nullable=False)
    author_type: Mapped[str] = mapped_column(String(16), nullable=False, default="HUMAN")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        _tenant_fk(["investigation_id"], "claim_investigation", ["investigation_id"], "fk_finding_investigation"),
        CheckConstraint(_in("category", ("MODEL", "USER", "TOOLING", "CONTEXT", "UNKNOWN")),
                        name="ck_finding_category"),
        # AI_ASSISTANT may draft cited notes; it is never a deciding author type.
        CheckConstraint(_in("author_type", ("HUMAN", "AI_ASSISTANT")), name="ck_finding_author_type"),
    )


class PoolClaimCalculation(Base):
    __tablename__ = "claim_calculation"
    calculation_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    claim_id: Mapped[str] = mapped_column(String(36), nullable=False)
    policy_version_id: Mapped[str] = mapped_column(String(36), nullable=False)
    policy_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    formula_version: Mapped[str] = mapped_column(String(32), nullable=False)
    input_evidence_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    rate_card_version: Mapped[str] = mapped_column(String(64), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    eligible_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    credit_quantity: Mapped[int] = mapped_column(BigInteger, nullable=False)
    raw_debit: Mapped[Decimal] = mapped_column(MONEY_PRECISE, nullable=False)
    reserve_debit: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    calculation_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    supersedes_calculation_id: Mapped[str | None] = mapped_column(String(36))
    created_by: Mapped[str] = mapped_column(String(36), nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        _tenant_unique("claim_calculation", "calculation_id"),
        _tenant_fk(["claim_id"], "pool_claim", ["claim_id"], "fk_calculation_claim"),
        CheckConstraint("eligible_tokens >= 0 AND credit_quantity >= 0 AND reserve_debit >= 0",
                        name="ck_calculation_non_negative"),
        CheckConstraint("is_simulated = TRUE", name="ck_calculation_simulated"),
    )


class PoolClaimCalculationLine(Base):
    __tablename__ = "claim_calculation_line"
    line_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    calculation_id: Mapped[str] = mapped_column(String(36), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    call_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    token_category: Mapped[str] = mapped_column(String(32), nullable=False)
    tokens: Mapped[int] = mapped_column(BigInteger, nullable=False)
    eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    exclusion_reason: Mapped[str | None] = mapped_column(String(48))
    rate_per_million: Mapped[Decimal | None] = mapped_column(MONEY_PRECISE)
    cost: Mapped[Decimal] = mapped_column(MONEY_PRECISE, nullable=False)
    __table_args__ = (
        _tenant_fk(["calculation_id"], "claim_calculation", ["calculation_id"], "fk_calc_line_calculation"),
        UniqueConstraint("calculation_id", "ordinal", name="uq_calc_line_ordinal"),
    )


class PoolClaimDecision(Base):
    """Votes and final decisions for claims (append-only)."""
    __tablename__ = "claim_decision"
    decision_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    claim_id: Mapped[str] = mapped_column(String(36), nullable=False)
    decision_kind: Mapped[str] = mapped_column(String(8), nullable=False)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False)
    decided_by: Mapped[str] = mapped_column(String(36), nullable=False)
    decider_type: Mapped[str] = mapped_column(String(16), nullable=False)
    role_snapshot: Mapped[str] = mapped_column(String(32), nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_refs: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    excluded_call_refs: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    calculation_id: Mapped[str | None] = mapped_column(String(36))
    policy_hash: Mapped[str | None] = mapped_column(String(64))
    evidence_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    calculation_hash: Mapped[str | None] = mapped_column(String(64))
    claim_state_version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        _tenant_unique("claim_decision", "decision_id"),
        _tenant_fk(["claim_id"], "pool_claim", ["claim_id"], "fk_decision_claim"),
        CheckConstraint(_in("decision_kind", ("VOTE", "FINAL")), name="ck_decision_kind"),
        CheckConstraint(_in("outcome", ("APPROVE", "PARTIAL_APPROVE", "REJECT", "WITHHOLD")),
                        name="ck_decision_outcome"),
        # The policy engine may decide; an AI assistant never may (child 16 EXT-POOL-012).
        CheckConstraint(_in("decider_type", ("HUMAN", "POLICY_ENGINE")), name="ck_decision_decider_type"),
        # A reviewer votes once per claim decision round (duplicate reviewer rejected).
        Index("uq_claim_vote_once", "claim_id", "decided_by", "claim_state_version", unique=True,
              postgresql_where=text("decision_kind = 'VOTE'")),
    )


class PoolClaimAppeal(Base):
    __tablename__ = "pool_claim_appeal"
    appeal_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    claim_id: Mapped[str] = mapped_column(String(36), nullable=False)
    original_decision_id: Mapped[str] = mapped_column(String(36), nullable=False)
    original_calculation_hash: Mapped[str | None] = mapped_column(String(64))
    policy_version_id: Mapped[str] = mapped_column(String(36), nullable=False)
    grounds: Mapped[str] = mapped_column(Text, nullable=False)
    new_evidence_ids: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    submitted_by: Mapped[str] = mapped_column(String(36), nullable=False)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="APPEAL_REVIEW")
    state_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    __table_args__ = (
        _tenant_unique("pool_claim_appeal", "appeal_id"),
        _tenant_fk(["claim_id"], "pool_claim", ["claim_id"], "fk_appeal_claim"),
        UniqueConstraint("provider_org_id", "idempotency_key", name="uq_appeal_idempotency"),
        CheckConstraint(_in("status", ("APPEAL_REVIEW", "ESCALATED", "RETURNED_FOR_INFORMATION", "UPHELD",
                                       "CHANGED", "PARTIALLY_CHANGED", "DISMISSED_DUPLICATE")),
                        name="ck_appeal_status"),
    )


class AppealDecision(Base):
    __tablename__ = "appeal_decision"
    appeal_decision_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    appeal_id: Mapped[str] = mapped_column(String(36), nullable=False)
    decision_kind: Mapped[str] = mapped_column(String(8), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    decided_by: Mapped[str] = mapped_column(String(36), nullable=False)
    role_snapshot: Mapped[str] = mapped_column(String(32), nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    changed_outcome: Mapped[str | None] = mapped_column(String(24))
    excluded_call_refs: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    appeal_state_version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        _tenant_fk(["appeal_id"], "pool_claim_appeal", ["appeal_id"], "fk_appeal_decision_appeal"),
        CheckConstraint(_in("decision_kind", ("VOTE", "FINAL")), name="ck_appeal_decision_kind"),
        CheckConstraint(_in("outcome", ("UPHELD", "CHANGED", "PARTIALLY_CHANGED", "RETURNED_FOR_INFORMATION",
                                        "DISMISSED_DUPLICATE")), name="ck_appeal_decision_outcome"),
        Index("uq_appeal_vote_once", "appeal_id", "decided_by", "appeal_state_version", unique=True,
              postgresql_where=text("decision_kind = 'VOTE'")),
    )


class SimulatedLedgerEntry(Base):
    __tablename__ = "simulated_ledger_entry"
    entry_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    reserve_id: Mapped[str] = mapped_column(String(36), nullable=False)
    account: Mapped[str] = mapped_column(String(16), nullable=False)
    entry_type: Mapped[str] = mapped_column(String(32), nullable=False)
    claim_id: Mapped[str | None] = mapped_column(String(36))
    claimant_id: Mapped[str | None] = mapped_column(String(36))
    decision_id: Mapped[str | None] = mapped_column(String(36))
    calculation_id: Mapped[str | None] = mapped_column(String(36))
    reserve_delta: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=Decimal(0))
    credit_delta: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    correlation_key: Mapped[str] = mapped_column(String(200), nullable=False)
    compensates_entry_id: Mapped[str | None] = mapped_column(String(36))
    policy_hash: Mapped[str | None] = mapped_column(String(64))
    evidence_hash: Mapped[str | None] = mapped_column(String(64))
    calculation_hash: Mapped[str | None] = mapped_column(String(64))
    posted_by: Mapped[str] = mapped_column(String(36), nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        _tenant_fk(["reserve_id"], "pool_reserve", ["reserve_id"], "fk_ledger_reserve"),
        CheckConstraint(_in("account", ("RESERVE", "CLAIMANT_CREDIT")), name="ck_ledger_account"),
        CheckConstraint(_in("entry_type", ("FUNDING", "SETTLEMENT_DEBIT", "SETTLEMENT_CREDIT",
                                           "ADJUSTMENT_DEBIT", "ADJUSTMENT_CREDIT", "COMPENSATING_REVERSAL",
                                           "CYCLE_EXPIRY")), name="ck_ledger_entry_type"),
        CheckConstraint("is_simulated = TRUE", name="ck_ledger_simulated"),
        CheckConstraint("(account = 'RESERVE' AND credit_delta = 0) OR "
                        "(account = 'CLAIMANT_CREDIT' AND reserve_delta = 0 AND claimant_id IS NOT NULL)",
                        name="ck_ledger_account_shape"),
        Index("ix_ledger_reserve", "provider_org_id", "reserve_id"),
        Index("ix_ledger_claim", "provider_org_id", "claim_id"),
    )


class ClaimantCreditAccount(Base):
    """Cached projection of a claimant's simulated, non-transferable ST credits."""
    __tablename__ = "claimant_credit_account"
    provider_org_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    claimant_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    credit_balance: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    __table_args__ = (
        _tenant_fk(["claimant_id"], "provider_user", ["provider_user_id"], "fk_credit_account_claimant"),
        CheckConstraint("credit_balance >= 0", name="ck_credit_account_non_negative"),
        CheckConstraint("is_simulated = TRUE", name="ck_credit_account_simulated"),
    )


class ProviderAuditEvent(Base):
    __tablename__ = "provider_audit_event"
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(36))
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(64))
    result_code: Mapped[str] = mapped_column(String(48), nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(64))
    state_version: Mapped[int | None] = mapped_column(Integer)
    policy_hash: Mapped[str | None] = mapped_column(String(64))
    evidence_hash: Mapped[str | None] = mapped_column(String(64))
    metadata_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (Index("ix_provider_audit_tenant_time", "provider_org_id", "occurred_at"),
                      Index("ix_provider_audit_actor_action", "provider_org_id", "actor_id", "action", "occurred_at"))


class ProviderOutboxEvent(Base):
    __tablename__ = "provider_outbox_event"
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    integration_id: Mapped[str] = mapped_column(String(36), nullable=False)
    claim_id: Mapped[str] = mapped_column(String(36), nullable=False)
    state_version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    decision_id: Mapped[str | None] = mapped_column(String(36))
    policy_version_id: Mapped[str | None] = mapped_column(String(36))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    delivery_status: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_error_code: Mapped[str | None] = mapped_column(String(48))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        _tenant_fk(["claim_id"], "pool_claim", ["claim_id"], "fk_outbox_claim"),
        UniqueConstraint("claim_id", "state_version", name="uq_outbox_claim_version"),
        CheckConstraint(_in("delivery_status", ("PENDING", "DELIVERED", "DELIVERY_FAILED")),
                        name="ck_outbox_delivery_status"),
        Index("ix_outbox_due", "delivery_status", "next_attempt_at"),
    )


class CallbackDelivery(Base):
    __tablename__ = "callback_delivery"
    delivery_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider_org_id: Mapped[str] = mapped_column(String(36), nullable=False)
    event_id: Mapped[str] = mapped_column(String(36), nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False)
    retry_after_seconds: Mapped[int | None] = mapped_column(Integer)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (UniqueConstraint("event_id", "attempt_no", name="uq_callback_delivery_attempt"),)


class ProviderIdempotencyRecord(Base):
    __tablename__ = "provider_idempotency_record"
    provider_org_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    actor_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


TENANT_TABLES = (
    "provider_organization", "provider_user", "provider_credential", "provider_session", "provider_membership",
    "provider_role_grant", "provider_integration", "provider_signing_key", "evidence_export", "provider_policy",
    "provider_policy_version", "policy_rule", "pool_reserve", "pool_claim", "pool_claim_transition",
    "pool_claim_evidence", "claim_assignment", "claim_investigation", "claim_finding", "claim_calculation",
    "claim_calculation_line", "claim_decision", "pool_claim_appeal", "appeal_decision", "simulated_ledger_entry",
    "claimant_credit_account", "provider_audit_event", "provider_outbox_event", "callback_delivery",
    "provider_idempotency_record",
)
# No UPDATE/DELETE for the provider role (plus triggers): history is append-only.
APPEND_ONLY_TABLES = (
    "pool_claim_transition", "claim_decision", "appeal_decision", "simulated_ledger_entry", "claim_calculation",
    "claim_calculation_line", "provider_audit_event", "callback_delivery", "policy_rule",
)
# Tables the provider role may DELETE from: none. Evidence purge nulls content (tombstone) instead.
