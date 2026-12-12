"""Add structured investigation and finding review state."""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "8c4f6a2d1e90"
down_revision: str | Sequence[str] | None = "7b2d4f9a1c63"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "investigation" in tables:
        existing = {item["name"] for item in sa.inspect(bind).get_columns("investigation")}
        additions = (
            sa.Column("purpose", sa.String(32), nullable=False, server_default="INITIAL_REVIEW"),
            sa.Column("outcome", sa.String(32), nullable=True),
            sa.Column("summary", sa.Text(), nullable=True),
            sa.Column("decision_reason", sa.Text(), nullable=True),
            sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        )
        missing = [column for column in additions if column.name not in existing]
        assigned_to_missing = "assigned_to" not in existing
        if missing or assigned_to_missing:
            with op.batch_alter_table("investigation") as batch:
                for column in missing:
                    batch.add_column(column)
                if assigned_to_missing:
                    batch.add_column(sa.Column("assigned_to", sa.String(36), nullable=True))
                    batch.create_foreign_key(
                        "fk_investigation_assigned_to_user", "user_account", ["assigned_to"], ["user_id"]
                    )
    if "finding" in tables:
        existing = {item["name"] for item in sa.inspect(bind).get_columns("finding")}
        additions = (
            sa.Column("scope_type", sa.String(24), nullable=False, server_default="INTERACTION"),
            sa.Column("scope_id", sa.String(36), nullable=True),
            sa.Column("responsible_party", sa.String(24), nullable=False, server_default="UNKNOWN"),
            sa.Column("severity", sa.String(16), nullable=False, server_default="MEDIUM"),
            sa.Column("finding_status", sa.String(24), nullable=False, server_default="PROPOSED"),
            sa.Column("description", sa.Text(), nullable=False, server_default=""),
            sa.Column("reviewer_reason", sa.Text(), nullable=True),
        )
        for column in additions:
            if column.name not in existing:
                op.add_column("finding", column)


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "finding" in tables:
        existing = {item["name"] for item in sa.inspect(bind).get_columns("finding")}
        for name in ("reviewer_reason", "description", "finding_status", "severity", "responsible_party", "scope_id", "scope_type"):
            if name in existing:
                op.drop_column("finding", name)
    if "investigation" in tables:
        existing = {item["name"] for item in sa.inspect(bind).get_columns("investigation")}
        if "assigned_to" in existing:
            with op.batch_alter_table("investigation") as batch:
                batch.drop_column("assigned_to")
        for name in ("closed_at", "decision_reason", "summary", "outcome", "purpose"):
            if name in existing:
                op.drop_column("investigation", name)
