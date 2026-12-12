"""Transactional outbox and in-app notifications.

Revision ID: b3e5f7a9c021
Revises: a2d4f6b8c015
"""
from src.st_app.migration_ddl import execute

revision = "b3e5f7a9c021"
down_revision = "a2d4f6b8c015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute("""CREATE TABLE core_outbox (
        event_id VARCHAR(36) PRIMARY KEY,
        project_id VARCHAR(36) REFERENCES project(project_id),
        event_type VARCHAR(64) NOT NULL,
        payload JSON NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        available_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        dispatched_at TIMESTAMPTZ,
        dead_at TIMESTAMPTZ,
        attempts INTEGER NOT NULL DEFAULT 0,
        last_error TEXT
    )""")
    execute("CREATE INDEX ix_core_outbox_pending ON core_outbox (available_at) "
            "WHERE dispatched_at IS NULL AND dead_at IS NULL")
    execute("""CREATE TABLE notification (
        notification_id VARCHAR(36) PRIMARY KEY,
        recipient_id VARCHAR(36) NOT NULL REFERENCES user_account(user_id),
        project_id VARCHAR(36) REFERENCES project(project_id),
        event_id VARCHAR(36) NOT NULL,
        kind VARCHAR(64) NOT NULL,
        title VARCHAR(300) NOT NULL,
        body TEXT,
        link VARCHAR(500),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        read_at TIMESTAMPTZ,
        CONSTRAINT uq_notification_event_recipient UNIQUE (event_id, recipient_id)
    )""")
    execute("CREATE INDEX ix_notification_recipient ON notification (recipient_id, read_at, created_at)")


def downgrade() -> None:
    execute("DROP TABLE IF EXISTS notification")
    execute("DROP TABLE IF EXISTS core_outbox")
