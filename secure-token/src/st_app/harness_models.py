"""Durable execution harness and multi-agent runtime (child 08, child 09, child 13).

PostgreSQL is the queue and source of truth. ``plan_task`` is a harness work item inside an
``execution_plan`` (the existing ``task`` table is the user's request and is not overloaded).
Only the transition service mutates ``plan_task.state``; every transition appends a ``task_event``.
"""
from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Sequence,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import utcnow, uuid_string

TASK_STATES = ("PLANNED", "READY", "CLAIMED", "RUNNING", "WAITING_INPUT", "WAITING_DEPENDENCY", "RETRY_WAIT",
               "RECOVERY_REQUIRED", "VERIFYING", "REVIEW_REQUIRED", "SUCCEEDED", "FAILED", "BLOCKED", "CANCELLED",
               "SKIPPED", "SUPERSEDED", "BUDGET_EXHAUSTED")
TERMINAL_STATES = ("SUCCEEDED", "FAILED", "CANCELLED", "SKIPPED", "SUPERSEDED")
TASK_TYPES = ("DISCOVERY", "INTERFACE", "IMPLEMENTATION", "TEST", "REVIEW", "DOCS", "CONFLICT_RESOLUTION")
AGENT_ROLES = ("COORDINATOR", "REQUIREMENT_ANALYST", "CONTEXT_CURATOR", "PLANNER", "IMPLEMENTER", "TESTER",
               "REVIEWER", "DOC_GENERATOR")
AGENT_RUN_STATES = ("CREATED", "GRANTED", "READY", "RUNNING", "WAITING", "HANDOFF_PENDING", "SUCCEEDED", "FAILED",
                    "REVOKED", "CANCELLED", "TIMED_OUT")
ACTIVE_AGENT_RUN_STATES = ("CREATED", "GRANTED", "READY", "RUNNING", "WAITING", "HANDOFF_PENDING")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


fence_sequence = Sequence("resource_lock_fence_seq")  # created by migration a3b7d9e1f024


class ExecutionPlan(Base):
    __tablename__ = "execution_plan"
    plan_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    execution_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("workflow_execution.execution_id"))
    requirement_version_id: Mapped[str] = mapped_column(String(36), ForeignKey("requirement_version.requirement_version_id"),
                                                        nullable=False)
    requirement_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    pre_snapshot_id: Mapped[str] = mapped_column(String(36), ForeignKey("project_snapshot.project_snapshot_id"), nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="VALIDATED")
    central_token_budget: Mapped[int] = mapped_column(BigInteger, nullable=False)
    local_token_budget: Mapped[int] = mapped_column(BigInteger, nullable=False)
    model_call_budget: Mapped[int] = mapped_column(Integer, nullable=False)
    tool_call_budget: Mapped[int] = mapped_column(Integer, nullable=False)
    wall_clock_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    reserve_ratio: Mapped[float] = mapped_column(nullable=False, default=0.20)
    max_concurrency: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    supersedes_plan_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("execution_plan.plan_id"))
    created_by_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint("status IN ('VALIDATED','ACTIVE','COMPLETED','FAILED','CANCELLED','BLOCKED','SUPERSEDED')",
                        name="ck_execution_plan_status"),
        CheckConstraint("max_concurrency BETWEEN 1 AND 3", name="ck_execution_plan_concurrency"),
        CheckConstraint("reserve_ratio >= 0.20 AND reserve_ratio < 1", name="ck_execution_plan_reserve"),
    )


