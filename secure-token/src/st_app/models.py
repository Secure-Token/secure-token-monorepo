import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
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


def utcnow() -> datetime:
    return datetime.now(UTC)


def uuid_string() -> str:
    return str(uuid.uuid4())


class UserAccount(Base):
    __tablename__ = "user_account"
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    # Deprecated: never an authorization source (child 02/13). Kept for history only.
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="USER")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    email: Mapped[str | None] = mapped_column(String(320), unique=True)
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    account_status: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Organization level: exactly one OWNER per deployment. Only the organization owner creates projects and is
    # the OWNER of every project; everyone else reaches a project only through a project membership.
    org_role: Mapped[str] = mapped_column(String(16), nullable=False, default="MEMBER", server_default="MEMBER")


class Project(Base):
    __tablename__ = "project"
    project_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    owner_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    repository_path: Mapped[str] = mapped_column(Text, nullable=False)
    is_authorized: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Lifecycle and spend controls (OWNER archives; OWNER/ADMIN set the monthly central-token cap).
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    archived_by: Mapped[str | None] = mapped_column(String(36))
    monthly_token_budget: Mapped[int | None] = mapped_column(BigInteger)
    budget_alert_percent: Mapped[int] = mapped_column(Integer, default=80, nullable=False)
    budget_alerted_month: Mapped[str | None] = mapped_column(String(7))


class ProjectRevision(Base):
    __tablename__ = "project_revision"
    revision_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    git_head: Mapped[str | None] = mapped_column(String(64))
    dirty_status: Mapped[bool] = mapped_column(Boolean, default=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Task(Base):
    __tablename__ = "task"
    task_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    raw_request: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(String(32), default="CREATED")
    final_outcome: Mapped[str | None] = mapped_column(String(32))
    correction_budget_total: Mapped[int] = mapped_column(Integer, default=3)
    correction_budget_used: Mapped[int] = mapped_column(Integer, default=0)
    max_task_tokens: Mapped[int] = mapped_column(BigInteger, default=100000)
    # Intake intent (intent.py): decides which spec bundle the task gets (FIX/CHANGE spec vs PRD/SDD...).
    task_kind: Mapped[str | None] = mapped_column(String(16))
    intent_confidence: Mapped[float | None] = mapped_column(Float)
    intent_evidence: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RequirementSourceSnapshot(Base):
    __tablename__ = "requirement_source_snapshot"
    source_snapshot_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    parent_snapshot_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("requirement_source_snapshot.source_snapshot_id"))
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    raw_input: Mapped[str] = mapped_column(Text, nullable=False)
    raw_input_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    repository_json: Mapped[dict] = mapped_column(JSON, default=dict)
    source_items_json: Mapped[list] = mapped_column(JSON, default=list)
    snapshot_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    canonicalization: Mapped[str] = mapped_column(String(32), default="JSON_SORTED_V1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (UniqueConstraint("task_id", "version_no"),)


class RequirementsReview(Base):
    __tablename__ = "requirements_review"
    review_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    source_snapshot_id: Mapped[str] = mapped_column(String(36), ForeignKey("requirement_source_snapshot.source_snapshot_id"), nullable=False)
    parent_review_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("requirements_review.review_id"))
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    review_json: Mapped[dict] = mapped_column(JSON, default=dict)
    document_markdown: Mapped[str] = mapped_column(Text, nullable=False)
    document_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    review_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(24), default="DRAFT")
    model_id: Mapped[str] = mapped_column(String(128), nullable=False)
    accepted_by_user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("user_account.user_id"))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (UniqueConstraint("task_id", "version_no"),)


class ProjectDocument(Base):
    __tablename__ = "project_document"
    document_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    review_id: Mapped[str] = mapped_column(String(36), ForeignKey("requirements_review.review_id"), nullable=False)
    document_type: Mapped[str] = mapped_column(String(32), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, default=1)
    content_markdown: Mapped[str] = mapped_column(Text, nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(24), default="DRAFT")
    accepted_by_user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("user_account.user_id"))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class HarnessHandoff(Base):
    __tablename__ = "harness_handoff"
    handoff_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    review_id: Mapped[str] = mapped_column(String(36), ForeignKey("requirements_review.review_id"), nullable=False)
    package_json: Mapped[dict] = mapped_column(JSON, default=dict)
    package_sha256: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(String(24), default="READY")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RequirementPostSnapshot(Base):
    __tablename__ = "requirement_post_snapshot"
    post_snapshot_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    handoff_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("harness_handoff.handoff_id"), nullable=True)
    output_json: Mapped[dict] = mapped_column(JSON, default=dict)
    output_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    evaluation_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Requirement(Base):
    __tablename__ = "requirement"
    requirement_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    stable_identifier: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")


