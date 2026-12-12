"""Stored chat threads, the REVIEWER project role, custom agent instructions, per-attempt model record.

Revision ID: b4e8d2a6c913
Revises: a9c4e2f7b318
"""

from src.st_app.migration_ddl import execute

revision = "b4e8d2a6c913"
down_revision = "a9c4e2f7b318"
branch_labels = None
depends_on = None

DDL = [
    """CREATE TABLE conversation (
        conversation_id VARCHAR(36) NOT NULL PRIMARY KEY,
        project_id VARCHAR(36) NOT NULL REFERENCES project (project_id),
        kind VARCHAR(16) NOT NULL,
        owner_user_id VARCHAR(36) REFERENCES user_account (user_id),
        task_id VARCHAR(36) REFERENCES task (task_id),
        last_seq INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
        CONSTRAINT ck_conversation_kind CHECK (kind IN ('WORKSPACE','TASK')),
        CONSTRAINT ck_conversation_scope CHECK ((kind = 'WORKSPACE' AND owner_user_id IS NOT NULL AND task_id IS NULL)
                                               OR (kind = 'TASK' AND task_id IS NOT NULL))
    )""",
    # one workspace thread per person per project, one thread per task (also guards concurrent creation)
    "CREATE UNIQUE INDEX uq_conversation_workspace ON conversation (project_id, owner_user_id) WHERE kind = 'WORKSPACE'",
    "CREATE UNIQUE INDEX uq_conversation_task ON conversation (task_id) WHERE kind = 'TASK'",
    """CREATE TABLE conversation_message (
        message_id VARCHAR(36) NOT NULL PRIMARY KEY,
        conversation_id VARCHAR(36) NOT NULL REFERENCES conversation (conversation_id),
        seq INTEGER NOT NULL,
        role VARCHAR(16) NOT NULL,
        author_id VARCHAR(36),
        text TEXT NOT NULL DEFAULT '',
        task_id VARCHAR(36) REFERENCES task (task_id),
        model_call_id VARCHAR(36),
        meta_json JSON NOT NULL DEFAULT '{}',
        created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
        CONSTRAINT uq_conversation_message_seq UNIQUE (conversation_id, seq),
        CONSTRAINT ck_conversation_message_role CHECK (role IN ('user','assistant','event'))
    )""",
    "CREATE INDEX ix_conversation_message_task ON conversation_message (task_id)",
    "ALTER TABLE project_membership DROP CONSTRAINT IF EXISTS ck_project_membership_role",
    ("ALTER TABLE project_membership ADD CONSTRAINT ck_project_membership_role "
    "CHECK (role IN ('OWNER','ADMIN','REVIEWER','MEMBER','VIEWER'))"),
    "ALTER TABLE agent_identity ADD COLUMN instructions_md TEXT",
    "ALTER TABLE plan_task ADD COLUMN attempt_model_keys JSON NOT NULL DEFAULT '[]'",
    "ALTER TABLE core_pool_integration ADD COLUMN reported_reserve_balance NUMERIC(18, 4)",
    "ALTER TABLE core_pool_integration ADD COLUMN reported_reserve_currency VARCHAR(16)",
    "ALTER TABLE core_pool_integration ADD COLUMN reported_reserve_at TIMESTAMP WITH TIME ZONE",
]


def upgrade() -> None:
    for statement in DDL:
        execute(statement)


def downgrade() -> None:
    for statement in ("ALTER TABLE core_pool_integration DROP COLUMN IF EXISTS reported_reserve_at",
                      "ALTER TABLE core_pool_integration DROP COLUMN IF EXISTS reported_reserve_currency",
                      "ALTER TABLE core_pool_integration DROP COLUMN IF EXISTS reported_reserve_balance",
                      "ALTER TABLE plan_task DROP COLUMN IF EXISTS attempt_model_keys",
                      "ALTER TABLE agent_identity DROP COLUMN IF EXISTS instructions_md",
                      "UPDATE project_membership SET role = 'MEMBER' WHERE role = 'REVIEWER'",
                      "ALTER TABLE project_membership DROP CONSTRAINT IF EXISTS ck_project_membership_role",
                      ("ALTER TABLE project_membership ADD CONSTRAINT ck_project_membership_role "
                      "CHECK (role IN ('OWNER','ADMIN','MEMBER','VIEWER'))"),
                      "DROP TABLE IF EXISTS conversation_message", "DROP TABLE IF EXISTS conversation"):
        execute(statement)
