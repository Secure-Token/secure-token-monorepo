"""Add claim appeal records and decision timestamps."""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f6a3c2d9081e"
down_revision: str | Sequence[str] | None = "e4f7a2c9136b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("claim")}
    if "decision_at" not in columns:
        op.add_column("claim", sa.Column("decision_at", sa.DateTime(timezone=True), nullable=True))
    if "claim_appeal" not in sa.inspect(bind).get_table_names():
        op.create_table(
        "claim_appeal",
        sa.Column("appeal_id", sa.String(36), primary_key=True),
        sa.Column("claim_id", sa.String(36), sa.ForeignKey("claim.claim_id"), nullable=False),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("user_account.user_id"), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False, unique=True),
        sa.Column("statement", sa.Text(), nullable=False),
        sa.Column("evidence_refs_json", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("status", sa.String(24), nullable=False, server_default="PENDING_REVIEW"),
        sa.Column("decision_reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    if "claim_appeal" in sa.inspect(bind).get_table_names():
        op.drop_table("claim_appeal")
    if "decision_at" in {column["name"] for column in sa.inspect(bind).get_columns("claim")}:
        op.drop_column("claim", "decision_at")
