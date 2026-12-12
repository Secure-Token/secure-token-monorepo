"""Child 07 selective artifact generation: decision manifest, items and bound, immutable artifacts.

Revision ID: e7f9a1b3c246
Revises: d4e6f8a0b135
"""

from src.st_app.migration_ddl import execute

revision = "e7f9a1b3c246"
down_revision = "d4e6f8a0b135"
branch_labels = None
depends_on = None

DDL = [
    "CREATE TABLE artifact_decision_manifest (\n\tmanifest_id VARCHAR(36) NOT NULL, \n\tproject_id VARCHAR(36) NOT NULL, \n\ttask_id VARCHAR(36) NOT NULL, \n\trequirement_version_id VARCHAR(36) NOT NULL, \n\trequirement_hash VARCHAR(64) NOT NULL, \n\tclassifier_version VARCHAR(32) NOT NULL, \n\tfeatures JSON NOT NULL, \n\tstatus VARCHAR(16) NOT NULL, \n\tmanifest_hash VARCHAR(64), \n\tcreated_by_user_id VARCHAR(36) NOT NULL, \n\taccepted_by_user_id VARCHAR(36), \n\taccepted_at TIMESTAMP WITH TIME ZONE, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (manifest_id), \n\tCONSTRAINT ck_artifact_manifest_status CHECK (status IN ('DRAFT','ACCEPTED','SUPERSEDED')), \n\tCONSTRAINT ck_artifact_manifest_accept CHECK (status <> 'ACCEPTED' OR (accepted_by_user_id IS NOT NULL AND manifest_hash IS NOT NULL)), \n\tFOREIGN KEY(project_id) REFERENCES project (project_id), \n\tFOREIGN KEY(task_id) REFERENCES task (task_id), \n\tFOREIGN KEY(requirement_version_id) REFERENCES requirement_version (requirement_version_id), \n\tFOREIGN KEY(created_by_user_id) REFERENCES user_account (user_id), \n\tFOREIGN KEY(accepted_by_user_id) REFERENCES user_account (user_id)\n)",
    "CREATE TABLE artifact_decision_item (\n\titem_id VARCHAR(36) NOT NULL, \n\tmanifest_id VARCHAR(36) NOT NULL, \n\tartifact_type VARCHAR(24) NOT NULL, \n\tdecision VARCHAR(8) NOT NULL, \n\treason_code VARCHAR(48) NOT NULL, \n\trationale TEXT NOT NULL, \n\trequired BOOLEAN NOT NULL, \n\tmandatory BOOLEAN NOT NULL, \n\taudience JSON NOT NULL, \n\tsections JSON NOT NULL, \n\ttemplate_version VARCHAR(16) NOT NULL, \n\testimated_tokens INTEGER NOT NULL, \n\tsource VARCHAR(12) NOT NULL, \n\twaived_by_user_id VARCHAR(36), \n\twaive_reason TEXT, \n\tPRIMARY KEY (item_id), \n\tCONSTRAINT uq_artifact_decision_type UNIQUE (manifest_id, artifact_type), \n\tCONSTRAINT ck_artifact_decision CHECK (decision IN ('GENERATE','SKIP')), \n\tCONSTRAINT ck_artifact_mandatory_not_skipped CHECK (NOT (mandatory AND decision = 'SKIP')), \n\tCONSTRAINT ck_artifact_decision_source CHECK (source IN ('CLASSIFIER','USER')), \n\tFOREIGN KEY(manifest_id) REFERENCES artifact_decision_manifest (manifest_id), \n\tFOREIGN KEY(waived_by_user_id) REFERENCES user_account (user_id)\n)",
    "CREATE TABLE generated_artifact (\n\tartifact_id VARCHAR(36) NOT NULL, \n\tproject_id VARCHAR(36) NOT NULL, \n\ttask_id VARCHAR(36) NOT NULL, \n\titem_id VARCHAR(36) NOT NULL, \n\tartifact_type VARCHAR(24) NOT NULL, \n\tversion_no INTEGER NOT NULL, \n\tstatus VARCHAR(12) NOT NULL, \n\ttitle VARCHAR(255) NOT NULL, \n\trequirement_version_id VARCHAR(36) NOT NULL, \n\trequirement_hash VARCHAR(64) NOT NULL, \n\tsnapshot_id VARCHAR(36), \n\tsnapshot_hash VARCHAR(64), \n\ttemplate_version VARCHAR(16) NOT NULL, \n\tgenerator VARCHAR(32) NOT NULL, \n\tsource_refs JSON NOT NULL, \n\tsource_fingerprint VARCHAR(64) NOT NULL, \n\tunresolved JSON NOT NULL, \n\tcontent_markdown TEXT NOT NULL, \n\tcontent_hash VARCHAR(64) NOT NULL, \n\tcentral_tokens INTEGER NOT NULL, \n\tlocal_tokens INTEGER NOT NULL, \n\treuse_count INTEGER NOT NULL, \n\tsupersedes_artifact_id VARCHAR(36), \n\tchange_reason VARCHAR(255), \n\tcreated_by_user_id VARCHAR(36) NOT NULL, \n\taccepted_by_user_id VARCHAR(36), \n\taccepted_at TIMESTAMP WITH TIME ZONE, \n\tcreated_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tPRIMARY KEY (artifact_id), \n\tCONSTRAINT uq_generated_artifact_version UNIQUE (task_id, artifact_type, version_no), \n\tCONSTRAINT ck_generated_artifact_status CHECK (status IN ('DRAFT','ACCEPTED','REJECTED','STALE','SUPERSEDED')), \n\tCONSTRAINT ck_generated_artifact_accept CHECK (status <> 'ACCEPTED' OR accepted_by_user_id IS NOT NULL), \n\tFOREIGN KEY(project_id) REFERENCES project (project_id), \n\tFOREIGN KEY(task_id) REFERENCES task (task_id), \n\tFOREIGN KEY(item_id) REFERENCES artifact_decision_item (item_id), \n\tFOREIGN KEY(requirement_version_id) REFERENCES requirement_version (requirement_version_id), \n\tFOREIGN KEY(snapshot_id) REFERENCES project_snapshot (project_snapshot_id), \n\tFOREIGN KEY(supersedes_artifact_id) REFERENCES generated_artifact (artifact_id), \n\tFOREIGN KEY(created_by_user_id) REFERENCES user_account (user_id), \n\tFOREIGN KEY(accepted_by_user_id) REFERENCES user_account (user_id)\n)",
]


