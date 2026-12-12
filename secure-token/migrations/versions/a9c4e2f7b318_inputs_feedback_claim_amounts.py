"""Task inputs (uploads and tagged files), user feedback, claim amounts and claim context on Core.

Revision ID: a9c4e2f7b318
Revises: f3b8c1d9e472
"""

from src.st_app.migration_ddl import execute

revision = "a9c4e2f7b318"
down_revision = "f3b8c1d9e472"
branch_labels = None
depends_on = None

DDL = [
    """CREATE TABLE task_input (
        input_id VARCHAR(36) NOT NULL PRIMARY KEY,
        task_id VARCHAR(36) NOT NULL REFERENCES task (task_id),
        project_id VARCHAR(36) NOT NULL REFERENCES project (project_id),
        input_kind VARCHAR(16) NOT NULL,
        file_name VARCHAR(255),
        repository_path TEXT,
        artifact_id VARCHAR(36) REFERENCES artifact_registry (artifact_id),
        mime_type VARCHAR(128),
        byte_size BIGINT,
        sha256 VARCHAR(64),
        status VARCHAR(16) NOT NULL DEFAULT 'ACCEPTED',
        rejection_reason VARCHAR(255),
        source_actor_id VARCHAR(36) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
        CONSTRAINT ck_task_input_kind CHECK (input_kind IN ('FILE','REPOSITORY_FILE','LINK','ARCHIVE','IMAGE')),
        CONSTRAINT ck_task_input_status CHECK (status IN ('ACCEPTED','REJECTED'))
    )""",
    "CREATE INDEX ix_task_input_task ON task_input (task_id, created_at)",
    """CREATE TABLE feedback_event (
        feedback_id VARCHAR(36) NOT NULL PRIMARY KEY,
        project_id VARCHAR(36) NOT NULL REFERENCES project (project_id),
        task_id VARCHAR(36) REFERENCES task (task_id),
        target_type VARCHAR(16) NOT NULL,
        target_id VARCHAR(64),
        model_call_id VARCHAR(36),
        agent_run_id VARCHAR(36),
        plan_task_id VARCHAR(36),
        actor_id VARCHAR(36) NOT NULL,
        category VARCHAR(24) NOT NULL,
        severity VARCHAR(8) NOT NULL DEFAULT 'MEDIUM',
        reason TEXT NOT NULL,
        disposition VARCHAR(16) NOT NULL DEFAULT 'OPEN',
        created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
        resolved_at TIMESTAMP WITH TIME ZONE,
        CONSTRAINT ck_feedback_target CHECK (target_type IN ('CHAT_REPLY','SPEC','DOCUMENT','PLAN_TASK','AGENT_STEP','TASK')),
        CONSTRAINT ck_feedback_category CHECK (category IN ('WRONG','INCOMPLETE','BROKE_SOMETHING','TOO_SLOW','UNSAFE','OTHER')),
        CONSTRAINT ck_feedback_severity CHECK (severity IN ('LOW','MEDIUM','HIGH')),
        CONSTRAINT ck_feedback_disposition CHECK (disposition IN ('OPEN','ACCEPTED','REJECTED','FIXED'))
    )""",
    "CREATE INDEX ix_feedback_project ON feedback_event (project_id, created_at)",
    "CREATE INDEX ix_feedback_task ON feedback_event (task_id)",
    """CREATE TABLE feedback_resolution (
        resolution_id VARCHAR(36) NOT NULL PRIMARY KEY,
        feedback_id VARCHAR(36) NOT NULL REFERENCES feedback_event (feedback_id),
        resolver_id VARCHAR(36) NOT NULL,
        disposition VARCHAR(16) NOT NULL,
        note TEXT,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
    )""",
    "ALTER TABLE pool_claim_status_projection ADD COLUMN credit_quantity NUMERIC(18, 4)",
    "ALTER TABLE pool_claim_status_projection ADD COLUMN settled_credits NUMERIC(18, 4)",
    "ALTER TABLE pool_claim_status_projection ADD COLUMN currency VARCHAR(16)",
    "ALTER TABLE pool_claim_status_projection ADD COLUMN reason_code VARCHAR(64)",
    "ALTER TABLE core_evidence_export ADD COLUMN claim_context JSON",
]


def upgrade() -> None:
    for statement in DDL:
        execute(statement)


def downgrade() -> None:
    for statement in ("ALTER TABLE core_evidence_export DROP COLUMN IF EXISTS claim_context",
                      "ALTER TABLE pool_claim_status_projection DROP COLUMN IF EXISTS reason_code",
                      "ALTER TABLE pool_claim_status_projection DROP COLUMN IF EXISTS currency",
                      "ALTER TABLE pool_claim_status_projection DROP COLUMN IF EXISTS settled_credits",
                      "ALTER TABLE pool_claim_status_projection DROP COLUMN IF EXISTS credit_quantity",
                      "DROP TABLE IF EXISTS feedback_resolution", "DROP TABLE IF EXISTS feedback_event",
                      "DROP TABLE IF EXISTS task_input"):
        execute(statement)
