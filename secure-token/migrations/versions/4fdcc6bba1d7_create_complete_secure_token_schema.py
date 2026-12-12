"""create complete secure token schema

Revision ID: 4fdcc6bba1d7
Revises:
Create Date: 2026-12-04 18:17:23.266509

This base revision historically called ``Base.metadata.create_all`` for the *whole* live ORM.
That makes every later revision race against the base (spec 13: migrations are the only schema
authority). It is now frozen to the 51 tables that existed at this revision; tables added later
are created only by their own revisions. Later revisions stay idempotent for columns that the
live ORM adds to these frozen tables.
"""
from collections.abc import Sequence

from alembic import op

revision: str = '4fdcc6bba1d7'
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FROZEN_TABLES = (
    "user_account", "project", "project_revision", "task", "requirement_source_snapshot",
    "requirements_review", "project_document", "harness_handoff", "requirement_post_snapshot",
    "requirement", "requirement_version", "acceptance_criterion", "requirement_finding",
    "clarification_question", "clarification_answer", "requirement_transition", "project_context_item",
    "context_snapshot", "context_snapshot_item", "memory_entry", "project_snapshot", "change_manifest",
    "change_manifest_entry", "tool_mutation", "tool_operation_audit", "workflow_execution",
    "execution_event", "model_call", "token_usage_snapshot", "evaluation_run", "criterion_evaluation",
    "evaluation_dimension_result", "evidence_artifact", "failure_investigation", "failure_cause",
    "correction_attempt", "policy_version", "claim", "claim_interaction", "claim_evaluation",
    "claim_appeal", "investigation", "finding", "pricing_schedule", "pricing_rate", "calculation",
    "calculation_line", "insurance_pool", "pool_ledger_entry", "wallet", "wallet_ledger_entry",
)
# Tables whose ORM shape later evolved in ways that reference tables created by later revisions
# (d8b4f1a2c3e5 extends model_call/token_usage_snapshot in place). Their shape *at this revision*
# is frozen literally here, so the base never depends on the live ORM for them.
HISTORICAL_DDL = {
    "model_call": (
        "CREATE TABLE model_call (model_call_id VARCHAR(36) NOT NULL, execution_id VARCHAR(36) NOT NULL, "
        "provider_id VARCHAR(64) NOT NULL, model_id VARCHAR(128) NOT NULL, execution_class VARCHAR(16) NOT NULL, "
        "request_hash VARCHAR(64) NOT NULL, response_hash VARCHAR(64), raw_usage_json JSON, "
        "started_at TIMESTAMP WITH TIME ZONE NOT NULL, latency_ms INTEGER, PRIMARY KEY (model_call_id), "
        "FOREIGN KEY(execution_id) REFERENCES workflow_execution (execution_id))"
    ),
    "token_usage_snapshot": (
        "CREATE TABLE token_usage_snapshot (usage_id VARCHAR(36) NOT NULL, model_call_id VARCHAR(36) NOT NULL, "
        "usage_status VARCHAR(16) NOT NULL, usage_provenance VARCHAR(32) NOT NULL, input_tokens BIGINT, "
        "output_tokens BIGINT, total_tokens BIGINT, breakdown_json JSON NOT NULL, normalization_version VARCHAR(32) NOT NULL, "
        "PRIMARY KEY (usage_id), FOREIGN KEY(model_call_id) REFERENCES model_call (model_call_id))"
    ),
    # c9d1e3f5a702 adds the child-05 lifecycle columns in place.
    "project_snapshot": (
        "CREATE TABLE project_snapshot (project_snapshot_id VARCHAR(36) NOT NULL, task_id VARCHAR(36) NOT NULL, "
        "parent_snapshot_id VARCHAR(36), snapshot_kind VARCHAR(8) NOT NULL, snapshot_hash VARCHAR(64) NOT NULL, "
        "manifest_json JSON NOT NULL, captured_at TIMESTAMP WITH TIME ZONE NOT NULL, git_head VARCHAR(64), "
        "git_dirty BOOLEAN, PRIMARY KEY (project_snapshot_id), FOREIGN KEY(task_id) REFERENCES task (task_id), "
        "FOREIGN KEY(parent_snapshot_id) REFERENCES project_snapshot (project_snapshot_id))"
    ),
    # f2a9c4d6e810 adds scope/owner/kind/subject/version columns in place.
    "memory_entry": (
        "CREATE TABLE memory_entry (memory_id VARCHAR(36) NOT NULL, project_id VARCHAR(36) NOT NULL, "
        "content TEXT NOT NULL, selection_status VARCHAR(32) NOT NULL, valid_from TIMESTAMP WITH TIME ZONE NOT NULL, "
        "conflict_status VARCHAR(16) NOT NULL, conflict_reason TEXT, superseded_by_memory_id VARCHAR(36), "
        "PRIMARY KEY (memory_id), CHECK (conflict_status IN ('NONE','CONFLICTING','REJECTED_CONFLICT')), "
        "FOREIGN KEY(project_id) REFERENCES project (project_id), "
        "FOREIGN KEY(superseded_by_memory_id) REFERENCES memory_entry (memory_id))"
    ),
}


def _frozen_metadata_tables():
    from src.st_app.models import Base

    return [Base.metadata.tables[name] for name in FROZEN_TABLES if name in Base.metadata.tables]


def _ordered():
    """Frozen tables in foreign-key dependency order; historical ones are created from literal DDL."""
    from src.st_app.models import Base

    wanted = {t.name for t in _frozen_metadata_tables()} | set(HISTORICAL_DDL)
    return [t for t in Base.metadata.sorted_tables if t.name in wanted]


def upgrade() -> None:
    from src.st_app.models import Base

    for table in _ordered():
        if table.name in HISTORICAL_DDL:
            op.execute(HISTORICAL_DDL[table.name])
        else:
            Base.metadata.create_all(bind=op.get_bind(), tables=[table])


def downgrade() -> None:
    for table in reversed(_ordered()):
        op.execute(f"DROP TABLE IF EXISTS {table.name} CASCADE")