def upgrade() -> None:
    for statement in DDL:
        execute(statement)
    execute("CREATE INDEX ix_generated_artifact_task ON generated_artifact (task_id, artifact_type, status)")
    execute("CREATE UNIQUE INDEX uq_generated_artifact_live ON generated_artifact (task_id, artifact_type) "
               "WHERE status IN ('DRAFT', 'ACCEPTED')")
    execute("""CREATE FUNCTION st_generated_artifact_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'generated_artifact is never deleted' USING ERRCODE = 'restrict_violation';
        END IF;
        IF NEW.content_markdown IS DISTINCT FROM OLD.content_markdown OR NEW.content_hash IS DISTINCT FROM OLD.content_hash
           OR NEW.requirement_hash IS DISTINCT FROM OLD.requirement_hash OR NEW.source_fingerprint IS DISTINCT FROM
           OLD.source_fingerprint OR NEW.artifact_type IS DISTINCT FROM OLD.artifact_type
           OR NEW.version_no IS DISTINCT FROM OLD.version_no THEN
            RAISE EXCEPTION 'generated_artifact content is immutable' USING ERRCODE = 'restrict_violation';
        END IF;
        IF OLD.status IN ('STALE', 'SUPERSEDED', 'REJECTED') AND NEW.status IS DISTINCT FROM OLD.status
           AND NOT (OLD.status IN ('STALE', 'REJECTED') AND NEW.status = 'SUPERSEDED') THEN
            RAISE EXCEPTION 'artifact status % cannot become %', OLD.status, NEW.status USING ERRCODE = 'restrict_violation';
        END IF;
        IF OLD.status = 'ACCEPTED' AND NEW.status NOT IN ('ACCEPTED', 'STALE', 'SUPERSEDED') THEN
            RAISE EXCEPTION 'an accepted artifact can only become STALE or SUPERSEDED' USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$""")
    execute("CREATE TRIGGER trg_generated_artifact_immutable BEFORE UPDATE OR DELETE ON generated_artifact "
               "FOR EACH ROW EXECUTE FUNCTION st_generated_artifact_immutable()")


def downgrade() -> None:
    for table in ("generated_artifact", "artifact_decision_item", "artifact_decision_manifest"):
        execute(f"DROP TABLE IF EXISTS {table}")
    execute("DROP FUNCTION IF EXISTS st_generated_artifact_immutable()")
