"""Escalation chain, project archive and monthly budgets, reviewer inline comments.

Revision ID: f1c3e5a7b904
Revises: e5a1c7d3b902
"""
from src.st_app.migration_ddl import execute

revision = "f1c3e5a7b904"
down_revision = "e5a1c7d3b902"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute("""CREATE TABLE escalation (
        escalation_id VARCHAR(36) PRIMARY KEY,
        project_id VARCHAR(36) NOT NULL REFERENCES project(project_id),
        task_id VARCHAR(36) REFERENCES task(task_id),
        kind VARCHAR(16) NOT NULL,
        raised_by VARCHAR(36) NOT NULL REFERENCES user_account(user_id),
        raised_by_role VARCHAR(16) NOT NULL,
        tier VARCHAR(8) NOT NULL,
        state VARCHAR(16) NOT NULL DEFAULT 'OPEN',
        subject VARCHAR(200) NOT NULL,
        body TEXT NOT NULL,
        target_type VARCHAR(32),
        target_id VARCHAR(64),
        requested_role VARCHAR(16),
        resolution_note TEXT,
        handled_by VARCHAR(36),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        closed_at TIMESTAMPTZ,
        CONSTRAINT ck_escalation_kind CHECK (kind IN ('REPORT', 'APPEAL', 'ACCESS_REQUEST')),
        CONSTRAINT ck_escalation_state CHECK (state IN ('OPEN', 'ACKNOWLEDGED', 'RESOLVED', 'REJECTED', 'WITHDRAWN')),
        CONSTRAINT ck_escalation_tier CHECK (tier IN ('ADMIN', 'OWNER'))
    )""")
    execute("CREATE INDEX ix_escalation_project_tier_state ON escalation (project_id, tier, state)")
    execute("CREATE INDEX ix_escalation_raised_by ON escalation (raised_by)")
    execute("""CREATE TABLE escalation_event (
        event_id VARCHAR(36) PRIMARY KEY,
        escalation_id VARCHAR(36) NOT NULL REFERENCES escalation(escalation_id),
        actor_id VARCHAR(36) NOT NULL,
        actor_role VARCHAR(16) NOT NULL,
        action VARCHAR(16) NOT NULL,
        from_state VARCHAR(16),
        to_state VARCHAR(16) NOT NULL,
        from_tier VARCHAR(8),
        to_tier VARCHAR(8) NOT NULL,
        note TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""")
    execute("CREATE INDEX ix_escalation_event_escalation ON escalation_event (escalation_id, created_at)")
    execute("""CREATE TABLE review_comment (
        comment_id VARCHAR(36) PRIMARY KEY,
        task_id VARCHAR(36) NOT NULL REFERENCES task(task_id),
        project_id VARCHAR(36) NOT NULL REFERENCES project(project_id),
        author_id VARCHAR(36) NOT NULL,
        path TEXT NOT NULL,
        line INTEGER,
        body TEXT NOT NULL,
        verdict VARCHAR(16) NOT NULL DEFAULT 'COMMENT',
        resolved_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT ck_review_comment_verdict CHECK (verdict IN ('COMMENT', 'REQUEST_CHANGES', 'APPROVE_FILE'))
    )""")
    execute("CREATE INDEX ix_review_comment_task ON review_comment (task_id, path)")
    for ddl in ("ADD COLUMN archived_at TIMESTAMPTZ", "ADD COLUMN archived_by VARCHAR(36)",
                "ADD COLUMN monthly_token_budget BIGINT",
                "ADD COLUMN budget_alert_percent INTEGER NOT NULL DEFAULT 80",
                "ADD COLUMN budget_alerted_month VARCHAR(7)"):
        execute(f"ALTER TABLE project {ddl}")


def downgrade() -> None:
    for column in ("budget_alerted_month", "budget_alert_percent", "monthly_token_budget", "archived_by",
                   "archived_at"):
        execute(f"ALTER TABLE project DROP COLUMN IF EXISTS {column}")
    execute("DROP TABLE IF EXISTS review_comment")
    execute("DROP TABLE IF EXISTS escalation_event")
    execute("DROP TABLE IF EXISTS escalation")
