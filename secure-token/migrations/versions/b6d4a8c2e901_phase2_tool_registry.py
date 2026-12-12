"""Phase 2 coding agent tool registry

Revision ID: b6d4a8c2e901
Revises: a87b8a2662f2
Create Date: 2026-12-04
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b6d4a8c2e901"
down_revision: str | Sequence[str] | None = "a87b8a2662f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "tool_operation_audit" not in tables:
        op.create_table(
            "tool_operation_audit",
            sa.Column("operation_id", sa.String(36), primary_key=True, nullable=False),
            sa.Column("execution_id", sa.String(36), sa.ForeignKey("workflow_execution.execution_id"), nullable=True),
            sa.Column("task_id", sa.String(36), sa.ForeignKey("task.task_id"), nullable=False),
            sa.Column("project_id", sa.String(36), sa.ForeignKey("project.project_id"), nullable=False),
            sa.Column("tool_name", sa.String(64), nullable=False),
            sa.Column("input_hash", sa.String(64), nullable=False),
            sa.Column("output_hash", sa.String(64), nullable=True),
            sa.Column("status", sa.String(16), nullable=False),
            sa.Column("isolation_level", sa.String(32), nullable=True),
            sa.Column("exit_code", sa.Integer(), nullable=True),
            sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("stdout", sa.Text(), nullable=True),
            sa.Column("stderr", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )

    existing_cols = {col["name"] for col in inspector.get_columns("change_manifest_entry")}
    columns_to_add = [
        sa.Column("execution_id", sa.String(36), nullable=True),
        sa.Column("operation_type", sa.String(32), nullable=True),
        sa.Column("tool_name", sa.String(64), nullable=True),
        sa.Column("result_status", sa.String(16), nullable=True),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=True),
    ]
    for column in columns_to_add:
        if column.name not in existing_cols:
            op.add_column("change_manifest_entry", column)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "change_manifest_entry" in tables:
        existing_cols = {col["name"] for col in inspector.get_columns("change_manifest_entry")}
        cols_to_drop = [
            col_name
            for col_name in ("recorded_at", "result_status", "tool_name", "operation_type", "execution_id")
            if col_name in existing_cols
        ]
        if cols_to_drop:
            with op.batch_alter_table(
                "change_manifest_entry",
                table_args=(
                    sa.CheckConstraint(
                        "change_type IN ('ADDED','MODIFIED','DELETED','UNCHANGED')",
                        name="ck_change_manifest_entry_change_type",
                    ),
                ),
            ) as batch_op:
                for col_name in cols_to_drop:
                    batch_op.drop_column(col_name)

    if "tool_operation_audit" in tables:
        op.drop_table("tool_operation_audit")
