"""Intent-aware intake, symbol/reference code index, research audit, agent grant limits.

Revision ID: f3b8c1d9e472
Revises: e7f9a1b3c246
"""

from src.st_app.migration_ddl import execute

revision = "f3b8c1d9e472"
down_revision = "e7f9a1b3c246"
branch_labels = None
depends_on = None

DDL = [
    "ALTER TABLE task ADD COLUMN task_kind VARCHAR(16)",
    "ALTER TABLE task ADD COLUMN intent_confidence FLOAT",
    "ALTER TABLE task ADD COLUMN intent_evidence JSON",
    "ALTER TABLE agent_grant ADD COLUMN max_tool_calls INTEGER",
    "ALTER TABLE agent_grant ADD COLUMN network_policy VARCHAR(16) NOT NULL DEFAULT 'NONE'",
    "ALTER TABLE agent_run ADD COLUMN tool_calls INTEGER NOT NULL DEFAULT 0",
    """CREATE TABLE code_symbol (
        symbol_id VARCHAR(36) NOT NULL PRIMARY KEY,
        project_id VARCHAR(36) NOT NULL REFERENCES project (project_id),
        index_file_id VARCHAR(36) NOT NULL REFERENCES repository_index_file (index_file_id),
        path TEXT NOT NULL,
        name VARCHAR(255) NOT NULL,
        qualname VARCHAR(512) NOT NULL,
        kind VARCHAR(16) NOT NULL,
        start_line INTEGER NOT NULL,
        end_line INTEGER NOT NULL,
        CONSTRAINT ck_code_symbol_kind CHECK (kind IN ('CLASS','FUNCTION','METHOD','VARIABLE','TYPE','HEADING'))
    )""",
    "CREATE INDEX ix_code_symbol_project_name ON code_symbol (project_id, name)",
    "CREATE INDEX ix_code_symbol_file ON code_symbol (index_file_id)",
    """CREATE TABLE code_reference (
        reference_id VARCHAR(36) NOT NULL PRIMARY KEY,
        project_id VARCHAR(36) NOT NULL REFERENCES project (project_id),
        index_file_id VARCHAR(36) NOT NULL REFERENCES repository_index_file (index_file_id),
        path TEXT NOT NULL,
        name VARCHAR(255) NOT NULL,
        kind VARCHAR(12) NOT NULL,
        line INTEGER NOT NULL,
        CONSTRAINT ck_code_reference_kind CHECK (kind IN ('CALL','IMPORT','ATTRIBUTE','NAME'))
    )""",
    "CREATE INDEX ix_code_reference_project_name ON code_reference (project_id, name)",
    "CREATE INDEX ix_code_reference_file ON code_reference (index_file_id)",
    """CREATE TABLE research_run (
        research_run_id VARCHAR(36) NOT NULL PRIMARY KEY,
        project_id VARCHAR(36) NOT NULL REFERENCES project (project_id),
        task_id VARCHAR(36) REFERENCES task (task_id),
        purpose VARCHAR(24) NOT NULL,
        status VARCHAR(16) NOT NULL,
        queries JSON NOT NULL,
        sources JSON NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        CONSTRAINT ck_research_run_status CHECK (status IN ('AVAILABLE','PARTIAL','NOT_CONFIGURED','SKIPPED','FAILED'))
    )""",
    "CREATE INDEX ix_research_run_task ON research_run (task_id, created_at)",
]


def upgrade() -> None:
    for statement in DDL:
        execute(statement)


def downgrade() -> None:
    for statement in ("DROP TABLE IF EXISTS research_run", "DROP TABLE IF EXISTS code_reference",
                      "DROP TABLE IF EXISTS code_symbol",
                      "ALTER TABLE agent_run DROP COLUMN IF EXISTS tool_calls",
                      "ALTER TABLE agent_grant DROP COLUMN IF EXISTS network_policy",
                      "ALTER TABLE agent_grant DROP COLUMN IF EXISTS max_tool_calls",
                      "ALTER TABLE task DROP COLUMN IF EXISTS intent_evidence",
                      "ALTER TABLE task DROP COLUMN IF EXISTS intent_confidence",
                      "ALTER TABLE task DROP COLUMN IF EXISTS task_kind"):
        execute(statement)