class PlanTask(Base):
    __tablename__ = "plan_task"
    plan_task_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    plan_id: Mapped[str] = mapped_column(String(36), ForeignKey("execution_plan.plan_id"), nullable=False)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    task_key: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    task_type: Mapped[str] = mapped_column(String(24), nullable=False)
    role: Mapped[str] = mapped_column(String(24), nullable=False)
    objective: Mapped[str] = mapped_column(Text, nullable=False)
    acceptance_criteria_ids: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    owner_type: Mapped[str] = mapped_column(String(8), nullable=False)
    owner_id: Mapped[str] = mapped_column(String(36), nullable=False)
    read_only: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    write_paths: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    allowed_tools: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    verification: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    state: Mapped[str] = mapped_column(String(20), nullable=False, default="PLANNED")
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    lease_owner: Mapped[str | None] = mapped_column(String(64))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    retry_cap: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    central_token_budget: Mapped[int] = mapped_column(BigInteger, nullable=False)
    local_token_budget: Mapped[int] = mapped_column(BigInteger, nullable=False)
    model_call_budget: Mapped[int] = mapped_column(Integer, nullable=False)
    tool_call_budget: Mapped[int] = mapped_column(Integer, nullable=False)
    wall_clock_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    central_tokens_used: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    local_tokens_used: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    central_tokens_reserved: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    local_tokens_reserved: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    model_calls_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tool_calls_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unknown_usage_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    context_packet_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("context_packet.context_packet_id"))
    workspace_id: Mapped[str | None] = mapped_column(String(36))
    blocker_type: Mapped[str | None] = mapped_column(String(40))
    blocker_next_actor: Mapped[str | None] = mapped_column(String(40))
    failure_code: Mapped[str | None] = mapped_column(String(48))
    result_artifact_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("artifact_registry.artifact_id"))
    supersedes_plan_task_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("plan_task.plan_task_id"))
    attempt_model_keys: Mapped[list] = mapped_column(JSON, nullable=False, default=list)  # one per attempt
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("plan_id", "task_key", name="uq_plan_task_key"),
        CheckConstraint(_in("state", TASK_STATES), name="ck_plan_task_state"),
        CheckConstraint(_in("task_type", TASK_TYPES), name="ck_plan_task_type"),
        CheckConstraint(_in("role", AGENT_ROLES), name="ck_plan_task_role"),
        CheckConstraint("owner_type IN ('USER','AGENT')", name="ck_plan_task_owner_type"),
        CheckConstraint("state <> 'BLOCKED' OR (blocker_type IS NOT NULL AND blocker_next_actor IS NOT NULL)",
                        name="ck_plan_task_blocker"),
        CheckConstraint("NOT read_only OR write_paths::text = '[]'", name="ck_plan_task_read_only_paths"),
        CheckConstraint("central_tokens_used >= 0 AND local_tokens_used >= 0 AND model_calls_used >= 0 "
                        "AND tool_calls_used >= 0", name="ck_plan_task_usage_nonneg"),
        CheckConstraint("model_calls_used <= model_call_budget AND tool_calls_used <= tool_call_budget",
                        name="ck_plan_task_call_caps"),
        CheckConstraint("central_tokens_used + central_tokens_reserved <= central_token_budget "
                        "AND local_tokens_used + local_tokens_reserved <= local_token_budget",
                        name="ck_plan_task_token_caps"),
        Index("ix_plan_task_queue", "state", "priority", "created_at"),
        Index("ix_plan_task_lease", "lease_expires_at", postgresql_where="state IN ('CLAIMED','RUNNING','VERIFYING')"),
    )


class PlanTaskDependency(Base):
    __tablename__ = "plan_task_dependency"
    plan_task_id: Mapped[str] = mapped_column(String(36), ForeignKey("plan_task.plan_task_id"), primary_key=True)
    depends_on_plan_task_id: Mapped[str] = mapped_column(String(36), ForeignKey("plan_task.plan_task_id"), primary_key=True)
    __table_args__ = (CheckConstraint("plan_task_id <> depends_on_plan_task_id", name="ck_dependency_not_self"),)


class TaskEvent(Base):
    """Append-only transition / checkpoint log (the harness outbox)."""
    __tablename__ = "task_event"
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    plan_task_id: Mapped[str] = mapped_column(String(36), ForeignKey("plan_task.plan_task_id"), nullable=False)
    plan_id: Mapped[str] = mapped_column(String(36), ForeignKey("execution_plan.plan_id"), nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    from_state: Mapped[str | None] = mapped_column(String(20))
    to_state: Mapped[str | None] = mapped_column(String(20))
    row_version: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    actor_type: Mapped[str] = mapped_column(String(8), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(255))
    evidence: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (Index("ix_task_event_task", "plan_task_id", "occurred_at"),)


class TaskWorkspace(Base):
    __tablename__ = "task_workspace"
    workspace_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    plan_task_id: Mapped[str] = mapped_column(String(36), ForeignKey("plan_task.plan_task_id"), nullable=False)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    base_snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    base_manifest: Mapped[dict] = mapped_column(JSON, nullable=False)
    storage_key: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="ACTIVE")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (CheckConstraint("status IN ('ACTIVE','MERGED','CONFLICT','DISCARDED')", name="ck_workspace_status"),)


