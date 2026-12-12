"""Organization owner: user_account.org_role (one OWNER per deployment); invitations may grant REVIEWER.

Revision ID: d7e2a9c4b1f6
Revises: c5d1e8f2a4b7
"""
from src.st_app.migration_ddl import execute

revision = "d7e2a9c4b1f6"
down_revision = "c5d1e8f2a4b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    execute("ALTER TABLE user_account ADD COLUMN IF NOT EXISTS org_role VARCHAR(16) NOT NULL DEFAULT 'MEMBER'")
    execute("DO $$ BEGIN ALTER TABLE user_account ADD CONSTRAINT ck_user_account_org_role "
            "CHECK (org_role IN ('OWNER','MEMBER')); EXCEPTION WHEN duplicate_object THEN NULL; END $$")
    execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_user_account_single_org_owner ON user_account (org_role) "
            "WHERE org_role = 'OWNER'")
    execute("ALTER TABLE project_invitation DROP CONSTRAINT IF EXISTS ck_project_invitation_role_not_owner")
    execute("ALTER TABLE project_invitation ADD CONSTRAINT ck_project_invitation_role_not_owner "
            "CHECK (role IN ('ADMIN', 'REVIEWER', 'MEMBER', 'VIEWER'))")
    # Bootstrap: the earliest account that owns a project outside the demo domain becomes the organization owner.
    execute("""
        UPDATE user_account SET org_role = 'OWNER' WHERE user_id = (
            SELECT u.user_id FROM user_account u
            JOIN project_membership m ON m.user_id = u.user_id AND m.role = 'OWNER' AND m.membership_status = 'ACTIVE'
            WHERE u.account_status = 'ACTIVE' AND u.email IS NOT NULL AND u.email NOT LIKE '%@demo.%'
              AND u.email NOT LIKE '%@example.test'
            ORDER BY u.created_at LIMIT 1)
        AND NOT EXISTS (SELECT 1 FROM user_account WHERE org_role = 'OWNER')
    """)


def downgrade() -> None:
    execute("ALTER TABLE project_invitation DROP CONSTRAINT IF EXISTS ck_project_invitation_role_not_owner")
    execute("ALTER TABLE project_invitation ADD CONSTRAINT ck_project_invitation_role_not_owner "
            "CHECK (role IN ('ADMIN', 'MEMBER', 'VIEWER')) NOT VALID")
    execute("DROP INDEX IF EXISTS uq_user_account_single_org_owner")
    execute("ALTER TABLE user_account DROP CONSTRAINT IF EXISTS ck_user_account_org_role")
    execute("ALTER TABLE user_account DROP COLUMN IF EXISTS org_role")