class RequirementVersion(Base):
    __tablename__ = "requirement_version"
    requirement_version_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    requirement_id: Mapped[str] = mapped_column(String(36), ForeignKey("requirement.requirement_id"), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    readiness_state: Mapped[str] = mapped_column(String(2), nullable=False)
    approval_state: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    formal_spec_json: Mapped[dict] = mapped_column(JSON, default=dict)
    assumptions_json: Mapped[list] = mapped_column(JSON, default=list)
    requirement_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    supersedes_version_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("requirement_version.requirement_version_id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by_user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("user_account.user_id"))
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejected_by_user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("user_account.user_id"))
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (
        UniqueConstraint("requirement_id", "version_no"),
        CheckConstraint("readiness_state IN ('R0','R1','R2')"),
        CheckConstraint("approval_state IN ('PENDING','APPROVED','REJECTED')"),
    )


class AcceptanceCriterion(Base):
    __tablename__ = "acceptance_criterion"
    criterion_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    requirement_version_id: Mapped[str] = mapped_column(String(36), ForeignKey("requirement_version.requirement_version_id"), nullable=False)
    criterion_code: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    criticality: Mapped[str] = mapped_column(String(16), nullable=False)
    __table_args__ = (CheckConstraint("criticality IN ('MANDATORY','CRITICAL','HIGH','NORMAL','OPTIONAL')"),)


class RequirementFinding(Base):
    __tablename__ = "requirement_finding"
    finding_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    requirement_version_id: Mapped[str] = mapped_column(String(36), ForeignKey("requirement_version.requirement_version_id"), nullable=False)
    finding_type: Mapped[str] = mapped_column(String(32), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    source_span: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[Decimal] = mapped_column(Numeric(5, 4), default=Decimal(1))
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    evidence_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        CheckConstraint("finding_type IN ('AMBIGUITY','MISSING_INFORMATION','CONTRADICTION','UNVERIFIED_ASSUMPTION','INCOMPLETE_CRITERION','MISSING_TECHNICAL_CONSTRAINT')"),
        CheckConstraint("category IN ('FACT','ASSUMPTION','UNRESOLVED')"),
    )


class ClarificationQuestion(Base):
    __tablename__ = "clarification_question"
    question_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    requirement_version_id: Mapped[str] = mapped_column(String(36), ForeignKey("requirement_version.requirement_version_id"), nullable=False)
    finding_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("requirement_finding.finding_id"))
    question: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="OPEN")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (CheckConstraint("status IN ('OPEN','ANSWERED','CLOSED')"),)


class ClarificationAnswer(Base):
    __tablename__ = "clarification_answer"
    answer_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    question_id: Mapped[str] = mapped_column(String(36), ForeignKey("clarification_question.question_id"), nullable=False)
    answer_text: Mapped[str] = mapped_column(Text, nullable=False)
    answered_by_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    answered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RequirementTransition(Base):
    __tablename__ = "requirement_transition"
    transition_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    requirement_version_id: Mapped[str] = mapped_column(String(36), ForeignKey("requirement_version.requirement_version_id"), nullable=False)
    transition_type: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    prior_state: Mapped[str | None] = mapped_column(String(32))
    resulting_state: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (CheckConstraint("transition_type IN ('ANALYSIS','CLARIFICATION','EDIT','REJECTION','APPROVAL','SUCCESSOR')"),)


class ProjectContextItem(Base):
    __tablename__ = "project_context_item"
    item_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    freshness_state: Mapped[str] = mapped_column(String(16), nullable=False)
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict)
    classification: Mapped[str] = mapped_column(String(16), default="MISSING")
    source_uri: Mapped[str | None] = mapped_column(Text)
    source_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    observed_revision: Mapped[str | None] = mapped_column(String(64))
    redacted: Mapped[bool] = mapped_column(Boolean, default=False)
    reason: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (CheckConstraint("classification IN ('CURRENT','STALE','MISSING','CONFLICTING','UNAVAILABLE','EXCLUDED')"),)


