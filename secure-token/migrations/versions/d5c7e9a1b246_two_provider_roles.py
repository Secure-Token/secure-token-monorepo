"""Insurance pool: two human roles, PROVIDER_ORG_OWNER and CLAIMANT.

Grants of the retired human roles (pool admin, policy author/approver, claim and senior reviewer) become owner
grants: those people did owner work. Auditor grants are revoked (read-only oversight is the owner's now). Revoked
rows keep their role so history still reads truthfully; only live grants are remapped.

Revision ID: d5c7e9a1b246
Revises: b3e5f7a9c021
"""
from alembic import op

revision = "d5c7e9a1b246"
down_revision = "b3e5f7a9c021"
branch_labels = None
depends_on = None

TO_OWNER = ("POOL_ADMIN", "POLICY_AUTHOR", "POLICY_APPROVER", "CLAIM_REVIEWER", "SENIOR_REVIEWER")
ALL_OLD = ("PROVIDER_ORG_OWNER", "POOL_ADMIN", "POLICY_AUTHOR", "POLICY_APPROVER", "CLAIM_REVIEWER",
           "SENIOR_REVIEWER", "POOL_AUDITOR", "CLAIMANT", "INTEGRATION_SERVICE", "SYSTEM_LEDGER")
NEW = ("PROVIDER_ORG_OWNER", "CLAIMANT", "INTEGRATION_SERVICE", "SYSTEM_LEDGER")


def _list(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def upgrade() -> None:
    op.execute("ALTER TABLE provider_role_grant NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE provider_role_grant DROP CONSTRAINT IF EXISTS ck_provider_grant_role")
    # A live owner grant for everyone who held a retired operating role and is not an owner yet.
    op.execute(f"""
        INSERT INTO provider_role_grant (grant_id, provider_org_id, provider_user_id, role, scope_json, granted_by,
                                         valid_from, expires_at, revoked_at)
        SELECT DISTINCT ON (g.provider_org_id, g.provider_user_id)
               md5(random()::text || g.grant_id), g.provider_org_id, g.provider_user_id, 'PROVIDER_ORG_OWNER',
               g.scope_json, g.granted_by, now(), NULL, NULL
        FROM provider_role_grant g
        WHERE g.role IN ({_list(TO_OWNER)}) AND g.revoked_at IS NULL
          AND NOT EXISTS (SELECT 1 FROM provider_role_grant o WHERE o.provider_org_id = g.provider_org_id
                          AND o.provider_user_id = g.provider_user_id AND o.role = 'PROVIDER_ORG_OWNER'
                          AND o.revoked_at IS NULL)
    """)
    # Retire every live grant of a removed role (the rows stay for history, marked revoked).
    op.execute(f"UPDATE provider_role_grant SET revoked_at = now() "
               f"WHERE role IN ({_list(TO_OWNER + ('POOL_AUDITOR',))}) AND revoked_at IS NULL")
    op.execute(f"ALTER TABLE provider_role_grant ADD CONSTRAINT ck_provider_grant_role "
               f"CHECK (role IN ({_list(ALL_OLD)}) AND (revoked_at IS NOT NULL OR role IN ({_list(NEW)})))")
    op.execute("ALTER TABLE provider_role_grant FORCE ROW LEVEL SECURITY")
    # The owner writes and approves policies, so author and approver may be the same person (both recorded).
    op.execute("ALTER TABLE provider_policy_version DROP CONSTRAINT IF EXISTS ck_policy_author_not_approver")


def downgrade() -> None:
    op.execute("ALTER TABLE provider_role_grant NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE provider_role_grant DROP CONSTRAINT IF EXISTS ck_provider_grant_role")
    op.execute(f"ALTER TABLE provider_role_grant ADD CONSTRAINT ck_provider_grant_role CHECK (role IN ({_list(ALL_OLD)}))")
    op.execute("ALTER TABLE provider_role_grant FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE provider_policy_version ADD CONSTRAINT ck_policy_author_not_approver "
               "CHECK (approver_id IS NULL OR approver_id <> author_id) NOT VALID")
