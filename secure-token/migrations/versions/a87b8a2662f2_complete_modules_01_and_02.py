"""complete modules 01 and 02

Revision ID: a87b8a2662f2
Revises: 4fdcc6bba1d7
Create Date: 2026-12-04 19:01:02.247075
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = 'a87b8a2662f2'
down_revision: str | Sequence[str] | None = '4fdcc6bba1d7'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()

    def ensure_table(name: str, builder):
        if name not in sa.inspect(bind).get_table_names():
            builder()

    ensure_table("requirement_finding", lambda: op.create_table(
        "requirement_finding",
        sa.Column("finding_id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("requirement_version_id", sa.String(36), sa.ForeignKey("requirement_version.requirement_version_id"), nullable=False),
        sa.Column("finding_type", sa.String(32), nullable=False),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("source_span", sa.Text()),
        sa.Column("confidence", sa.Numeric(5, 4), nullable=False, server_default="1"),
        sa.Column("resolved", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("evidence_json", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("finding_type IN ('AMBIGUITY','MISSING_INFORMATION','CONTRADICTION','UNVERIFIED_ASSUMPTION','INCOMPLETE_CRITERION','MISSING_TECHNICAL_CONSTRAINT')"),
        sa.CheckConstraint("category IN ('FACT','ASSUMPTION','UNRESOLVED')"),
    ))
    ensure_table("clarification_question", lambda: op.create_table(
        "clarification_question",
        sa.Column("question_id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("requirement_version_id", sa.String(36), sa.ForeignKey("requirement_version.requirement_version_id"), nullable=False),
        sa.Column("finding_id", sa.String(36), sa.ForeignKey("requirement_finding.finding_id")),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="OPEN"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('OPEN','ANSWERED','CLOSED')"),
    ))
    ensure_table("clarification_answer", lambda: op.create_table(
        "clarification_answer",
        sa.Column("answer_id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("question_id", sa.String(36), sa.ForeignKey("clarification_question.question_id"), nullable=False),
        sa.Column("answer_text", sa.Text(), nullable=False),
        sa.Column("answered_by_user_id", sa.String(36), sa.ForeignKey("user_account.user_id"), nullable=False),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=False),
    ))
    ensure_table("requirement_transition", lambda: op.create_table(
        "requirement_transition",
        sa.Column("transition_id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("requirement_version_id", sa.String(36), sa.ForeignKey("requirement_version.requirement_version_id"), nullable=False),
        sa.Column("transition_type", sa.String(32), nullable=False),
        sa.Column("actor_user_id", sa.String(36), sa.ForeignKey("user_account.user_id"), nullable=False),
        sa.Column("reason", sa.Text()),
        sa.Column("prior_state", sa.String(32)),
        sa.Column("resulting_state", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("transition_type IN ('ANALYSIS','CLARIFICATION','EDIT','REJECTION','APPROVAL','SUCCESSOR')"),
    ))
    ensure_table("change_manifest_entry", lambda: op.create_table(
        "change_manifest_entry",
        sa.Column("entry_id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("manifest_id", sa.String(36), sa.ForeignKey("change_manifest.manifest_id"), nullable=False),
        sa.Column("file_path", sa.Text(), nullable=False),
        sa.Column("change_type", sa.String(16), nullable=False),
        sa.Column("before_sha256", sa.String(64)),
        sa.Column("after_sha256", sa.String(64)),
        sa.Column("symlink_escape", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.CheckConstraint("change_type IN ('ADDED','MODIFIED','DELETED','UNCHANGED')"),
    ))

    def add_missing(table: str, column: sa.Column):
        columns = {item["name"] for item in sa.inspect(bind).get_columns(table)}
        if column.name not in columns:
            op.add_column(table, column)

    add_missing("requirement", sa.Column("status", sa.String(16), nullable=False, server_default="ACTIVE"))
    add_missing("requirement_version", sa.Column("rejected_at", sa.DateTime(timezone=True)))
    add_missing("requirement_version", sa.Column("rejected_by_user_id", sa.String(36)))
    add_missing("requirement_version", sa.Column("rejection_reason", sa.Text()))
    add_missing("project_snapshot", sa.Column("git_head", sa.String(64)))
    add_missing("project_snapshot", sa.Column("git_dirty", sa.Boolean()))
    add_missing("context_snapshot_item", sa.Column("classification", sa.String(16), nullable=False, server_default="CURRENT"))
    add_missing("context_snapshot_item", sa.Column("source_uri", sa.Text()))
    add_missing("context_snapshot_item", sa.Column("observed_revision", sa.String(64)))
    add_missing("context_snapshot_item", sa.Column("redacted", sa.Boolean(), nullable=False, server_default=sa.false()))
    add_missing("context_snapshot_item", sa.Column("reason", sa.Text()))
    add_missing("project_context_item", sa.Column("classification", sa.String(16), nullable=False, server_default="MISSING"))
    add_missing("project_context_item", sa.Column("source_uri", sa.Text()))
    add_missing("project_context_item", sa.Column("source_timestamp", sa.DateTime(timezone=True)))
    add_missing("project_context_item", sa.Column("observed_revision", sa.String(64)))
    add_missing("project_context_item", sa.Column("redacted", sa.Boolean(), nullable=False, server_default=sa.false()))
    add_missing("project_context_item", sa.Column("reason", sa.Text()))
    add_missing("memory_entry", sa.Column("conflict_status", sa.String(16), nullable=False, server_default="NONE"))
    add_missing("memory_entry", sa.Column("conflict_reason", sa.Text()))
    add_missing("memory_entry", sa.Column("superseded_by_memory_id", sa.String(36)))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    for table in (
        "clarification_answer",
        "clarification_question",
        "requirement_transition",
        "requirement_finding",
        "change_manifest_entry",
    ):
        if table in tables:
            op.drop_table(table)
