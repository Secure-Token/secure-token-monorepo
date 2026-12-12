"""Record Qwen evaluation usage and version metadata."""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e4f7a2c9136b"
down_revision: str | Sequence[str] | None = "d2e6b31a904f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    existing = {column["name"] for column in sa.inspect(bind).get_columns("claim_evaluation")}
    for column in (
        sa.Column("model_version", sa.String(128), nullable=True),
        sa.Column("input_tokens", sa.BigInteger(), nullable=True),
        sa.Column("output_tokens", sa.BigInteger(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
    ):
        if column.name not in existing:
            op.add_column("claim_evaluation", column)


def downgrade() -> None:
    existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("claim_evaluation")}
    for name in ("latency_ms", "output_tokens", "input_tokens", "model_version"):
        if name in existing:
            op.drop_column("claim_evaluation", name)
