"""Allow post-snapshots without a requirements review handoff."""
import sqlalchemy as sa
from alembic import op

revision = "aa12c34d5678"
down_revision = "9c4a1f2e6b80"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "requirement_post_snapshot" in sa.inspect(bind).get_table_names():
        op.alter_column(
            "requirement_post_snapshot",
            "handoff_id",
            existing_type=sa.String(length=36),
            nullable=True,
        )


def downgrade() -> None:
    bind = op.get_bind()
    if "requirement_post_snapshot" in sa.inspect(bind).get_table_names():
        op.execute(
            "DELETE FROM requirement_post_snapshot WHERE handoff_id IS NULL"
        )
        op.alter_column(
            "requirement_post_snapshot",
            "handoff_id",
            existing_type=sa.String(length=36),
            nullable=False,
        )