class ContextSnapshot(Base):
    __tablename__ = "context_snapshot"
    context_snapshot_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    root_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    git_head: Mapped[str | None] = mapped_column(String(64))
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ContextSnapshotItem(Base):
    __tablename__ = "context_snapshot_item"
    snapshot_item_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    context_snapshot_id: Mapped[str] = mapped_column(String(36), ForeignKey("context_snapshot.context_snapshot_id"), nullable=False)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    classification: Mapped[str] = mapped_column(String(16), default="CURRENT")
    source_uri: Mapped[str | None] = mapped_column(Text)
    observed_revision: Mapped[str | None] = mapped_column(String(64))
    redacted: Mapped[bool] = mapped_column(Boolean, default=False)
    reason: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (CheckConstraint("classification IN ('CURRENT','STALE','MISSING','CONFLICTING','UNAVAILABLE','EXCLUDED')"),)


class MemoryEntry(Base):
    __tablename__ = "memory_entry"
    memory_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("project.project_id"))
    content: Mapped[str] = mapped_column(Text, nullable=False)  # legacy/current text; versions hold history
    selection_status: Mapped[str] = mapped_column(String(32), default="ACTIVE")
    scope: Mapped[str] = mapped_column(String(8), nullable=False, default="PROJECT")
    owner_user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("user_account.user_id"))
    memory_kind: Mapped[str] = mapped_column(String(20), nullable=False, default="PROJECT_FACT")
    subject_key: Mapped[str | None] = mapped_column(String(160))
    current_version_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("memory_version.memory_version_id", use_alter=True, name="fk_memory_current_version", deferrable=True, initially="DEFERRED"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    conflict_status: Mapped[str] = mapped_column(String(16), default="NONE")
    conflict_reason: Mapped[str | None] = mapped_column(Text)
    superseded_by_memory_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("memory_entry.memory_id"))
    __table_args__ = (
        CheckConstraint("conflict_status IN ('NONE','CONFLICTING','REJECTED_CONFLICT')"),
        CheckConstraint("scope IN ('PROJECT','PRIVATE')", name="ck_memory_scope"),
        CheckConstraint("(scope = 'PRIVATE' AND project_id IS NULL AND owner_user_id IS NOT NULL) "
                        "OR (scope = 'PROJECT' AND project_id IS NOT NULL)", name="ck_memory_scope_shape"),
    )


class ProjectSnapshot(Base):
    __tablename__ = "project_snapshot"
    project_snapshot_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    parent_snapshot_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("project_snapshot.project_snapshot_id"))
    snapshot_kind: Mapped[str] = mapped_column(String(8), nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    manifest_json: Mapped[dict] = mapped_column(JSON, default=dict)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    git_head: Mapped[str | None] = mapped_column(String(64))
    git_dirty: Mapped[bool | None] = mapped_column(Boolean)
    # child 05 lifecycle: only an APPROVED, still-current PRE snapshot authorizes protected execution
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="CAPTURED")
    status_reason: Mapped[str | None] = mapped_column(String(255))
    manifest_hash: Mapped[str | None] = mapped_column(String(64))
    baseline_health: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    approved_by_user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("user_account.user_id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint("status IN ('CAPTURED','AWAITING_APPROVAL','APPROVED','STALE','REJECTED','FAILED','CORRUPT',"
                        "'PARTIAL')", name="ck_project_snapshot_status"),
        CheckConstraint("status <> 'APPROVED' OR (snapshot_kind = 'PRE' AND approved_by_user_id IS NOT NULL "
                        "AND approved_at IS NOT NULL AND manifest_hash IS NOT NULL)",
                        name="ck_project_snapshot_approval"),
    )


class ChangeManifest(Base):
    __tablename__ = "change_manifest"
    manifest_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    before_snapshot_id: Mapped[str] = mapped_column(String(36), ForeignKey("project_snapshot.project_snapshot_id"), nullable=False)
    after_snapshot_id: Mapped[str] = mapped_column(String(36), ForeignKey("project_snapshot.project_snapshot_id"), nullable=False)
    manifest_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict)


