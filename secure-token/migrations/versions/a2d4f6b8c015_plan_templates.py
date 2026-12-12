"""Plan templates saved from successful plans.

Revision ID: a2d4f6b8c015
Revises: f1c3e5a7b904
"""
from src.st_app.migration_ddl import execute

revision = "a2d4f6b8c015"
down_revision = "f1c3e5a7b904"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute("""CREATE TABLE plan_template (
        template_id VARCHAR(36) PRIMARY KEY,
        project_id VARCHAR(36) NOT NULL REFERENCES project(project_id),
        name VARCHAR(120) NOT NULL,
        description TEXT,
        tasks JSON NOT NULL,
        source_plan_id VARCHAR(36),
        created_by VARCHAR(36) NOT NULL,
        use_count INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""")
    execute("CREATE INDEX ix_plan_template_project ON plan_template (project_id, name)")


def downgrade() -> None:
    execute("DROP TABLE IF EXISTS plan_template")
