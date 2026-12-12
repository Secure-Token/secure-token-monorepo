"""Model registry, routing policy and route decisions (child 13 §13.X, child 08/10/14 routing v1).

``model_call`` and ``token_usage_snapshot`` live in ``models.py`` (they predate this module); this
module adds the registry and the per-stage route decision every gateway call binds to.
"""
from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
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

LOCALITIES = ("CENTRAL", "LOCAL")
TASK_CLASSES = ("CLASSIFY", "EXTRACT", "SUMMARIZE", "REQUIREMENT_ANALYSIS", "PLAN", "CODE", "REVIEW", "EVALUATE", "DIAGNOSE", "DESIGN")
DATA_CLASSES = ("PUBLIC", "PROJECT_SHARED", "TASK_RESTRICTED", "SENSITIVE")


class ModelRegistry(Base):
    """One immutable model version a route may select (child 08 'Model registry')."""
    __tablename__ = "model_registry"
    model_registry_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model_key: Mapped[str] = mapped_column(String(128), nullable=False)
    immutable_model_version: Mapped[str] = mapped_column(String(128), nullable=False)
    locality: Mapped[str] = mapped_column(String(8), nullable=False)
    data_class_allowlist: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    capabilities: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    context_window: Mapped[int] = mapped_column(Integer, nullable=False)
    max_output_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    tokenizer_id: Mapped[str | None] = mapped_column(String(64))
    structured_output: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    tool_call_support: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    availability_state: Mapped[str] = mapped_column(String(16), nullable=False, default="AVAILABLE")
    # Per task class: {"quality_gate_passed", "critical_recall", "mandatory_pass_rate", "semantic_score",
    # "expected_central_tokens", "latency_p90_ms", "availability"}; empty means "not benchmarked".
    benchmark_profile: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("provider", "model_key", "immutable_model_version", name="uq_model_registry_version"),
        CheckConstraint("locality IN ('CENTRAL','LOCAL')", name="ck_model_registry_locality"),
        CheckConstraint("availability_state IN ('AVAILABLE','DEGRADED','UNAVAILABLE')", name="ck_model_registry_availability"),
        CheckConstraint("context_window > 0 AND max_output_tokens > 0", name="ck_model_registry_capacity"),
    )


class RoutingPolicy(Base):
    """Versioned routing configuration rows (child 14 §14.9: 'configuration rows, not magic constants')."""
    __tablename__ = "routing_policy"
    routing_policy_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    version: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    config_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    config_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (CheckConstraint("status IN ('ACTIVE','RETIRED')", name="ck_routing_policy_status"),)


class RouteDecision(Base):
    """Every selection, fallback and rejection is recorded (child 14 §14.5)."""
    __tablename__ = "route_decision"
    route_decision_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    task_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("task.task_id"))
    execution_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("workflow_execution.execution_id"))
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    task_class: Mapped[str] = mapped_column(String(32), nullable=False)
    risk_class: Mapped[str] = mapped_column(String(16), nullable=False)
    data_class: Mapped[str] = mapped_column(String(24), nullable=False)
    requested_capabilities: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    required_context_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    routing_policy_version: Mapped[str] = mapped_column(String(32), nullable=False)
    selected_model_registry_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("model_registry.model_registry_id"))
    fallback_from_decision_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("route_decision.route_decision_id"))
    rejected_candidates: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    ranking: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    reason_code: Mapped[str] = mapped_column(String(32), nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    decision_status: Mapped[str] = mapped_column(String(24), nullable=False)
    decision_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (
        CheckConstraint("decision_status IN ('SELECTED','FALLBACK_SELECTED','MODEL_UNAVAILABLE','HUMAN_REQUIRED')",
                        name="ck_route_decision_status"),
        CheckConstraint("risk_class IN ('LOW','STANDARD','HIGH')", name="ck_route_decision_risk"),
        CheckConstraint("(decision_status IN ('SELECTED','FALLBACK_SELECTED')) = (selected_model_registry_id IS NOT NULL)",
                        name="ck_route_decision_selection"),
        Index("ix_route_decision_task_stage", "task_id", "stage", "created_at"),
        Index("ix_route_decision_project_time", "project_id", "created_at"),
    )
