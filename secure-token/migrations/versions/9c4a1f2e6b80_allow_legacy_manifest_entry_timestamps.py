"""Allow missing timestamps on legacy change-manifest entries."""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9c4a1f2e6b80"
down_revision: str | Sequence[str] | None = "8c4f6a2d1e90"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    columns = {
        column["name"]: column
        for column in sa.inspect(op.get_bind()).get_columns("change_manifest_entry")
    }
    recorded_at = columns.get("recorded_at")
    if recorded_at is not None and not recorded_at["nullable"]:
        with op.batch_alter_table("change_manifest_entry") as batch:
            batch.alter_column(
                "recorded_at",
                existing_type=sa.DateTime(timezone=True),
                nullable=True,
            )


def downgrade() -> None:
    with op.batch_alter_table("change_manifest_entry") as batch:
        batch.alter_column(
            "recorded_at",
            existing_type=sa.DateTime(timezone=True),
            nullable=False,
        )
