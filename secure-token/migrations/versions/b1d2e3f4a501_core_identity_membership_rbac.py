"""Core identity, sessions, project membership, invitations, agent grants and audit.

Spec 02 / spec 13 §13.5, §13.8: expand -> backfill -> enforce. Existing projects receive an
OWNER membership for project.owner_user_id; no rows are assigned to arbitrary users.

Revision ID: b1d2e3f4a501
Revises: aa12c34d5678
"""
import sqlalchemy as sa
from alembic import op

revision = "b1d2e3f4a501"
down_revision = "aa12c34d5678"
branch_labels = None
depends_on = None


def _ts(name: str, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _create_table(*args, **kwargs) -> None:
    op.create_table(*args, if_not_exists=True, **kwargs)


def _create_index(*args, **kwargs) -> None:
    op.create_index(*args, if_not_exists=True, **kwargs)


def upgrade() -> None:
    # Expand user_account (global identity only). Idempotent: the frozen base revision builds
    # user_account from the live ORM, which may already carry these columns.
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = {column["name"] for column in inspector.get_columns("user_account")}
    for column in (
        sa.Column("email", sa.String(320), nullable=True),
        _ts("email_verified_at"),
        sa.Column("account_status", sa.String(16), nullable=False, server_default="ACTIVE"),
        _ts("updated_at"),
        _ts("last_login_at"),
    ):
        if column.name not in existing:
            op.add_column("user_account", column)
    uniques = inspector.get_unique_constraints("user_account")
    if not any(constraint["column_names"] == ["email"] for constraint in uniques):
        op.create_unique_constraint("uq_user_account_email", "user_account", ["email"])
    checks = {constraint["name"] for constraint in inspector.get_check_constraints("user_account")}
    if "ck_user_account_status" not in checks:
        op.create_check_constraint(
            "ck_user_account_status", "user_account",
            "account_status IN ('INVITED', 'ACTIVE', 'LOCKED', 'SUSPENDED', 'CLOSED')")
    if "ck_user_account_email_normalized" not in checks:
        op.create_check_constraint("ck_user_account_email_normalized", "user_account",
                                   "email IS NULL OR email = lower(btrim(email))")

    _create_table(
        "auth_credential",
        sa.Column("credential_id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("user_account.user_id"), nullable=False, unique=True),
        sa.Column("password_hash", sa.Text, nullable=False),
        sa.Column("hash_algorithm", sa.String(24), nullable=False),
        _ts("password_changed_at"),
        sa.Column("must_rotate", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("totp_secret_encrypted", sa.Text),
        sa.Column("totp_pending_secret_encrypted", sa.Text),
        _ts("totp_enabled_at"), _ts("created_at"), _ts("updated_at"),
        sa.CheckConstraint("hash_algorithm = 'ARGON2ID'", name="ck_auth_credential_argon2id"),
    )
    _create_table(
        "auth_session",
        sa.Column("session_id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("user_account.user_id"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("csrf_token_hash", sa.String(64), nullable=False),
        _ts("created_at"), _ts("last_seen_at"),
        _ts("idle_expires_at", nullable=False), _ts("absolute_expires_at", nullable=False),
        _ts("reauthenticated_at"), _ts("revoked_at"),
        sa.Column("revoke_reason", sa.String(64)),
        sa.Column("user_agent_hash", sa.String(64)),
        sa.Column("ip_prefix_hash", sa.String(64)),
    )
    _create_index("ix_auth_session_user_active", "auth_session", ["user_id", "absolute_expires_at"],
                    postgresql_where=sa.text("revoked_at IS NULL"))
    _create_table(
        "auth_login_event",
        sa.Column("event_id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("user_account.user_id")),
        sa.Column("normalized_email_hash", sa.String(64), nullable=False),
        sa.Column("outcome", sa.String(32), nullable=False),
        _ts("occurred_at"),
        sa.Column("ip_prefix_hash", sa.String(64)),
        sa.Column("user_agent_hash", sa.String(64)),
        sa.Column("correlation_id", sa.String(64)),
        sa.CheckConstraint(
            "outcome IN ('SUCCESS', 'INVALID_CREDENTIAL', 'LOCKED', 'INVITE_REQUIRED', "
            "'ACCOUNT_DISABLED', 'MFA_REQUIRED', 'MFA_INVALID')", name="ck_auth_login_event_outcome"),
    )
    _create_index("ix_auth_login_event_email_time", "auth_login_event", ["normalized_email_hash", "occurred_at"])
    _create_index("ix_auth_login_event_ip_time", "auth_login_event", ["ip_prefix_hash", "occurred_at"])

    _create_table(
        "project_membership",
        sa.Column("membership_id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("project.project_id"), nullable=False),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("user_account.user_id"), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("membership_status", sa.String(16), nullable=False),
        sa.Column("invited_by_user_id", sa.String(36), sa.ForeignKey("user_account.user_id")),
        _ts("joined_at"), _ts("removed_at"),
        sa.Column("row_version", sa.Integer, nullable=False, server_default="1"),
        _ts("updated_at"),
        sa.UniqueConstraint("project_id", "user_id", name="uq_project_membership_project_user"),
        sa.CheckConstraint("role IN ('OWNER', 'ADMIN', 'MEMBER', 'VIEWER')", name="ck_project_membership_role"),
        sa.CheckConstraint("membership_status IN ('ACTIVE', 'SUSPENDED', 'REMOVED')",
                           name="ck_project_membership_status"),
    )
    _create_index("uq_project_single_active_owner", "project_membership", ["project_id"], unique=True,
                    postgresql_where=sa.text("role = 'OWNER' AND membership_status = 'ACTIVE'"))
    _create_index("ix_project_membership_project_role_status", "project_membership",
                    ["project_id", "role", "membership_status"])

    _create_table(
        "project_invitation",
        sa.Column("invitation_id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("project.project_id"), nullable=False),
        sa.Column("email_normalized", sa.String(320), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("invited_by_user_id", sa.String(36), sa.ForeignKey("user_account.user_id"), nullable=False),
        _ts("created_at"), _ts("expires_at", nullable=False), _ts("accepted_at"),
        sa.Column("accepted_by_user_id", sa.String(36), sa.ForeignKey("user_account.user_id")),
        _ts("revoked_at"),
        sa.Column("status", sa.String(16), nullable=False),
        sa.CheckConstraint("role IN ('ADMIN', 'MEMBER', 'VIEWER')", name="ck_project_invitation_role_not_owner"),
        sa.CheckConstraint("status IN ('PENDING', 'ACCEPTED', 'REVOKED', 'EXPIRED')",
                           name="ck_project_invitation_status"),
    )
    _create_index("uq_project_invitation_pending_email", "project_invitation",
                    ["project_id", "email_normalized"], unique=True,
                    postgresql_where=sa.text("status = 'PENDING'"))

    _create_table(
        "agent_identity",
        sa.Column("agent_id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("project.project_id"), nullable=False),
        sa.Column("agent_name", sa.String(128), nullable=False),
        sa.Column("agent_type", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_by_user_id", sa.String(36), sa.ForeignKey("user_account.user_id"), nullable=False),
        _ts("created_at"), _ts("updated_at"),
        sa.CheckConstraint(
            "agent_type IN ('COORDINATOR', 'REQUIREMENT_ANALYST', 'CONTEXT_CURATOR', 'PLANNER', "
            "'IMPLEMENTER', 'TESTER', 'REVIEWER', 'DOC_GENERATOR')", name="ck_agent_identity_type"),
        sa.CheckConstraint("status IN ('ACTIVE', 'PAUSED', 'REVOKED', 'RETIRED')", name="ck_agent_identity_status"),
        sa.UniqueConstraint("project_id", "agent_id", name="uq_agent_identity_project_agent"),
    )
    _create_table(
        "agent_grant",
        sa.Column("grant_id", sa.String(36), primary_key=True),
        sa.Column("agent_id", sa.String(36), nullable=False),
        sa.Column("project_id", sa.String(36), nullable=False),
        sa.Column("task_id", sa.String(36), sa.ForeignKey("task.task_id")),
        sa.Column("scopes", sa.JSON, nullable=False),
        sa.Column("allowed_tools", sa.JSON, nullable=False),
        sa.Column("allowed_paths", sa.JSON, nullable=False),
        sa.Column("model_classes", sa.JSON, nullable=False),
        sa.Column("central_token_cap", sa.BigInteger),
        sa.Column("local_token_cap", sa.BigInteger),
        sa.Column("max_calls", sa.Integer),
        _ts("expires_at", nullable=False), _ts("revoked_at"),
        sa.Column("revoked_by_user_id", sa.String(36), sa.ForeignKey("user_account.user_id")),
        sa.Column("grant_version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("created_by_user_id", sa.String(36), sa.ForeignKey("user_account.user_id"), nullable=False),
        _ts("created_at"),
        sa.ForeignKeyConstraint(["project_id", "agent_id"], ["agent_identity.project_id", "agent_identity.agent_id"],
                                name="fk_agent_grant_same_project_agent"),
    )
    _create_index("ix_agent_grant_project_active", "agent_grant", ["project_id", "agent_id"],
                    postgresql_where=sa.text("revoked_at IS NULL"))

    _create_table(
        "security_event",
        sa.Column("event_id", sa.String(36), primary_key=True),
        sa.Column("event_type", sa.String(48), nullable=False),
        sa.Column("actor_type", sa.String(16), nullable=False),
        sa.Column("actor_id", sa.String(36)),
        sa.Column("project_id", sa.String(36)),
        sa.Column("target_type", sa.String(48)),
        sa.Column("target_id", sa.String(64)),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("reason_code", sa.String(64)),
        sa.Column("correlation_id", sa.String(64)),
        sa.Column("metadata_json", sa.JSON),
        _ts("occurred_at"),
        sa.CheckConstraint("actor_type IN ('HUMAN', 'AGENT', 'SYSTEM', 'TOOL', 'PROVIDER', 'ANONYMOUS')",
                           name="ck_security_event_actor_type"),
    )
    _create_index("ix_security_event_project_time", "security_event", ["project_id", "occurred_at"])
    _create_table(
        "audit_event",
        sa.Column("event_id", sa.String(36), primary_key=True),
        sa.Column("actor_type", sa.String(16), nullable=False),
        sa.Column("actor_id", sa.String(36)),
        sa.Column("project_id", sa.String(36)),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("entity_type", sa.String(48), nullable=False),
        sa.Column("entity_id", sa.String(64)),
        sa.Column("correlation_id", sa.String(64)),
        sa.Column("metadata_json", sa.JSON),
        _ts("occurred_at"),
    )
    _create_index("ix_audit_event_project_time", "audit_event", ["project_id", "occurred_at"])

    # Append-only enforcement at the database layer for audit history.
    for table in ("audit_event", "security_event", "auth_login_event"):
        op.execute(f"""
            CREATE OR REPLACE FUNCTION {table}_append_only() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION '{table} is append-only'; END; $$ LANGUAGE plpgsql;
        """)
        op.execute(f"""
            CREATE OR REPLACE TRIGGER {table}_no_update_delete BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION {table}_append_only();
        """)

    # Backfill: project creator becomes OWNER (child 02 lifecycle).
    op.execute("""
        INSERT INTO project_membership
            (membership_id, project_id, user_id, role, membership_status, joined_at, row_version, updated_at)
        SELECT gen_random_uuid()::text, p.project_id, p.owner_user_id, 'OWNER', 'ACTIVE',
               COALESCE(p.created_at, now()), 1, now()
        FROM project p
        WHERE NOT EXISTS (
            SELECT 1 FROM project_membership m WHERE m.project_id = p.project_id AND m.user_id = p.owner_user_id)
    """)


def downgrade() -> None:
    for table in ("audit_event", "security_event", "auth_login_event"):
        op.execute(f"DROP TRIGGER IF EXISTS {table}_no_update_delete ON {table}")
        op.execute(f"DROP FUNCTION IF EXISTS {table}_append_only()")
    for table in ("audit_event", "security_event", "agent_grant", "agent_identity", "project_invitation",
                  "project_membership", "auth_login_event", "auth_session", "auth_credential"):
        op.drop_table(table)
    op.drop_constraint("ck_user_account_email_normalized", "user_account", type_="check")
    op.drop_constraint("ck_user_account_status", "user_account", type_="check")
    op.execute("ALTER TABLE user_account DROP CONSTRAINT IF EXISTS uq_user_account_email")
    op.execute("ALTER TABLE user_account DROP CONSTRAINT IF EXISTS user_account_email_key")
    for column in ("last_login_at", "updated_at", "account_status", "email_verified_at", "email"):
        op.execute(f"ALTER TABLE user_account DROP COLUMN IF EXISTS {column}")
