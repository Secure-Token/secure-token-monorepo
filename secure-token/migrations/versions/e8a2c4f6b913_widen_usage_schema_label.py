"""Widen token_usage_snapshot.provider_schema_version to 128 (Gemini's label is 37 characters).

Revision ID: e8a2c4f6b913
Revises: d5c7e9a1b246
"""
import sqlalchemy as sa
from alembic import op

revision = "e8a2c4f6b913"
down_revision = "d5c7e9a1b246"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("token_usage_snapshot", "provider_schema_version", type_=sa.String(128),
                    existing_type=sa.String(32), existing_nullable=True)


def downgrade() -> None:
    op.execute("UPDATE token_usage_snapshot SET provider_schema_version = left(provider_schema_version, 32)")
    op.alter_column("token_usage_snapshot", "provider_schema_version", type_=sa.String(32),
                    existing_type=sa.String(128), existing_nullable=True)
