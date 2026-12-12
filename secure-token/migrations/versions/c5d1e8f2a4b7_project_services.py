"""Local services per project (start/stop by owners and admins).

Revision ID: c5d1e8f2a4b7
Revises: b4e8d2a6c913
"""

from src.st_app.migration_ddl import execute

revision = "c5d1e8f2a4b7"
down_revision = "b4e8d2a6c913"
branch_labels = None
depends_on = None

DDL = [
    """CREATE TABLE project_service (
        service_id VARCHAR(36) NOT NULL PRIMARY KEY,
        project_id VARCHAR(36) NOT NULL REFERENCES project (project_id),
        name VARCHAR(64) NOT NULL,
        command JSON NOT NULL,
        working_dir VARCHAR(512) NOT NULL DEFAULT '.',
        port INTEGER,
        status VARCHAR(16) NOT NULL DEFAULT 'STOPPED',
        pid INTEGER,
        exit_code INTEGER,
        created_by_user_id VARCHAR(36) NOT NULL REFERENCES user_account (user_id),
        created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
        started_at TIMESTAMP WITH TIME ZONE,
        stopped_at TIMESTAMP WITH TIME ZONE,
        CONSTRAINT uq_project_service_name UNIQUE (project_id, name),
        CONSTRAINT ck_project_service_status CHECK (status IN ('STOPPED','RUNNING','EXITED')),
        CONSTRAINT ck_project_service_port CHECK (port IS NULL OR port BETWEEN 1024 AND 65535)
    )""",
]


def upgrade() -> None:
    for statement in DDL:
        execute(statement)


def downgrade() -> None:
    execute("DROP TABLE IF EXISTS project_service")
