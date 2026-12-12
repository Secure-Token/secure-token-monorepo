"""Child 06 review decisions (append-only, hash-bound, optimistic sequence).

Revision ID: d4e6f8a0b135
Revises: c9d1e3f5a702
"""

from src.st_app.migration_ddl import execute

revision = "d4e6f8a0b135"
down_revision = "c9d1e3f5a702"
branch_labels = None
depends_on = None

DDL = "CREATE TABLE review_decision (\n\tdecision_id VARCHAR(36) NOT NULL, \n\tproject_id VARCHAR(36) NOT NULL, \n\ttask_id VARCHAR(36) NOT NULL, \n\tobject_type VARCHAR(24) NOT NULL, \n\tobject_id VARCHAR(36) NOT NULL, \n\tobject_hash VARCHAR(64) NOT NULL, \n\tsequence_no INTEGER NOT NULL, \n\tdecision VARCHAR(16) NOT NULL, \n\titem_code VARCHAR(128), \n\titem_class VARCHAR(48), \n\treason TEXT NOT NULL, \n\twaiver_scope VARCHAR(255), \n\twaiver_expires_at TIMESTAMP WITH TIME ZONE, \n\tassigned_reviewer_id VARCHAR(36), \n\tactor_user_id VARCHAR(36) NOT NULL, \n\tactor_role VARCHAR(16) NOT NULL, \n\tsupersedes_decision_id VARCHAR(36), \n\toutcome JSON NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (decision_id), \n\tCONSTRAINT uq_review_decision_sequence UNIQUE (object_type, object_id, sequence_no), \n\tCONSTRAINT ck_review_object_type CHECK (object_type IN ('REQUIREMENT','SNAPSHOT','ARTIFACT_DECISION','PLAN_TASK')), \n\tCONSTRAINT ck_review_decision CHECK (decision IN ('ACCEPT','REQUEST_CHANGE','REJECT','WAIVE','DEFER','ESCALATE')), \n\tCONSTRAINT ck_review_waiver CHECK (decision <> 'WAIVE' OR (item_code IS NOT NULL AND waiver_scope IS NOT NULL AND waiver_expires_at IS NOT NULL AND actor_role IN ('OWNER','ADMIN'))), \n\tCONSTRAINT ck_review_escalate CHECK (decision <> 'ESCALATE' OR assigned_reviewer_id IS NOT NULL), \n\tCONSTRAINT ck_review_reason CHECK (length(reason) > 0), \n\tFOREIGN KEY(project_id) REFERENCES project (project_id), \n\tFOREIGN KEY(task_id) REFERENCES task (task_id), \n\tFOREIGN KEY(assigned_reviewer_id) REFERENCES user_account (user_id), \n\tFOREIGN KEY(actor_user_id) REFERENCES user_account (user_id), \n\tFOREIGN KEY(supersedes_decision_id) REFERENCES review_decision (decision_id)\n)"


def upgrade() -> None:
    execute(DDL)
    execute("CREATE INDEX ix_review_decision_task ON review_decision (task_id, created_at)")
    execute("""CREATE FUNCTION st_review_decision_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'review_decision is append-only' USING ERRCODE = 'restrict_violation';
    END $$""")
    execute("CREATE TRIGGER trg_review_decision_append_only BEFORE UPDATE OR DELETE ON review_decision "
               "FOR EACH ROW EXECUTE FUNCTION st_review_decision_append_only()")


def downgrade() -> None:
    execute("DROP TABLE IF EXISTS review_decision")
    execute("DROP FUNCTION IF EXISTS st_review_decision_append_only()")
