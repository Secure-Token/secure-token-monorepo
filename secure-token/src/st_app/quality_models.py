"""Evaluation matrix, failure taxonomy/diagnosis, bounded correction and frozen benchmark (child 10, child 13).

These tables evaluate harness outcomes (execution_plan / plan_task). The legacy evaluation_run tables
(bound to workflow_execution) stay in place for the Core review workflow; nothing is duplicated there.
Evaluations, criterion results, hypotheses and benchmark results are append-only evidence.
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
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import utcnow, uuid_string

CRITERION_STATUSES = ("PASS", "FAIL", "PARTIAL", "NOT_ASSESSED", "CONFLICTING", "INCONCLUSIVE", "NOT_APPLICABLE")
OVERALL_STATUSES = ("PASS", "FAIL", "REVIEW", "INCONCLUSIVE")
FAILURE_CATEGORIES = ("REQUIREMENT_AMBIGUITY", "REQUIREMENT_CONTRADICTION", "CONTEXT_STALE", "CONTEXT_MISSING",
                      "CONTEXT_CONFLICT", "MODEL_OUTPUT", "TOOL_FAILURE", "PROVIDER_FAILURE", "DEPENDENCY_ENVIRONMENT",
                      "IMPLEMENTATION_DEFECT", "TEST_DEFECT", "EVALUATOR_DEFECT", "PERMISSION_DENIED",
                      "SECURITY_VIOLATION", "CONCURRENCY_CONFLICT", "SNAPSHOT_CORRUPTION", "BUDGET_EXHAUSTED", "UNKNOWN")
HYPOTHESIS_STATUSES = ("SUPPORTED", "SUSPECTED", "RULED_OUT", "INCONCLUSIVE")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


class PlanEvaluation(Base):
    __tablename__ = "plan_evaluation"
    evaluation_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    plan_id: Mapped[str] = mapped_column(String(36), ForeignKey("execution_plan.plan_id"), nullable=False)
    plan_task_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("plan_task.plan_task_id"))
    requirement_version_id: Mapped[str] = mapped_column(String(36), ForeignKey("requirement_version.requirement_version_id"),
                                                        nullable=False)
    requirement_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    post_manifest_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    overall_status: Mapped[str] = mapped_column(String(16), nullable=False)
    gate_reasons: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    dimensions: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    evaluator_version: Mapped[str] = mapped_column(String(32), nullable=False)
    triggered_by: Mapped[str] = mapped_column(String(24), nullable=False)
    created_by_type: Mapped[str] = mapped_column(String(8), nullable=False)
    created_by_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (
        CheckConstraint(_in("overall_status", OVERALL_STATUSES), name="ck_plan_evaluation_status"),
        CheckConstraint("triggered_by IN ('TASK_COMPLETION','PLAN_COMPLETION','USER_COMPLAINT','CORRECTION','MANUAL')",
                        name="ck_plan_evaluation_trigger"),
        Index("ix_plan_evaluation_plan", "plan_id", "created_at"),
    )


class CriterionResult(Base):
    __tablename__ = "criterion_result"
    criterion_result_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    evaluation_id: Mapped[str] = mapped_column(String(36), ForeignKey("plan_evaluation.evaluation_id"), nullable=False)
    criterion_id: Mapped[str] = mapped_column(String(36), ForeignKey("acceptance_criterion.criterion_id"), nullable=False)
    criterion_code: Mapped[str] = mapped_column(String(64), nullable=False)
    criticality: Mapped[str] = mapped_column(String(16), nullable=False)
    verification_family: Mapped[str] = mapped_column(String(16), nullable=False)
    expected_evidence: Mapped[str | None] = mapped_column(Text)
    evidence_refs: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    evidence_hash: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    evaluator_type: Mapped[str] = mapped_column(String(16), nullable=False)
    evaluator_version: Mapped[str] = mapped_column(String(32), nullable=False)
    rationale: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(Numeric(4, 3))
    semantic_advisory: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (
        UniqueConstraint("evaluation_id", "criterion_id", name="uq_criterion_result"),
        CheckConstraint(_in("status", CRITERION_STATUSES), name="ck_criterion_result_status"),
        CheckConstraint("verification_family IN ('DETERMINISTIC','SEMANTIC','HUMAN')", name="ck_criterion_family"),
        CheckConstraint("evaluator_type IN ('DETERMINISTIC','SEMANTIC','HUMAN','NONE')", name="ck_criterion_evaluator"),
        CheckConstraint("status <> 'PASS' OR jsonb_array_length(evidence_refs::jsonb) > 0",
                        name="ck_criterion_pass_needs_evidence"),
    )


class FailureEvent(Base):
    __tablename__ = "failure_event"
    failure_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    plan_id: Mapped[str] = mapped_column(String(36), ForeignKey("execution_plan.plan_id"), nullable=False)
    plan_task_id: Mapped[str] = mapped_column(String(36), ForeignKey("plan_task.plan_task_id"), nullable=False)
    evaluation_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("plan_evaluation.evaluation_id"))
    lineage_root_id: Mapped[str] = mapped_column(String(36), nullable=False)  # first plan_task in a successor chain
    category: Mapped[str] = mapped_column(String(28), nullable=False)
    severity: Mapped[str] = mapped_column(String(8), nullable=False)
    signature: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="OPEN")
    stop_reason: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint(_in("category", FAILURE_CATEGORIES), name="ck_failure_category"),
        CheckConstraint("severity IN ('CRITICAL','HIGH','MEDIUM','LOW')", name="ck_failure_severity"),
        CheckConstraint("status IN ('OPEN','DIAGNOSED','CORRECTING','RESOLVED','ESCALATED','STOPPED')",
                        name="ck_failure_status"),
        Index("ix_failure_lineage_signature", "lineage_root_id", "signature"),
    )


class DiagnosisHypothesis(Base):
    __tablename__ = "diagnosis_hypothesis"
    hypothesis_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    failure_id: Mapped[str] = mapped_column(String(36), ForeignKey("failure_event.failure_id"), nullable=False)
    category: Mapped[str] = mapped_column(String(28), nullable=False)
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    supporting_evidence: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    refuting_evidence: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    confidence: Mapped[float] = mapped_column(Numeric(4, 3), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    next_check: Mapped[str | None] = mapped_column(Text)
    diagnosed_by: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (
        CheckConstraint(_in("category", FAILURE_CATEGORIES), name="ck_hypothesis_category"),
        CheckConstraint(_in("status", HYPOTHESIS_STATUSES), name="ck_hypothesis_status"),
        CheckConstraint("confidence BETWEEN 0 AND 1", name="ck_hypothesis_confidence"),
    )


class CorrectionPlan(Base):
    __tablename__ = "correction_plan"
    correction_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    failure_id: Mapped[str] = mapped_column(String(36), ForeignKey("failure_event.failure_id"), nullable=False)
    lineage_root_id: Mapped[str] = mapped_column(String(36), nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    failed_criteria: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    affected_files: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    proposed_fix: Mapped[str] = mapped_column(Text, nullable=False)
    regression_scope: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    budget: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    requires_human_approval: Mapped[bool] = mapped_column(Boolean, nullable=False)
    approved_by_user_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("user_account.user_id"))
    successor_plan_task_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("plan_task.plan_task_id"))
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PROPOSED")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (
        UniqueConstraint("lineage_root_id", "attempt_no", name="uq_correction_attempt"),
        CheckConstraint("attempt_no BETWEEN 1 AND 2", name="ck_correction_cap"),
        CheckConstraint("status IN ('PROPOSED','AWAITING_APPROVAL','SCHEDULED','SUCCEEDED','FAILED','REJECTED')",
                        name="ck_correction_status"),
    )


class BenchmarkSuite(Base):
    __tablename__ = "benchmark_suite"
    suite_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    dataset_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    repository_commit: Mapped[str] = mapped_column(String(64), nullable=False)
    case_count: Mapped[int] = mapped_column(Integer, nullable=False)
    frozen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    frozen_by_user_id: Mapped[str] = mapped_column(String(36), ForeignKey("user_account.user_id"), nullable=False)
    __table_args__ = (UniqueConstraint("name", "version", name="uq_benchmark_suite_version"),)


class BenchmarkCase(Base):
    __tablename__ = "benchmark_case"
    case_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    suite_id: Mapped[str] = mapped_column(String(36), ForeignKey("benchmark_suite.suite_id"), nullable=False)
    case_key: Mapped[str] = mapped_column(String(64), nullable=False)
    complexity: Mapped[str] = mapped_column(String(8), nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    requirement_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    labels: Mapped[dict] = mapped_column(JSON, nullable=False)
    case_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    __table_args__ = (
        UniqueConstraint("suite_id", "case_key", name="uq_benchmark_case_key"),
        CheckConstraint("complexity IN ('SIMPLE','MODERATE','COMPLEX')", name="ck_benchmark_complexity"),
    )


class BenchmarkRun(Base):
    __tablename__ = "benchmark_run"
    run_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    suite_id: Mapped[str] = mapped_column(String(36), ForeignKey("benchmark_suite.suite_id"), nullable=False)
    strategy: Mapped[str] = mapped_column(String(16), nullable=False)
    repetition: Mapped[int] = mapped_column(Integer, nullable=False)
    configuration: Mapped[dict] = mapped_column(JSON, nullable=False)
    configuration_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (
        UniqueConstraint("suite_id", "strategy", "repetition", "configuration_hash", name="uq_benchmark_run"),
        CheckConstraint("strategy IN ('BASELINE','OPTIMIZED')", name="ck_benchmark_strategy"),
        CheckConstraint("repetition BETWEEN 1 AND 3", name="ck_benchmark_repetition"),
    )


class BenchmarkResult(Base):
    __tablename__ = "benchmark_result"
    result_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    run_id: Mapped[str] = mapped_column(String(36), ForeignKey("benchmark_run.run_id"), nullable=False)
    case_id: Mapped[str] = mapped_column(String(36), ForeignKey("benchmark_case.case_id"), nullable=False)
    central_tokens: Mapped[int | None] = mapped_column(BigInteger)  # NULL = usage not reported (never 0)
    local_tokens: Mapped[int | None] = mapped_column(BigInteger)
    usage_coverage: Mapped[float] = mapped_column(Numeric(5, 4), nullable=False)
    accepted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    mandatory_pass_rate: Mapped[float] = mapped_column(Numeric(5, 4), nullable=False)
    critical_constraint_misses: Mapped[int] = mapped_column(Integer, nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    criterion_labels: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (UniqueConstraint("run_id", "case_id", name="uq_benchmark_result"),)
