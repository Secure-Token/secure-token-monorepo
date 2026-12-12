"""Add policy terms to submitted claims.

Revision ID: c1f8a4d2e607
Revises: b6d4a8c2e901
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c1f8a4d2e607"
down_revision: str | Sequence[str] | None = "b6d4a8c2e901"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    existing = {column["name"] for column in sa.inspect(bind).get_columns("claim")}
    columns = (
        sa.Column("policy_id", sa.String(120), nullable=False, server_default="LEGACY"),
        sa.Column("coverage_limit", sa.Numeric(18, 6), nullable=False, server_default="0"),
        sa.Column("deductible", sa.Numeric(18, 6), nullable=False, server_default="0"),
    )
    for column in columns:
        if column.name not in existing:
            op.add_column("claim", column)


def downgrade() -> None:
    existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("claim")}
    for name in ("deductible", "coverage_limit", "policy_id"):
        if name in existing:
            op.drop_column("claim", name)
