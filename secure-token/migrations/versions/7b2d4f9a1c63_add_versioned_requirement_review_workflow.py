"""Persist hidden source snapshots, review revisions, documents, and harness handoff."""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "7b2d4f9a1c63"
down_revision: str | Sequence[str] | None = "f6a3c2d9081e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    existing_tables = set(sa.inspect(op.get_bind()).get_table_names())
    workflow_tables = {
        "requirement_source_snapshot", "requirements_review", "project_document",
        "harness_handoff", "requirement_post_snapshot",
    }
    # The base migration creates the current ORM metadata. In that case these
    # tables already exist; the guard keeps a fresh full-schema install safe.
    if workflow_tables.issubset(existing_tables):
        return
    op.create_table(
        "requirement_source_snapshot",
        sa.Column("source_snapshot_id", sa.String(36), primary_key=True),
        sa.Column("task_id", sa.String(36), sa.ForeignKey("task.task_id"), nullable=False),
        sa.Column("parent_snapshot_id", sa.String(36), sa.ForeignKey("requirement_source_snapshot.source_snapshot_id")),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("raw_input", sa.Text(), nullable=False),
        sa.Column("raw_input_sha256", sa.String(64), nullable=False),
        sa.Column("repository_json", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("source_items_json", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("snapshot_sha256", sa.String(64), nullable=False),
        sa.Column("canonicalization", sa.String(32), nullable=False, server_default="JSON_SORTED_V1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("task_id", "version_no", name="uq_source_snapshot_task_version"),
    )
    op.create_table(
        "requirements_review",
        sa.Column("review_id", sa.String(36), primary_key=True),
        sa.Column("task_id", sa.String(36), sa.ForeignKey("task.task_id"), nullable=False),
        sa.Column("source_snapshot_id", sa.String(36), sa.ForeignKey("requirement_source_snapshot.source_snapshot_id"), nullable=False),
        sa.Column("parent_review_id", sa.String(36), sa.ForeignKey("requirements_review.review_id")),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("review_json", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("document_markdown", sa.Text(), nullable=False),
        sa.Column("document_sha256", sa.String(64), nullable=False),
        sa.Column("review_sha256", sa.String(64), nullable=False),
        sa.Column("state", sa.String(24), nullable=False, server_default="DRAFT"),
        sa.Column("model_id", sa.String(128), nullable=False),
        sa.Column("accepted_by_user_id", sa.String(36), sa.ForeignKey("user_account.user_id")),
        sa.Column("accepted_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("task_id", "version_no", name="uq_requirements_review_task_version"),
    )
    op.create_table(
        "project_document",
        sa.Column("document_id", sa.String(36), primary_key=True),
        sa.Column("review_id", sa.String(36), sa.ForeignKey("requirements_review.review_id"), nullable=False),
        sa.Column("document_type", sa.String(32), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("content_markdown", sa.Text(), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("state", sa.String(24), nullable=False, server_default="DRAFT"),
        sa.Column("accepted_by_user_id", sa.String(36), sa.ForeignKey("user_account.user_id")),
        sa.Column("accepted_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "harness_handoff",
        sa.Column("handoff_id", sa.String(36), primary_key=True),
        sa.Column("task_id", sa.String(36), sa.ForeignKey("task.task_id"), nullable=False),
        sa.Column("review_id", sa.String(36), sa.ForeignKey("requirements_review.review_id"), nullable=False),
        sa.Column("package_json", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("package_sha256", sa.String(64), nullable=False, unique=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="READY"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "requirement_post_snapshot",
        sa.Column("post_snapshot_id", sa.String(36), primary_key=True),
        sa.Column("handoff_id", sa.String(36), sa.ForeignKey("harness_handoff.handoff_id"), nullable=True),
        sa.Column("output_json", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("output_sha256", sa.String(64), nullable=False),
        sa.Column("evaluation_json", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("requirement_post_snapshot")
    op.drop_table("harness_handoff")
    op.drop_table("project_document")
    op.drop_table("requirements_review")
    op.drop_table("requirement_source_snapshot")