class ChangeManifestEntry(Base):
    __tablename__ = "change_manifest_entry"
    entry_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    manifest_id: Mapped[str] = mapped_column(String(36), ForeignKey("change_manifest.manifest_id"), nullable=False)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    change_type: Mapped[str] = mapped_column(String(16), nullable=False)
    before_sha256: Mapped[str | None] = mapped_column(String(64))
    after_sha256: Mapped[str | None] = mapped_column(String(64))
    symlink_escape: Mapped[bool] = mapped_column(Boolean, default=False)
    execution_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("workflow_execution.execution_id"))
    operation_type: Mapped[str | None] = mapped_column(String(32))
    tool_name: Mapped[str | None] = mapped_column(String(64))
    result_status: Mapped[str | None] = mapped_column(String(16))
    recorded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=True
    )
    __table_args__ = (CheckConstraint("change_type IN ('ADDED','MODIFIED','DELETED','UNCHANGED')"),)


class ToolMutation(Base):
    __tablename__ = "tool_mutation"
    mutation_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    execution_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("workflow_execution.execution_id"))
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    change_type: Mapped[str] = mapped_column(String(16), nullable=False)
    before_sha256: Mapped[str | None] = mapped_column(String(64))
    after_sha256: Mapped[str | None] = mapped_column(String(64))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (CheckConstraint("change_type IN ('ADDED','MODIFIED','DELETED','UNCHANGED')"),)


class ToolOperationAudit(Base):
    __tablename__ = "tool_operation_audit"
    operation_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    execution_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("workflow_execution.execution_id"))
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    output_hash: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    isolation_level: Mapped[str | None] = mapped_column(String(32))
    exit_code: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    stdout: Mapped[str | None] = mapped_column(Text)
    stderr: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WorkflowExecution(Base):
    __tablename__ = "workflow_execution"
    execution_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    requirement_version_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("requirement_version.requirement_version_id"))
    pre_snapshot_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("project_snapshot.project_snapshot_id"))
    state: Mapped[str] = mapped_column(String(32), default="CREATED")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExecutionEvent(Base):
    __tablename__ = "execution_event"
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    execution_id: Mapped[str] = mapped_column(String(36), ForeignKey("workflow_execution.execution_id"), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


MODEL_CALL_STATUSES = ("IN_PROGRESS", "SUCCEEDED", "FAILED", "TIMEOUT", "CANCELLED", "INVALID_RESPONSE", "UNKNOWN")
CALL_STAGES = ("INTAKE", "REQUIREMENT_ANALYSIS", "CLARIFICATION", "RECOMMENDATION", "RESEARCH", "ARTIFACT_GENERATION",
               "CONTEXT", "PLANNING", "IMPLEMENTATION", "TOOL_REASONING", "HANDOFF", "EVALUATION", "DIAGNOSIS",
               "CORRECTION", "REPORTING", "LEGACY_UNSPECIFIED")


class ModelCall(Base):
    """Exactly one immutable row per provider/local attempt, inserted before the network call (child 13/10).

    Only an IN_PROGRESS row may be finalized once; a database trigger rejects any later update or delete.
    """
    __tablename__ = "model_call"
    model_call_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    task_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("task.task_id"))
    execution_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("workflow_execution.execution_id"))
    agent_run_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("agent_run.agent_run_id", use_alter=True, name="fk_model_call_agent_run"))
    stage: Mapped[str] = mapped_column(String(32), nullable=False, default="LEGACY_UNSPECIFIED")
    call_role: Mapped[str | None] = mapped_column(String(32))
    route_decision_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("route_decision.route_decision_id"))
    provider_id: Mapped[str] = mapped_column(String(64), nullable=False)
    model_id: Mapped[str] = mapped_column(String(128), nullable=False)
    model_version: Mapped[str | None] = mapped_column(String(128))
    execution_class: Mapped[str] = mapped_column(String(16), nullable=False)
    prompt_hash: Mapped[str | None] = mapped_column(String(64))
    prompt_template_version: Mapped[str | None] = mapped_column(String(64))
    context_packet_id: Mapped[str | None] = mapped_column(String(36))
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    parent_call_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("model_call.model_call_id"))
    idempotency_key: Mapped[str | None] = mapped_column(String(200), unique=True)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_hash: Mapped[str | None] = mapped_column(String(64))
    provider_request_id: Mapped[str | None] = mapped_column(String(128))
    raw_usage_json: Mapped[dict | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="UNKNOWN")
    error_class: Mapped[str | None] = mapped_column(String(48))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    __table_args__ = (
        CheckConstraint("execution_class IN ('CENTRAL','LOCAL')", name="ck_model_call_execution_class"),
        CheckConstraint("status IN ('IN_PROGRESS','SUCCEEDED','FAILED','TIMEOUT','CANCELLED','INVALID_RESPONSE','UNKNOWN')",
                        name="ck_model_call_status"),
        CheckConstraint("attempt_no >= 1", name="ck_model_call_attempt"),
        CheckConstraint("(attempt_no = 1) OR (parent_call_id IS NOT NULL)", name="ck_model_call_retry_lineage"),
        Index("ix_model_call_execution_started", "execution_id", "started_at"),
        Index("ix_model_call_project_started", "project_id", "started_at"),
        Index("ix_model_call_task_stage", "task_id", "stage"),
    )


