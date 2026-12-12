"""PRE/POST snapshot lifecycle, approval binding and immutability (child 05).

Existing rows become CAPTURED: none was ever explicitly approved, so none may authorize harness execution
until an owner approves its exact root hash. Snapshot content (hash, manifest, kind, task, git state) is
immutable at the database level; only lifecycle columns may change.

Revision ID: c9d1e3f5a702
Revises: b5c8e2f4a613
"""

from src.st_app.migration_ddl import execute

revision = "c9d1e3f5a702"
down_revision = "b5c8e2f4a613"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute("ALTER TABLE project_snapshot ADD COLUMN status VARCHAR(20) NOT NULL DEFAULT 'CAPTURED'")
    execute("ALTER TABLE project_snapshot ALTER COLUMN status DROP DEFAULT")
    execute("ALTER TABLE project_snapshot ADD COLUMN status_reason VARCHAR(255)")
    execute("ALTER TABLE project_snapshot ADD COLUMN manifest_hash VARCHAR(64)")
    execute("ALTER TABLE project_snapshot ADD COLUMN baseline_health JSON NOT NULL DEFAULT '{}'::json")
    execute("ALTER TABLE project_snapshot ALTER COLUMN baseline_health DROP DEFAULT")
    execute("ALTER TABLE project_snapshot ADD COLUMN approved_by_user_id VARCHAR(36) REFERENCES user_account (user_id)")
    execute("ALTER TABLE project_snapshot ADD COLUMN approved_at TIMESTAMP WITH TIME ZONE")
    execute("ALTER TABLE project_snapshot ADD CONSTRAINT ck_project_snapshot_status CHECK (status IN "
               "('CAPTURED','AWAITING_APPROVAL','APPROVED','STALE','REJECTED','FAILED','CORRUPT','PARTIAL'))")
    execute("ALTER TABLE project_snapshot ADD CONSTRAINT ck_project_snapshot_approval CHECK (status <> 'APPROVED' "
               "OR (snapshot_kind = 'PRE' AND approved_by_user_id IS NOT NULL AND approved_at IS NOT NULL "
               "AND manifest_hash IS NOT NULL))")
    execute("""CREATE FUNCTION st_snapshot_content_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'project_snapshot is immutable' USING ERRCODE = 'restrict_violation';
        END IF;
        IF NEW.snapshot_hash IS DISTINCT FROM OLD.snapshot_hash OR NEW.manifest_json::text <> OLD.manifest_json::text
           OR NEW.snapshot_kind IS DISTINCT FROM OLD.snapshot_kind OR NEW.task_id IS DISTINCT FROM OLD.task_id
           OR NEW.git_head IS DISTINCT FROM OLD.git_head OR NEW.git_dirty IS DISTINCT FROM OLD.git_dirty
           OR NEW.captured_at IS DISTINCT FROM OLD.captured_at
           OR (OLD.manifest_hash IS NOT NULL AND NEW.manifest_hash IS DISTINCT FROM OLD.manifest_hash) THEN
            RAISE EXCEPTION 'project_snapshot content is immutable' USING ERRCODE = 'restrict_violation';
        END IF;
        IF OLD.status = 'APPROVED' AND NEW.status NOT IN ('APPROVED', 'STALE', 'CORRUPT') THEN
            RAISE EXCEPTION 'an approved snapshot can only become STALE or CORRUPT' USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$""")
    execute("CREATE TRIGGER trg_project_snapshot_immutable BEFORE UPDATE OR DELETE ON project_snapshot "
               "FOR EACH ROW EXECUTE FUNCTION st_snapshot_content_immutable()")


def downgrade() -> None:
    execute("DROP TRIGGER IF EXISTS trg_project_snapshot_immutable ON project_snapshot")
    execute("DROP FUNCTION IF EXISTS st_snapshot_content_immutable()")
    execute("ALTER TABLE project_snapshot DROP CONSTRAINT IF EXISTS ck_project_snapshot_approval")
    execute("ALTER TABLE project_snapshot DROP CONSTRAINT IF EXISTS ck_project_snapshot_status")
    for column in ("approved_at", "approved_by_user_id", "baseline_health", "manifest_hash", "status_reason", "status"):
        execute(f"ALTER TABLE project_snapshot DROP COLUMN IF EXISTS {column}")
