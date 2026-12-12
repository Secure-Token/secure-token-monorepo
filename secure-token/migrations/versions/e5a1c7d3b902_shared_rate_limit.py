"""Shared rate limiting: one row per request, so every API instance sees the same sliding window.

Revision ID: e5a1c7d3b902
Revises: d7e2a9c4b1f6
"""
from src.st_app.migration_ddl import execute

revision = "e5a1c7d3b902"
down_revision = "d7e2a9c4b1f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute("""CREATE TABLE IF NOT EXISTS rate_limit_hit (
        hit_id BIGSERIAL PRIMARY KEY,
        bucket VARCHAR(32) NOT NULL,
        key_hash CHAR(64) NOT NULL,
        hit_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""")
    execute("CREATE INDEX IF NOT EXISTS ix_rate_limit_hit_window ON rate_limit_hit (bucket, key_hash, hit_at)")


def downgrade() -> None:
    execute("DROP TABLE IF EXISTS rate_limit_hit")