class TokenUsageSnapshot(Base):
    """One normalized usage row per model_call. NULL is unknown, never zero (child 10 accounting contract).

    input/output are inclusive; cached_input is a subset of input and reasoning a subset of output.
    """
    __tablename__ = "token_usage_snapshot"
    usage_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    model_call_id: Mapped[str] = mapped_column(String(36), ForeignKey("model_call.model_call_id"), nullable=False, unique=True)
    usage_status: Mapped[str] = mapped_column(String(16), nullable=False)
    usage_provenance: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_schema_version: Mapped[str | None] = mapped_column(String(128))
    input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    total_tokens: Mapped[int | None] = mapped_column(BigInteger)
    cached_input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    reasoning_tokens: Mapped[int | None] = mapped_column(BigInteger)
    total_reported_tokens: Mapped[int | None] = mapped_column(BigInteger)
    billable_tokens: Mapped[int | None] = mapped_column(BigInteger)
    estimated_input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    estimated_output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    tokenizer_id: Mapped[str | None] = mapped_column(String(64))
    reconciliation_status: Mapped[str | None] = mapped_column(String(24))
    breakdown_json: Mapped[dict] = mapped_column(JSON, default=dict)
    normalization_version: Mapped[str] = mapped_column(String(32), default="norm-v1.2")
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (
        CheckConstraint("cached_input_tokens IS NULL OR input_tokens IS NULL OR cached_input_tokens <= input_tokens",
                        name="ck_usage_cached_subset"),
        CheckConstraint("reasoning_tokens IS NULL OR output_tokens IS NULL OR reasoning_tokens <= output_tokens",
                        name="ck_usage_reasoning_subset"),
        CheckConstraint("usage_status <> 'ZERO' OR (input_tokens = 0 AND output_tokens = 0)", name="ck_usage_zero_is_real"),
    )