class ResourceLock(Base):
    __tablename__ = "resource_lock"
    lock_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    plan_id: Mapped[str] = mapped_column(String(36), ForeignKey("execution_plan.plan_id"), nullable=False)
    resource_key: Mapped[str] = mapped_column(String(512), nullable=False)
    owner_plan_task_id: Mapped[str] = mapped_column(String(36), ForeignKey("plan_task.plan_task_id"), nullable=False)
    fencing_token: Mapped[int] = mapped_column(BigInteger, nullable=False)
    lease_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    release_reason: Mapped[str | None] = mapped_column(String(32))
    __table_args__ = (
        Index("uq_resource_lock_live", "project_id", "resource_key", unique=True,
              postgresql_where="released_at IS NULL"),
    )


class MergeRecord(Base):
    __tablename__ = "merge_record"
    merge_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    plan_id: Mapped[str] = mapped_column(String(36), ForeignKey("execution_plan.plan_id"), nullable=False)
    plan_task_id: Mapped[str] = mapped_column(String(36), ForeignKey("plan_task.plan_task_id"), nullable=False)
    workspace_id: Mapped[str] = mapped_column(String(36), ForeignKey("task_workspace.workspace_id"), nullable=False)
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False)
    changed_files: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    conflicts: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    conflict_plan_task_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("plan_task.plan_task_id"))
    merged_by_type: Mapped[str] = mapped_column(String(8), nullable=False)
    merged_by_id: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (
        UniqueConstraint("plan_id", "sequence_no", name="uq_merge_sequence"),
        CheckConstraint("status IN ('MERGED','CONFLICT','NO_CHANGES')", name="ck_merge_status"),
    )


class AgentRun(Base):
    __tablename__ = "agent_run"
    agent_run_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    plan_id: Mapped[str] = mapped_column(String(36), ForeignKey("execution_plan.plan_id"), nullable=False)
    plan_task_id: Mapped[str] = mapped_column(String(36), ForeignKey("plan_task.plan_task_id"), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(36), ForeignKey("agent_identity.agent_id"), nullable=False)
    grant_id: Mapped[str] = mapped_column(String(36), ForeignKey("agent_grant.grant_id"), nullable=False)
    grant_version: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(24), nullable=False)
    role_version: Mapped[str] = mapped_column(String(16), nullable=False, default="role-v1")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="GRANTED")
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    tool_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    prior_agent_run_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("agent_run.agent_run_id"))
    assigned_by_type: Mapped[str] = mapped_column(String(8), nullable=False)
    assigned_by_id: Mapped[str] = mapped_column(String(36), nullable=False)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status_reason: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint(_in("status", AGENT_RUN_STATES), name="ck_agent_run_status"),
        CheckConstraint(_in("role", AGENT_ROLES), name="ck_agent_run_role"),
        Index("ix_agent_run_project_active", "project_id",
              postgresql_where="status IN ('CREATED','GRANTED','READY','RUNNING','WAITING','HANDOFF_PENDING')"),
    )


class AgentHandoff(Base):
    __tablename__ = "agent_handoff"
    handoff_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    schema_version: Mapped[str] = mapped_column(String(16), nullable=False)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    plan_id: Mapped[str] = mapped_column(String(36), ForeignKey("execution_plan.plan_id"), nullable=False)
    plan_task_id: Mapped[str] = mapped_column(String(36), ForeignKey("plan_task.plan_task_id"), nullable=False)
    sender_agent_run_id: Mapped[str] = mapped_column(String(36), ForeignKey("agent_run.agent_run_id"), nullable=False)
    receiver_role: Mapped[str] = mapped_column(String(24), nullable=False)
    receiver_agent_run_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("agent_run.agent_run_id"))
    requirement_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    context_packet_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("context_packet.context_packet_id"))
    packet_hash: Mapped[str | None] = mapped_column(String(64))
    grant_version: Mapped[int] = mapped_column(Integer, nullable=False)
    payload_artifact_id: Mapped[str] = mapped_column(String(36), ForeignKey("artifact_registry.artifact_id"), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    hop_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    tokens_used: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING")
    decision_reason: Mapped[str | None] = mapped_column(String(255))
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint("status IN ('PENDING','ACCEPTED','REJECTED','HANDOFF_STALE','EXPIRED')", name="ck_handoff_status"),
        CheckConstraint("hop_count BETWEEN 1 AND 3", name="ck_handoff_hops"),
        CheckConstraint(_in("receiver_role", AGENT_ROLES), name="ck_handoff_receiver_role"),
    )
