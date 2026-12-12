"""Record tool mutations separately from sealed change manifests

Revision ID: c3f1a9d70b42
Revises: b6d4a8c2e901
Create Date: 2026-12-04
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c3f1a9d70b42"
down_revision: str | Sequence[str] | None = "b6d4a8c2e901"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The initial revision builds from current models, so a fresh database already has the table.
    if "tool_mutation" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "tool_mutation",
        sa.Column("mutation_id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("task_id", sa.String(36), sa.ForeignKey("task.task_id"), nullable=False),
        sa.Column("execution_id", sa.String(36), sa.ForeignKey("workflow_execution.execution_id")),
        sa.Column("tool_name", sa.String(64), nullable=False),
        sa.Column("file_path", sa.Text(), nullable=False),
        sa.Column("change_type", sa.String(16), nullable=False),
        sa.Column("before_sha256", sa.String(64)),
        sa.Column("after_sha256", sa.String(64)),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("change_type IN ('ADDED','MODIFIED','DELETED','UNCHANGED')"),
    )


def downgrade() -> None:
    if "tool_mutation" in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table("tool_mutation")