class EvaluationRun(Base):
    __tablename__ = "evaluation_run"
    evaluation_run_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    execution_id: Mapped[str] = mapped_column(String(36), ForeignKey("workflow_execution.execution_id"), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CriterionEvaluation(Base):
    __tablename__ = "criterion_evaluation"
    criterion_evaluation_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    evaluation_run_id: Mapped[str] = mapped_column(String(36), ForeignKey("evaluation_run.evaluation_run_id"), nullable=False)
    criterion_id: Mapped[str] = mapped_column(String(36), ForeignKey("acceptance_criterion.criterion_id"), nullable=False)
    result_status: Mapped[str] = mapped_column(String(16), nullable=False)
    evidence_json: Mapped[dict] = mapped_column(JSON, default=dict)


class EvaluationDimensionResult(Base):
    __tablename__ = "evaluation_dimension_result"
    dimension_result_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    evaluation_run_id: Mapped[str] = mapped_column(String(36), ForeignKey("evaluation_run.evaluation_run_id"), nullable=False)
    dimension: Mapped[str] = mapped_column(String(64), nullable=False)
    score: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    evidence_json: Mapped[dict] = mapped_column(JSON, default=dict)


class EvidenceArtifact(Base):
    __tablename__ = "evidence_artifact"
    artifact_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    execution_id: Mapped[str] = mapped_column(String(36), ForeignKey("workflow_execution.execution_id"), nullable=False)
    artifact_type: Mapped[str] = mapped_column(String(64), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_path: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FailureInvestigation(Base):
    __tablename__ = "failure_investigation"
    investigation_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    execution_id: Mapped[str] = mapped_column(String(36), ForeignKey("workflow_execution.execution_id"), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FailureCause(Base):
    __tablename__ = "failure_cause"
    cause_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    investigation_id: Mapped[str] = mapped_column(String(36), ForeignKey("failure_investigation.investigation_id"), nullable=False)
    attribution_status: Mapped[str] = mapped_column(String(16), nullable=False)
    cause_category: Mapped[str] = mapped_column(String(64), nullable=False)
    cause_role: Mapped[str] = mapped_column(String(16), nullable=False)
    confidence: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    evidence_json: Mapped[dict] = mapped_column(JSON, default=dict)


class CorrectionAttempt(Base):
    __tablename__ = "correction_attempt"
    attempt_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    execution_id: Mapped[str] = mapped_column(String(36), ForeignKey("workflow_execution.execution_id"), nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    repair_prompt_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PolicyVersion(Base):
    __tablename__ = "policy_version"
    policy_version_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    policy_name: Mapped[str] = mapped_column(String(64), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    config_json: Mapped[dict] = mapped_column(JSON, default=dict)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=True)
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Claim(Base):
    __tablename__ = "claim"
    claim_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    evidence_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_id: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    coverage_limit: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False, default=Decimal(0))
    deductible: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False, default=Decimal(0))
    reason: Mapped[str] = mapped_column(String(32), nullable=False, default="UNCLEAR")
    claimant_statement: Mapped[str] = mapped_column(Text, nullable=False, default="")
    response_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    decision_reason: Mapped[str | None] = mapped_column(Text)
    decision_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(32), default="SUBMITTED")
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (CheckConstraint("is_simulated = true"),)


class ClaimInteraction(Base):
    __tablename__ = "claim_interaction"
    interaction_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    claim_id: Mapped[str] = mapped_column(String(36), ForeignKey("claim.claim_id"), nullable=False)
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ClaimEvaluation(Base):
    __tablename__ = "claim_evaluation"
    evaluation_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    claim_id: Mapped[str] = mapped_column(String(36), ForeignKey("claim.claim_id"), nullable=False)
    evaluation_status: Mapped[str] = mapped_column(String(24), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False, default="ollama")
    model: Mapped[str] = mapped_column(String(128), nullable=False, default="qwen3:4b")
    model_version: Mapped[str | None] = mapped_column(String(128))
    input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    schema_version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0.0")
    recommendation: Mapped[str] = mapped_column(String(32), nullable=False, default="RECOMMEND_MANUAL_REVIEW")
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    output_json: Mapped[dict] = mapped_column(JSON, default=dict)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ClaimAppeal(Base):
    __tablename__ = "claim_appeal"
    appeal_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    claim_id: Mapped[str] = mapped_column(String(36), ForeignKey("claim.claim_id"), nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_refs_json: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING_REVIEW")
    decision_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Investigation(Base):
    __tablename__ = "investigation"
    investigation_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    claim_id: Mapped[str] = mapped_column(String(36), ForeignKey("claim.claim_id"), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="OPEN")
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Legacy enrichment columns (revision 8c4f6a2d1e90); mapped so the ORM reconciles with the catalog.
    purpose: Mapped[str] = mapped_column(String(32), nullable=False, server_default="INITIAL_REVIEW")
    outcome: Mapped[str | None] = mapped_column(String(32))
    summary: Mapped[str | None] = mapped_column(Text)
    decision_reason: Mapped[str | None] = mapped_column(Text)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    assigned_to: Mapped[str | None] = mapped_column(String(36))


class Finding(Base):
    __tablename__ = "finding"
    finding_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    investigation_id: Mapped[str] = mapped_column(String(36), ForeignKey("investigation.investigation_id"), nullable=False)
    finding_code: Mapped[str] = mapped_column(String(64), nullable=False)
    attribution_status: Mapped[str] = mapped_column(String(16), nullable=False)
    evidence_hashes_json: Mapped[list] = mapped_column(JSON, default=list)
    confidence: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=True)
    # Legacy enrichment columns (revision 8c4f6a2d1e90).
    scope_type: Mapped[str] = mapped_column(String(24), nullable=False, server_default="INTERACTION")
    scope_id: Mapped[str | None] = mapped_column(String(36))
    responsible_party: Mapped[str] = mapped_column(String(24), nullable=False, server_default="UNKNOWN")
    severity: Mapped[str] = mapped_column(String(16), nullable=False, server_default="MEDIUM")
    finding_status: Mapped[str] = mapped_column(String(24), nullable=False, server_default="PROPOSED")
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    reviewer_reason: Mapped[str | None] = mapped_column(Text)


class PricingSchedule(Base):
    __tablename__ = "pricing_schedule"
    schedule_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    schedule_name: Mapped[str] = mapped_column(String(128), nullable=False)
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    effective_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=True)


