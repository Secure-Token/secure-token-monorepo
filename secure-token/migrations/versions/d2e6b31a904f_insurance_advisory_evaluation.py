"""Persist claim statements and schema-validated insurance evaluations."""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d2e6b31a904f"
down_revision: str | Sequence[str] | None = ("c1f8a4d2e607", "c3f1a9d70b42")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())

    def add_missing(table: str, column: sa.Column) -> None:
        existing = {item["name"] for item in sa.inspect(bind).get_columns(table)}
        if column.name not in existing:
            op.add_column(table, column)

    calculation_columns = {item["name"] for item in sa.inspect(bind).get_columns("calculation")}
    if "pricing_schedule_id" not in calculation_columns:
        with op.batch_alter_table("calculation") as batch:
            batch.add_column(sa.Column("pricing_schedule_id", sa.String(36), nullable=True))
            batch.create_foreign_key("fk_calculation_pricing_schedule", "pricing_schedule", ["pricing_schedule_id"], ["schedule_id"])
    line_columns = {item["name"] for item in sa.inspect(bind).get_columns("calculation_line")}
    line_additions = [
        sa.Column("usage_id", sa.String(36), nullable=True),
        sa.Column("rate_id", sa.String(36), nullable=True),
        sa.Column("input_tokens", sa.BigInteger(), nullable=True),
        sa.Column("output_tokens", sa.BigInteger(), nullable=True),
        sa.Column("eligible_input_tokens", sa.BigInteger(), nullable=True),
        sa.Column("eligible_output_tokens", sa.BigInteger(), nullable=True),
        sa.Column("rate_per_million", sa.Numeric(18, 6), nullable=True),
        sa.Column("rounding_method", sa.String(32), nullable=True),
    ]
    missing_line_columns = [column for column in line_additions if column.name not in line_columns]
    if missing_line_columns:
        with op.batch_alter_table("calculation_line") as batch:
            for column in missing_line_columns:
                batch.add_column(column)
            if "usage_id" not in line_columns:
                batch.create_foreign_key("fk_calculation_line_usage", "token_usage_snapshot", ["usage_id"], ["usage_id"])
            if "rate_id" not in line_columns:
                batch.create_foreign_key("fk_calculation_line_rate", "pricing_rate", ["rate_id"], ["rate_id"])
    for column in (
        sa.Column("reason", sa.String(32), nullable=False, server_default="UNCLEAR"),
        sa.Column("claimant_statement", sa.Text(), nullable=False, server_default=""),
        sa.Column("response_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("decision_reason", sa.Text(), nullable=True),
    ):
        add_missing("claim", column)
    if "claim_evaluation" not in tables:
        op.create_table(
            "claim_evaluation",
            sa.Column("evaluation_id", sa.String(36), primary_key=True),
            sa.Column("claim_id", sa.String(36), sa.ForeignKey("claim.claim_id"), nullable=False),
            sa.Column("evaluation_status", sa.String(24), nullable=False),
            sa.Column("provider", sa.String(64), nullable=False, server_default="ollama"),
            sa.Column("model", sa.String(128), nullable=False, server_default="qwen3:4b"),
            sa.Column("schema_version", sa.String(32), nullable=False, server_default="1.0.0"),
            sa.Column("recommendation", sa.String(32), nullable=False, server_default="RECOMMEND_MANUAL_REVIEW"),
            sa.Column("confidence", sa.Numeric(5, 4), nullable=True),
            sa.Column("output_json", sa.JSON(), nullable=False, server_default="{}"),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "claim_evaluation" in tables:
        op.drop_table("claim_evaluation")
    for table, names in (
        ("calculation_line", ("rounding_method", "rate_per_million", "eligible_output_tokens", "eligible_input_tokens", "output_tokens", "input_tokens", "rate_id", "usage_id")),
        ("calculation", ("pricing_schedule_id",)),
    ):
        columns = {column["name"] for column in sa.inspect(bind).get_columns(table)}
        dropping = set(names) & columns
        if not dropping:
            continue
        convention = {"fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s"}
        foreign_keys = sa.inspect(bind).get_foreign_keys(table)
        with op.batch_alter_table(table, naming_convention=convention) as batch:
            for foreign_key in foreign_keys:
                constrained = foreign_key.get("constrained_columns") or []
                if dropping.intersection(constrained):
                    column = constrained[0]
                    referred = foreign_key.get("referred_table") or "unknown"
                    name = foreign_key.get("name") or f"fk_{table}_{column}_{referred}"
                    batch.drop_constraint(name, type_="foreignkey")
            for name in names:
                if name in dropping:
                    batch.drop_column(name)
    claim_columns = {column["name"] for column in sa.inspect(bind).get_columns("claim")}
    for name in ("decision_reason", "response_text", "claimant_statement", "reason"):
        if name in claim_columns:
            op.drop_column("claim", name)
