"""Reconcile identity timestamp nullability with the ORM (spec 13 §13.10 drift gate).

Revision b1d2e3f4a501 created these timestamps nullable while the ORM declares them NOT NULL.
Mutable tables are backfilled from the closest authoritative timestamp before enforcing NOT NULL.
Append-only history (audit/security/login events) is never rewritten: if a NULL exists there the
upgrade stops and asks for a forward-fix, instead of silently editing immutable history.

Revision ID: e1c5a7b9d203
Revises: d8b4f1a2c3e5
"""
from alembic import op

revision = "e1c5a7b9d203"
down_revision = "d8b4f1a2c3e5"
branch_labels = None
depends_on = None

# table -> [(column, backfill expression)]
COLUMNS = {
    "audit_event": [("metadata_json", "'{}'::json"), ("occurred_at", "now()")],
    "security_event": [("metadata_json", "'{}'::json"), ("occurred_at", "now()")],
    "auth_credential": [("created_at", "now()"), ("updated_at", "created_at"), ("password_changed_at", "created_at")],
    "auth_login_event": [("occurred_at", "now()")],
    "auth_session": [("created_at", "now()"), ("last_seen_at", "created_at")],
    "agent_identity": [("created_at", "now()"), ("updated_at", "created_at")],
    "project_invitation": [("created_at", "now()")],
    "project_membership": [("joined_at", "now()"), ("updated_at", "joined_at")],
    "agent_grant": [("created_at", "now()")],
}


APPEND_ONLY = {"audit_event", "security_event", "auth_login_event"}


def upgrade() -> None:
    for table, columns in COLUMNS.items():
        for column, backfill in columns:
            if table in APPEND_ONLY:
                op.execute(f"""DO $$ BEGIN
                    IF EXISTS (SELECT 1 FROM {table} WHERE {column} IS NULL) THEN
                        RAISE EXCEPTION '{table}.{column} has NULL rows; append-only history needs a forward-fix';
                    END IF; END $$""")
            else:
                op.execute(f"UPDATE {table} SET {column} = {backfill} WHERE {column} IS NULL")
            op.execute(f"ALTER TABLE {table} ALTER COLUMN {column} SET NOT NULL")


def downgrade() -> None:
    for table, columns in COLUMNS.items():
        for column, _ in columns:
            op.execute(f"ALTER TABLE {table} ALTER COLUMN {column} DROP NOT NULL")