class PricingRate(Base):
    __tablename__ = "pricing_rate"
    rate_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    schedule_id: Mapped[str] = mapped_column(String(36), ForeignKey("pricing_schedule.schedule_id"), nullable=False)
    provider_id: Mapped[str] = mapped_column(String(64), nullable=False)
    model_id: Mapped[str] = mapped_column(String(128), nullable=False)
    rate_per_million: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=True)


class Calculation(Base):
    __tablename__ = "calculation"
    calculation_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    claim_id: Mapped[str] = mapped_column(String(36), ForeignKey("claim.claim_id"), nullable=False)
    policy_version_id: Mapped[str] = mapped_column(String(36), ForeignKey("policy_version.policy_version_id"), nullable=False)
    pricing_schedule_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("pricing_schedule.schedule_id"))
    total_amount: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=True)


class CalculationLine(Base):
    __tablename__ = "calculation_line"
    line_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    calculation_id: Mapped[str] = mapped_column(String(36), ForeignKey("calculation.calculation_id"), nullable=False)
    model_call_id: Mapped[str] = mapped_column(String(36), ForeignKey("model_call.model_call_id"), nullable=False)
    usage_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("token_usage_snapshot.usage_id"))
    rate_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("pricing_rate.rate_id"))
    input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    eligible_input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    eligible_output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    rate_per_million: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    rounding_method: Mapped[str | None] = mapped_column(String(32))
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=True)


class InsurancePool(Base):
    __tablename__ = "insurance_pool"
    pool_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    balance: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False, default=Decimal(0))
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=True)


class PoolLedgerEntry(Base):
    __tablename__ = "pool_ledger_entry"
    entry_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    pool_id: Mapped[str] = mapped_column(String(36), ForeignKey("insurance_pool.pool_id"), nullable=False)
    claim_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("claim.claim_id"))
    entry_type: Mapped[str] = mapped_column(String(32), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Wallet(Base):
    __tablename__ = "wallet"
    wallet_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False, unique=True)
    balance: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False, default=Decimal(0))
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=True)


class WalletLedgerEntry(Base):
    __tablename__ = "wallet_ledger_entry"
    entry_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    wallet_id: Mapped[str] = mapped_column(String(36), ForeignKey("wallet.wallet_id"), nullable=False)
    claim_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("claim.claim_id"))
    entry_type: Mapped[str] = mapped_column(String(32), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


from .artifact_models import *
from .context_models import *
from .conversation_models import *
from .core_pool_models import *
from .feedback_models import *
from .harness_models import *
from .identity_models import *
from .pool.models import *
from .quality_models import *
from .review_models import *
from .service_models import *
from .telemetry_models import *


class RateLimitHit(Base):
    """One allowed request in a shared sliding window (rate_limit.SharedRateLimiter writes it with raw SQL)."""
    __tablename__ = "rate_limit_hit"
    hit_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    bucket: Mapped[str] = mapped_column(String(32), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    hit_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (Index("ix_rate_limit_hit_window", "bucket", "key_hash", "hit_at"),)
