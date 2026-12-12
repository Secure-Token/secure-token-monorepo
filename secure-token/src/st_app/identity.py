"""Core identity, session, membership, invitation and agent-grant services (spec 02).

Authentication answers who; membership answers what in which project; task scope answers
which task. All three are separate checks. Nothing here trusts client-supplied actor IDs.
"""
from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import cast

from sqlalchemy import func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .crypto_primitives import (
    constant_time_equals,
    decrypt_secret,
    encrypt_secret,
    hash_password,
    new_token,
    new_totp_secret,
    password_needs_rehash,
    password_policy_violation,
    sha256_hex,
    totp_provisioning_uri,
    utcnow,
    verify_password,
    verify_totp,
)
from .identity_models import (
    AgentGrant,
    AgentIdentity,
    AuditEvent,
    AuthCredential,
    AuthLoginEvent,
    AuthSession,
    ProjectInvitation,
    ProjectMembership,
    SecurityEvent,
)
from .models import Project, Task, UserAccount

SESSION_IDLE = timedelta(minutes=int(os.getenv("ST_SESSION_IDLE_MINUTES", "30")))
SESSION_ABSOLUTE = timedelta(hours=int(os.getenv("ST_SESSION_ABSOLUTE_HOURS", "12")))
INVITATION_TTL = timedelta(hours=48)
# Spec 02: a step-up lasts at most 5 minutes. Operators may only shorten it (the browser journeys use a few seconds).
REAUTH_WINDOW = timedelta(seconds=max(1, min(300, int(os.getenv("ST_REAUTH_WINDOW_SECONDS", "300")))))
LOGIN_FAILURE_LIMIT = 5
LOGIN_WINDOW = timedelta(minutes=15)
IP_FAILURE_LIMIT = 30
AGENT_GRANT_MAX = timedelta(hours=2)
DEFAULT_AGENT_TOOLS = ["read_file", "list_directory", "search_code", "inspect_diff"]
from .tool_names import MUTATING_TOOLS

COMMAND_TOOLS = {"run_command", "run_tests"}
ROLE_RANK = {"VIEWER": 0, "REVIEWER": 1, "MEMBER": 1, "ADMIN": 2, "OWNER": 3}


class IdentityError(Exception):
    """Domain error carrying an HTTP status and a stable code."""

    def __init__(self, status: int, code: str, message: str | None = None):
        super().__init__(message or code)
        self.status = status
        self.code = code
        self.message = message or code


@dataclass(frozen=True)
class ClientContext:
    ip_prefix_hash: str | None
    user_agent_hash: str | None
    correlation_id: str | None


def normalize_email(email: str) -> str:
    return email.strip().lower()


def client_context(ip: str | None, user_agent: str | None, correlation_id: str | None = None) -> ClientContext:
    prefix = None
    if ip:
        try:
            address = ipaddress.ip_address(ip)
            bits = 24 if address.version == 4 else 48
            prefix = str(ipaddress.ip_network(f"{ip}/{bits}", strict=False))
        except ValueError:
            prefix = "unparseable"
    return ClientContext(
        ip_prefix_hash=sha256_hex(prefix) if prefix else None,
        user_agent_hash=sha256_hex(user_agent) if user_agent else None,
        correlation_id=correlation_id,
    )


# ------------------------------------------------------------------ audit
def security_event(db: Session, event_type: str, *, outcome: str, actor_type: str = "HUMAN",
                   actor_id: str | None = None, project_id: str | None = None, target_type: str | None = None,
                   target_id: str | None = None, reason_code: str | None = None,
                   correlation_id: str | None = None, metadata: dict | None = None) -> None:
    db.add(SecurityEvent(
        event_type=event_type, actor_type=actor_type, actor_id=actor_id, project_id=project_id,
        target_type=target_type, target_id=target_id, outcome=outcome, reason_code=reason_code,
        correlation_id=correlation_id, metadata_json=metadata or {},
    ))


def audit(db: Session, action: str, entity_type: str, entity_id: str | None, *, actor_id: str | None,
          actor_type: str = "HUMAN", project_id: str | None = None, correlation_id: str | None = None,
          metadata: dict | None = None) -> None:
    db.add(AuditEvent(
        actor_type=actor_type, actor_id=actor_id, project_id=project_id, action=action,
        entity_type=entity_type, entity_id=entity_id, correlation_id=correlation_id,
        metadata_json=metadata or {},
    ))


# ------------------------------------------------------------------ accounts
def create_account(db: Session, email: str, display_name: str, password: str,
                   status: str = "ACTIVE") -> UserAccount:
    """Operator/invitation path only. There is no public sign-up (child 02)."""
    normalized = normalize_email(email)
    if "@" not in normalized or len(normalized) > 320:
        raise IdentityError(422, "INVALID_EMAIL")
    if not display_name.strip():
        raise IdentityError(422, "DISPLAY_NAME_REQUIRED")
    violation = password_policy_violation(password)
    if violation:
        raise IdentityError(422, violation)
    if db.scalar(select(UserAccount.user_id).where(UserAccount.email == normalized)):
        raise IdentityError(409, "ACCOUNT_EXISTS", "an account with this email already exists: sign in instead and the invitation is accepted automatically")
    now = utcnow()
    user = UserAccount(display_name=display_name.strip(), email=normalized, account_status=status,
                       email_verified_at=now, updated_at=now)
    db.add(user)
    db.flush()
    db.add(AuthCredential(user_id=user.user_id, password_hash=hash_password(password),
                          password_changed_at=now))
    db.flush()
    return user


def _failed_attempts(db: Session, email_hash: str, ip_hash: str | None, since: datetime) -> tuple[int, int]:
    account_failures = db.scalar(select(func.count()).select_from(AuthLoginEvent).where(
        AuthLoginEvent.normalized_email_hash == email_hash,
        AuthLoginEvent.occurred_at >= since,
        AuthLoginEvent.outcome.in_(("INVALID_CREDENTIAL", "MFA_INVALID")),
        AuthLoginEvent.ip_prefix_hash.is_not_distinct_from(ip_hash),
    )) or 0
    # A successful login clears the account's counter: only count failures after it.
    last_success = db.scalar(select(func.max(AuthLoginEvent.occurred_at)).where(
        AuthLoginEvent.normalized_email_hash == email_hash, AuthLoginEvent.outcome == "SUCCESS"))
    if last_success and last_success >= since:
        account_failures = db.scalar(select(func.count()).select_from(AuthLoginEvent).where(
            AuthLoginEvent.normalized_email_hash == email_hash,
            AuthLoginEvent.occurred_at > last_success,
            AuthLoginEvent.outcome.in_(("INVALID_CREDENTIAL", "MFA_INVALID")),
            AuthLoginEvent.ip_prefix_hash.is_not_distinct_from(ip_hash),
        )) or 0
    ip_failures = 0
    if ip_hash:
        ip_failures = db.scalar(select(func.count()).select_from(AuthLoginEvent).where(
            AuthLoginEvent.ip_prefix_hash == ip_hash,
            AuthLoginEvent.occurred_at >= since,
            AuthLoginEvent.outcome.in_(("INVALID_CREDENTIAL", "MFA_INVALID", "LOCKED")),
        )) or 0
    return account_failures, ip_failures


GENERIC_LOGIN_FAILURE = IdentityError(401, "INVALID_CREDENTIALS", "invalid email, password or account state")


@dataclass
class IssuedSession:
    session: AuthSession
    user: UserAccount
    raw_token: str
    csrf_token: str


def _issue_session(db: Session, user: UserAccount, ctx: ClientContext, *, reauthenticated: bool) -> IssuedSession:
    now = utcnow()
    raw = new_token(32)
    csrf = new_token(32)
    session = AuthSession(
        user_id=user.user_id, token_hash=sha256_hex(raw), csrf_token_hash=sha256_hex(csrf),
        created_at=now, last_seen_at=now, idle_expires_at=now + SESSION_IDLE,
        absolute_expires_at=now + SESSION_ABSOLUTE, reauthenticated_at=now if reauthenticated else None,
        user_agent_hash=ctx.user_agent_hash, ip_prefix_hash=ctx.ip_prefix_hash,
    )
    db.add(session)
    db.flush()
    return IssuedSession(session=session, user=user, raw_token=raw, csrf_token=csrf)


def login(db: Session, email: str, password: str, totp: str | None, ctx: ClientContext) -> IssuedSession:
    normalized = normalize_email(email)
    email_hash = sha256_hex(normalized)
    now = utcnow()
    account_failures, ip_failures = _failed_attempts(db, email_hash, ctx.ip_prefix_hash, now - LOGIN_WINDOW)

    def record(outcome: str, user_id: str | None = None) -> None:
        db.add(AuthLoginEvent(user_id=user_id, normalized_email_hash=email_hash, outcome=outcome,
                              ip_prefix_hash=ctx.ip_prefix_hash, user_agent_hash=ctx.user_agent_hash,
                              correlation_id=ctx.correlation_id))
        security_event(db, "AUTH_LOGIN_SUCCEEDED" if outcome == "SUCCESS" else "AUTH_LOGIN_FAILED",
                       outcome="ALLOW" if outcome == "SUCCESS" else "DENY",
                       actor_type="HUMAN" if user_id else "ANONYMOUS", actor_id=user_id,
                       reason_code=outcome, correlation_id=ctx.correlation_id)

    if account_failures >= LOGIN_FAILURE_LIMIT or ip_failures >= IP_FAILURE_LIMIT:
        record("LOCKED")
        db.commit()
        raise IdentityError(429, "LOGIN_RATE_LIMITED", "too many attempts; try again later")

    user = db.scalar(select(UserAccount).where(UserAccount.email == normalized))
    credential = db.scalar(select(AuthCredential).where(AuthCredential.user_id == user.user_id)) if user else None
    if user is None or credential is None:
        verify_password(hash_password("timing-equalizer-password"), password)  # equalize timing
        record("INVALID_CREDENTIAL")
        db.commit()
        raise GENERIC_LOGIN_FAILURE
    if not verify_password(credential.password_hash, password):
        record("INVALID_CREDENTIAL", user.user_id)
        db.commit()
        raise GENERIC_LOGIN_FAILURE
    if user.account_status != "ACTIVE":
        record("ACCOUNT_DISABLED" if user.account_status != "INVITED" else "INVITE_REQUIRED", user.user_id)
        db.commit()
        raise GENERIC_LOGIN_FAILURE
    if credential.totp_enabled_at is not None:
        secret = decrypt_secret(credential.totp_secret_encrypted or "")
        if not totp:
            record("MFA_REQUIRED", user.user_id)
            db.commit()
            raise IdentityError(401, "MFA_REQUIRED", "a TOTP code is required")
        if not secret or not verify_totp(secret, totp):
            record("MFA_INVALID", user.user_id)
            db.commit()
            raise GENERIC_LOGIN_FAILURE
    if password_needs_rehash(credential.password_hash):
        credential.password_hash = hash_password(password)
    user.last_login_at = now
    issued = _issue_session(db, user, ctx, reauthenticated=True)
    record("SUCCESS", user.user_id)
    db.commit()
    return issued


@dataclass
class ResolvedSession:
    session: AuthSession
    user: UserAccount


def resolve_session(db: Session, raw_token: str | None, *, touch: bool = True) -> ResolvedSession | None:
    if not raw_token:
        return None
    session = db.scalar(select(AuthSession).where(AuthSession.token_hash == sha256_hex(raw_token)))
    if session is None or session.revoked_at is not None:
        return None
    now = utcnow()
    if now >= session.absolute_expires_at or now >= session.idle_expires_at:
        return None
    user = db.get(UserAccount, session.user_id)
    if user is None or user.account_status != "ACTIVE":
        return None
    # Sliding idle expiry; written at most once a minute to keep reads cheap.
    if touch and now - session.last_seen_at >= timedelta(seconds=60):
        session.last_seen_at = now
        session.idle_expires_at = min(now + SESSION_IDLE, session.absolute_expires_at)
    return ResolvedSession(session=session, user=user)


def verify_csrf(session: AuthSession, csrf_token: str | None) -> bool:
    return csrf_token is not None and csrf_token != "" and sha256_hex(csrf_token) == session.csrf_token_hash


def logout(db: Session, session: AuthSession, ctx: ClientContext) -> None:
    session.revoked_at = utcnow()
    session.revoke_reason = "LOGOUT"
    security_event(db, "AUTH_LOGOUT", outcome="ALLOW", actor_id=session.user_id, correlation_id=ctx.correlation_id)


def revoke_all_sessions(db: Session, user_id: str, reason: str, except_session_id: str | None = None) -> int:
    stmt = update(AuthSession).where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
    if except_session_id:
        stmt = stmt.where(AuthSession.session_id != except_session_id)
    result = cast(CursorResult, db.execute(stmt.values(revoked_at=utcnow(), revoke_reason=reason)))
    return result.rowcount or 0


def change_password(db: Session, resolved: ResolvedSession, current: str, new: str,
                    ctx: ClientContext) -> IssuedSession:
    credential = db.scalar(select(AuthCredential).where(AuthCredential.user_id == resolved.user.user_id))
    if credential is None or not verify_password(credential.password_hash, current):
        security_event(db, "PASSWORD_CHANGE", outcome="DENY", actor_id=resolved.user.user_id,
                       reason_code="INVALID_CURRENT_PASSWORD")
        db.commit()
        raise IdentityError(403, "INVALID_CURRENT_PASSWORD")
    violation = password_policy_violation(new)
    if violation:
        raise IdentityError(422, violation)
    credential.password_hash = hash_password(new)
    credential.password_changed_at = utcnow()
    revoke_all_sessions(db, resolved.user.user_id, "PASSWORD_CHANGED")
    issued = _issue_session(db, resolved.user, ctx, reauthenticated=True)  # rotate on password change
    security_event(db, "PASSWORD_CHANGED", outcome="ALLOW", actor_id=resolved.user.user_id)
    db.commit()
    return issued


RESET_TTL_SECONDS = 30 * 60


def _reset_signature(user_id: str, expires: int, password_hash: str) -> str:
    import hashlib
    import hmac

    from .crypto_primitives import _data_key

    # Bound to the current password hash: the token stops working the moment the password changes (single use).
    return hmac.new(_data_key(), f"{user_id}|{expires}|{password_hash}".encode(), hashlib.sha256).hexdigest()


def request_password_reset(db: Session, email: str) -> None:
    """Always succeeds from the caller's view: whether the account exists is never revealed."""
    from . import mailer

    user = db.scalar(select(UserAccount).where(UserAccount.email == normalize_email(email)))
    credential = db.scalar(select(AuthCredential).where(AuthCredential.user_id == user.user_id)) if user else None
    if user is None or credential is None or not user.email or user.account_status != "ACTIVE":
        security_event(db, "PASSWORD_RESET_REQUESTED", outcome="DENY", reason_code="UNKNOWN_ACCOUNT")
        return
    expires = int(utcnow().timestamp()) + RESET_TTL_SECONDS
    token = f"{user.user_id}.{expires}.{_reset_signature(user.user_id, expires, credential.password_hash)}"
    result = mailer.send_password_reset(user.email, token)
    security_event(db, "PASSWORD_RESET_REQUESTED", outcome="ALLOW", actor_id=user.user_id,
                   metadata={"delivery": result.status})


def reset_password(db: Session, token: str, new_password: str) -> None:
    try:
        user_id, expires_raw, signature = token.split(".", 2)
        expires = int(expires_raw)
    except ValueError as exc:
        raise IdentityError(422, "RESET_TOKEN_INVALID") from exc
    credential = db.scalar(select(AuthCredential).where(AuthCredential.user_id == user_id))
    if (credential is None or expires < utcnow().timestamp()
            or not constant_time_equals(signature, _reset_signature(user_id, expires, credential.password_hash))):
        raise IdentityError(422, "RESET_TOKEN_INVALID")
    violation = password_policy_violation(new_password)
    if violation:
        raise IdentityError(422, violation)
    credential.password_hash = hash_password(new_password)
    credential.password_changed_at = utcnow()
    revoke_all_sessions(db, user_id, "PASSWORD_RESET")
    security_event(db, "PASSWORD_RESET", outcome="ALLOW", actor_id=user_id)


def reauthenticate(db: Session, resolved: ResolvedSession, password: str, totp: str | None) -> None:
    credential = db.scalar(select(AuthCredential).where(AuthCredential.user_id == resolved.user.user_id))
    ok = credential is not None and verify_password(credential.password_hash, password)
    if ok and credential is not None and credential.totp_enabled_at is not None:
        secret = decrypt_secret(credential.totp_secret_encrypted or "")
        ok = secret is not None and secret != "" and totp is not None and verify_totp(secret, totp)  # a missing code never passes
    if not ok:
        security_event(db, "REAUTHENTICATION", outcome="DENY", actor_id=resolved.user.user_id)
        db.commit()
        raise IdentityError(403, "REAUTHENTICATION_FAILED")
    resolved.session.reauthenticated_at = utcnow()
    security_event(db, "REAUTHENTICATION", outcome="ALLOW", actor_id=resolved.user.user_id)


def begin_totp_enrollment(db: Session, user: UserAccount) -> dict:
    credential = db.scalar(select(AuthCredential).where(AuthCredential.user_id == user.user_id))
    if credential is None:
        raise IdentityError(409, "NO_CREDENTIAL")
    secret = new_totp_secret()
    credential.totp_pending_secret_encrypted = encrypt_secret(secret)
    return {"secret": secret, "provisioning_uri": totp_provisioning_uri(secret, user.email or user.user_id)}


def confirm_totp_enrollment(db: Session, user: UserAccount, code: str) -> None:
    credential = db.scalar(select(AuthCredential).where(AuthCredential.user_id == user.user_id))
    pending = decrypt_secret(credential.totp_pending_secret_encrypted or "") if credential else None
    if credential is None or not pending or not verify_totp(pending, code):
        raise IdentityError(422, "TOTP_CODE_INVALID")
    credential.totp_secret_encrypted = credential.totp_pending_secret_encrypted
    credential.totp_pending_secret_encrypted = None
    credential.totp_enabled_at = utcnow()
    security_event(db, "TOTP_ENROLLED", outcome="ALLOW", actor_id=user.user_id)


def totp_enabled(db: Session, user_id: str) -> bool:
    return db.scalar(select(AuthCredential.totp_enabled_at).where(AuthCredential.user_id == user_id)) is not None


def mfa_required_for_privileged() -> bool:
    return os.getenv("ST_REQUIRE_MFA_FOR_PRIVILEGED", "true").lower() != "false"


def require_privileged_step_up(db: Session, resolved: ResolvedSession) -> None:
    """OWNER/ADMIN membership/grant changes: TOTP enrolled + password re-auth within 5 minutes."""
    if mfa_required_for_privileged() and not totp_enabled(db, resolved.user.user_id):
        raise IdentityError(403, "MFA_ENROLLMENT_REQUIRED", "enroll TOTP before privileged actions")
    reauth = resolved.session.reauthenticated_at
    if reauth is None or utcnow() - reauth > REAUTH_WINDOW:
        raise IdentityError(403, "REAUTHENTICATION_REQUIRED", "re-enter your password to continue")


# ------------------------------------------------------------------ membership
def active_membership(db: Session, project_id: str, user_id: str) -> ProjectMembership | None:
    return db.scalar(select(ProjectMembership).where(
        ProjectMembership.project_id == project_id,
        ProjectMembership.user_id == user_id,
        ProjectMembership.membership_status == "ACTIVE",
    ))


def memberships_for(db: Session, user_id: str) -> list[tuple[ProjectMembership, Project]]:
    rows = db.execute(select(ProjectMembership, Project).join(
        Project, Project.project_id == ProjectMembership.project_id).where(
        ProjectMembership.user_id == user_id, ProjectMembership.membership_status == "ACTIVE",
    ).order_by(Project.created_at.desc())).all()
    return [(row[0], row[1]) for row in rows]


def org_owner_id(db: Session) -> str | None:
    return db.scalar(select(UserAccount.user_id).where(UserAccount.org_role == "OWNER").limit(1))


def is_org_owner(db: Session, user_id: str) -> bool:
    return org_owner_id(db) == user_id


def claim_org_owner_if_unset(db: Session, user_id: str) -> bool:
    """A fresh deployment has no organization owner: the first person to create a project becomes it."""
    if org_owner_id(db) is not None:
        return False
    user = db.get(UserAccount, user_id, with_for_update=True)
    if user is None or org_owner_id(db) is not None:
        return False
    user.org_role = "OWNER"
    db.flush()
    return True


def may_create_project(db: Session, user_id: str) -> bool:
    """Only the organization owner creates projects (decision 2026-12-09)."""
    return is_org_owner(db, user_id) or claim_org_owner_if_unset(db, user_id)


def accessible_project_ids(db: Session, user_id: str) -> list[str]:
    return list(db.scalars(select(ProjectMembership.project_id).where(
        ProjectMembership.user_id == user_id, ProjectMembership.membership_status == "ACTIVE")))


def add_owner_membership(db: Session, project: Project, user_id: str) -> ProjectMembership:
    membership = ProjectMembership(project_id=project.project_id, user_id=user_id, role="OWNER",
                                   membership_status="ACTIVE")
    db.add(membership)
    db.flush()
    return membership


def list_members(db: Session, project_id: str, viewer_role: str) -> list[dict]:
    if viewer_role == "VIEWER":
        raise IdentityError(403, "FORBIDDEN")
    rows = db.execute(select(ProjectMembership, UserAccount).join(
        UserAccount, UserAccount.user_id == ProjectMembership.user_id).where(
        ProjectMembership.project_id == project_id, ProjectMembership.membership_status == "ACTIVE",
    ).order_by(ProjectMembership.joined_at)).all()
    members = []
    for membership, user in rows:
        item: dict[str, object] = {"display_name": user.display_name, "role": membership.role}
        if viewer_role in ("OWNER", "ADMIN"):  # MEMBER sees names/roles only
            item.update({"membership_id": membership.membership_id, "user_id": user.user_id,
                         "email": user.email, "joined_at": membership.joined_at,
                         "row_version": membership.row_version})
        members.append(item)
    return members


def create_invitation(db: Session, resolved: ResolvedSession, project_id: str, actor_role: str,
                      email: str, role: str) -> tuple[ProjectInvitation, str]:
    if actor_role not in ("OWNER", "ADMIN"):
        raise IdentityError(403, "FORBIDDEN")
    if role not in ("ADMIN", "REVIEWER", "MEMBER", "VIEWER"):
        raise IdentityError(422, "INVALID_INVITATION_ROLE")
    if actor_role == "ADMIN" and role == "ADMIN":
        raise IdentityError(403, "ADMIN_CANNOT_GRANT_ADMIN")
    require_privileged_step_up(db, resolved)
    normalized = normalize_email(email)
    existing_user = db.scalar(select(UserAccount).where(UserAccount.email == normalized))
    if existing_user and active_membership(db, project_id, existing_user.user_id):
        raise IdentityError(409, "ALREADY_MEMBER")
    now = utcnow()
    # Expire stale pending invites so the partial unique index allows a fresh one.
    db.execute(update(ProjectInvitation).where(
        ProjectInvitation.project_id == project_id, ProjectInvitation.email_normalized == normalized,
        ProjectInvitation.status == "PENDING", ProjectInvitation.expires_at <= now,
    ).values(status="EXPIRED"))
    raw = new_token(32)
    invitation = ProjectInvitation(project_id=project_id, email_normalized=normalized, role=role,
                                   token_hash=sha256_hex(raw), invited_by_user_id=resolved.user.user_id,
                                   created_at=now, expires_at=now + INVITATION_TTL, status="PENDING")
    db.add(invitation)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        if "ck_project_invitation" in str(exc.orig):
            raise IdentityError(422, "INVALID_INVITATION_ROLE") from exc
        raise IdentityError(409, "INVITATION_PENDING") from exc
    security_event(db, "INVITE_CREATED", outcome="ALLOW", actor_id=resolved.user.user_id, project_id=project_id,
                   target_type="invitation", target_id=invitation.invitation_id, metadata={"role": role})
    return invitation, raw


def add_existing_member(db: Session, resolved: ResolvedSession, project_id: str, actor_role: str,
                        email: str, role: str) -> ProjectMembership | None:
    """Add an account that already exists straight into the project. Returns None when no such account exists
    (the caller then sends an invitation instead)."""
    if actor_role not in ("OWNER", "ADMIN"):
        raise IdentityError(403, "FORBIDDEN")
    if role not in ("ADMIN", "REVIEWER", "MEMBER", "VIEWER"):
        raise IdentityError(422, "INVALID_INVITATION_ROLE")
    if actor_role == "ADMIN" and role == "ADMIN":
        raise IdentityError(403, "ADMIN_CANNOT_GRANT_ADMIN")
    require_privileged_step_up(db, resolved)
    user = db.scalar(select(UserAccount).where(UserAccount.email == normalize_email(email)))
    if user is None or user.account_status != "ACTIVE":
        return None
    now = utcnow()
    membership = db.scalar(select(ProjectMembership).where(
        ProjectMembership.project_id == project_id, ProjectMembership.user_id == user.user_id).with_for_update())
    if membership is None:
        membership = ProjectMembership(project_id=project_id, user_id=user.user_id, role=role,
                                       membership_status="ACTIVE", invited_by_user_id=resolved.user.user_id,
                                       joined_at=now)
        db.add(membership)
    elif membership.membership_status == "ACTIVE":
        raise IdentityError(409, "ALREADY_MEMBER", "this person is already a member")
    else:
        membership.role, membership.membership_status = role, "ACTIVE"
        membership.removed_at, membership.joined_at = None, now
        membership.row_version += 1
    try:
        with db.begin_nested():  # a double-click races the unique (project, user) key: answer 409, not 500
            db.flush()
    except IntegrityError as exc:
        raise IdentityError(409, "ALREADY_MEMBER", "this person is already a member") from exc
    security_event(db, "MEMBER_ADDED", outcome="ALLOW", actor_id=resolved.user.user_id, project_id=project_id,
                   target_type="user", target_id=user.user_id, metadata={"role": role})
    return membership


def resend_invitation(db: Session, resolved: ResolvedSession, project_id: str, actor_role: str,
                      invitation_id: str) -> tuple[ProjectInvitation, str]:
    """Revoke a pending invitation and issue a fresh token for the same email and role."""
    old = db.scalar(select(ProjectInvitation).where(
        ProjectInvitation.invitation_id == invitation_id, ProjectInvitation.project_id == project_id))
    if old is None:
        raise IdentityError(404, "NOT_FOUND")
    if old.status == "PENDING":
        revoke_invitation(db, resolved, project_id, actor_role, invitation_id)
        db.flush()
    return create_invitation(db, resolved, project_id, actor_role, old.email_normalized, old.role)


def _pending_invitation(db: Session, raw_token: str, *, lock: bool) -> ProjectInvitation:
    stmt = select(ProjectInvitation).where(ProjectInvitation.token_hash == sha256_hex(raw_token or ""))
    if lock:
        stmt = stmt.with_for_update()
    invitation = db.scalar(stmt)
    if invitation is None or invitation.status != "PENDING":
        raise IdentityError(404, "INVITATION_INVALID")
    if utcnow() > invitation.expires_at:
        invitation.status = "EXPIRED"
        security_event(db, "INVITE_EXPIRED", outcome="DENY", actor_type="SYSTEM",
                       project_id=invitation.project_id, target_type="invitation",
                       target_id=invitation.invitation_id)
        db.commit()
        raise IdentityError(404, "INVITATION_INVALID")
    return invitation


def register_with_invitation(db: Session, raw_token: str, email: str, display_name: str,
                             password: str) -> UserAccount:
    """Invite-only registration: the token must be pending and bound to this exact email."""
    invitation = _pending_invitation(db, raw_token, lock=False)
    if invitation.email_normalized != normalize_email(email):
        raise IdentityError(404, "INVITATION_INVALID")
    user = create_account(db, email, display_name, password)
    security_event(db, "ACCOUNT_REGISTERED", outcome="ALLOW", actor_id=user.user_id,
                   project_id=invitation.project_id, target_type="invitation",
                   target_id=invitation.invitation_id)
    return user


def accept_invitation(db: Session, resolved: ResolvedSession, raw_token: str) -> ProjectMembership:
    invitation = _pending_invitation(db, raw_token, lock=True)  # row lock => single use under concurrency
    if invitation.email_normalized != (resolved.user.email or ""):
        security_event(db, "INVITE_ACCEPTED", outcome="DENY", actor_id=resolved.user.user_id,
                       project_id=invitation.project_id, reason_code="EMAIL_MISMATCH")
        db.commit()
        raise IdentityError(404, "INVITATION_INVALID")
    now = utcnow()
    membership = db.scalar(select(ProjectMembership).where(
        ProjectMembership.project_id == invitation.project_id,
        ProjectMembership.user_id == resolved.user.user_id).with_for_update())
    if membership is None:
        membership = ProjectMembership(project_id=invitation.project_id, user_id=resolved.user.user_id,
                                       role=invitation.role, membership_status="ACTIVE",
                                       invited_by_user_id=invitation.invited_by_user_id, joined_at=now)
        db.add(membership)
    elif membership.membership_status == "ACTIVE":
        raise IdentityError(409, "ALREADY_MEMBER")
    else:
        membership.role = invitation.role
        membership.membership_status = "ACTIVE"
        membership.removed_at = None
        membership.joined_at = now
        membership.row_version += 1
    invitation.status = "ACCEPTED"
    invitation.accepted_at = now
    invitation.accepted_by_user_id = resolved.user.user_id
    db.flush()
    security_event(db, "INVITE_ACCEPTED", outcome="ALLOW", actor_id=resolved.user.user_id,
                   project_id=invitation.project_id, target_type="invitation",
                   target_id=invitation.invitation_id)
    return membership


def revoke_invitation(db: Session, resolved: ResolvedSession, project_id: str, actor_role: str,
                      invitation_id: str) -> None:
    if actor_role not in ("OWNER", "ADMIN"):
        raise IdentityError(403, "FORBIDDEN")
    invitation = db.scalar(select(ProjectInvitation).where(
        ProjectInvitation.invitation_id == invitation_id, ProjectInvitation.project_id == project_id))
    if invitation is None:
        raise IdentityError(404, "NOT_FOUND")
    if invitation.status != "PENDING":
        raise IdentityError(409, "INVITATION_NOT_PENDING")
    invitation.status = "REVOKED"
    invitation.revoked_at = utcnow()
    security_event(db, "INVITE_REVOKED", outcome="ALLOW", actor_id=resolved.user.user_id, project_id=project_id,
                   target_type="invitation", target_id=invitation_id)


def list_invitations(db: Session, project_id: str, actor_role: str) -> list[ProjectInvitation]:
    if actor_role not in ("OWNER", "ADMIN"):
        raise IdentityError(403, "FORBIDDEN")
    return list(db.scalars(select(ProjectInvitation).where(ProjectInvitation.project_id == project_id)
                           .order_by(ProjectInvitation.created_at.desc())))


def _locked_membership(db: Session, project_id: str, membership_id: str) -> ProjectMembership:
    membership = db.scalar(select(ProjectMembership).where(
        ProjectMembership.membership_id == membership_id,
        ProjectMembership.project_id == project_id).with_for_update())
    if membership is None or membership.membership_status == "REMOVED":
        raise IdentityError(404, "NOT_FOUND")
    return membership


def change_member_role(db: Session, resolved: ResolvedSession, project_id: str, actor_role: str,
                       membership_id: str, new_role: str, expected_row_version: int) -> ProjectMembership:
    if actor_role not in ("OWNER", "ADMIN"):
        raise IdentityError(403, "FORBIDDEN")
    if new_role not in ("ADMIN", "REVIEWER", "MEMBER", "VIEWER"):
        # Promotion to OWNER only via the explicit ownership-transfer flow.
        raise IdentityError(422, "INVALID_ROLE", "use ownership transfer to assign OWNER")
    require_privileged_step_up(db, resolved)
    db.execute(select(Project.project_id).where(Project.project_id == project_id).with_for_update())
    membership = _locked_membership(db, project_id, membership_id)
    if membership.row_version != expected_row_version:
        raise IdentityError(409, "STALE_ROW_VERSION")
    if membership.role == "OWNER":
        raise IdentityError(403, "OWNER_PROTECTED", "the OWNER role changes only through ownership transfer")
    if actor_role == "ADMIN" and (membership.role == "ADMIN" or new_role == "ADMIN"):
        raise IdentityError(403, "ADMIN_CANNOT_MANAGE_ADMIN")
    if membership.user_id == resolved.user.user_id:
        raise IdentityError(403, "SELF_ROLE_CHANGE_FORBIDDEN")
    previous = membership.role
    membership.role = new_role
    membership.row_version += 1
    security_event(db, "MEMBER_ROLE_CHANGED", outcome="ALLOW", actor_id=resolved.user.user_id,
                   project_id=project_id, target_type="membership", target_id=membership_id,
                   metadata={"from": previous, "to": new_role})
    return membership


def remove_member(db: Session, resolved: ResolvedSession, project_id: str, actor_role: str,
                  membership_id: str) -> None:
    if actor_role not in ("OWNER", "ADMIN"):
        raise IdentityError(403, "FORBIDDEN")
    require_privileged_step_up(db, resolved)
    db.execute(select(Project.project_id).where(Project.project_id == project_id).with_for_update())
    membership = _locked_membership(db, project_id, membership_id)
    if membership.role == "OWNER":
        raise IdentityError(403, "OWNER_PROTECTED", "the last OWNER cannot be removed")
    if actor_role == "ADMIN" and membership.role == "ADMIN":
        raise IdentityError(403, "ADMIN_CANNOT_MANAGE_ADMIN")
    membership.membership_status = "REMOVED"
    membership.removed_at = utcnow()
    membership.row_version += 1
    # Their agent grants on this project lapse; history (actor IDs, audit) is preserved.
    db.execute(update(AgentGrant).where(AgentGrant.project_id == project_id,
                                        AgentGrant.created_by_user_id == membership.user_id,
                                        AgentGrant.revoked_at.is_(None))
               .values(revoked_at=utcnow(), revoked_by_user_id=resolved.user.user_id,
                       grant_version=AgentGrant.grant_version + 1))
    security_event(db, "MEMBER_REMOVED", outcome="ALLOW", actor_id=resolved.user.user_id, project_id=project_id,
                   target_type="membership", target_id=membership_id)


def transfer_ownership(db: Session, resolved: ResolvedSession, project_id: str, actor_role: str,
                       target_membership_id: str) -> None:
    """One transaction under a project row lock; the partial unique index forbids two OWNERs."""
    if actor_role != "OWNER":
        raise IdentityError(403, "FORBIDDEN")
    require_privileged_step_up(db, resolved)
    project = db.scalar(select(Project).where(Project.project_id == project_id).with_for_update())
    current = db.scalar(select(ProjectMembership).where(
        ProjectMembership.project_id == project_id, ProjectMembership.user_id == resolved.user.user_id,
        ProjectMembership.role == "OWNER", ProjectMembership.membership_status == "ACTIVE").with_for_update())
    if project is None or current is None:
        raise IdentityError(409, "OWNERSHIP_CHANGED")
    target = _locked_membership(db, project_id, target_membership_id)
    if target.membership_status != "ACTIVE" or target.membership_id == current.membership_id:
        raise IdentityError(409, "INVALID_TRANSFER_TARGET")
    current.role = "ADMIN"
    current.row_version += 1
    db.flush()  # release the owner slot before promoting the target (partial unique index)
    target.role = "OWNER"
    target.row_version += 1
    project.owner_user_id = target.user_id
    db.flush()
    security_event(db, "OWNERSHIP_TRANSFERRED", outcome="ALLOW", actor_id=resolved.user.user_id,
                   project_id=project_id, target_type="membership", target_id=target_membership_id)


# ------------------------------------------------------------------ agents
def clean_instructions(text: str | None) -> str | None:
    """Agent instructions guide how an agent works; they are stored, so they must not carry secrets."""
    from .services import SECRET_PATTERN

    text = (text or "").replace("\r\n", "\n").strip()
    if not text:
        return None
    if len(text) > 20000:
        raise IdentityError(422, "INSTRUCTIONS_TOO_LONG", "instructions are limited to 20,000 characters")
    if SECRET_PATTERN.search(text.lower()):
        raise IdentityError(422, "INSTRUCTIONS_CONTAIN_SECRET",
                            "the instructions look like they contain a key, token or password; remove it first")
    return text


def create_agent(db: Session, resolved: ResolvedSession, project_id: str, actor_role: str,
                 name: str, agent_type: str, instructions: str | None = None) -> AgentIdentity:
    if actor_role not in ("OWNER", "ADMIN"):
        raise IdentityError(403, "FORBIDDEN")
    agent = AgentIdentity(project_id=project_id, agent_name=name.strip()[:128], agent_type=agent_type,
                          created_by_user_id=resolved.user.user_id, instructions_md=clean_instructions(instructions))
    db.add(agent)
    db.flush()
    audit(db, "AGENT_CREATED", "agent_identity", agent.agent_id, actor_id=resolved.user.user_id,
          project_id=project_id, metadata={"agent_type": agent_type})
    return agent


def set_agent_instructions(db: Session, resolved: ResolvedSession, project_id: str, actor_role: str,
                           agent_id: str, instructions: str) -> AgentIdentity:
    if actor_role not in ("OWNER", "ADMIN"):
        raise IdentityError(403, "FORBIDDEN")
    agent = db.scalar(select(AgentIdentity).where(AgentIdentity.agent_id == agent_id,
                                                  AgentIdentity.project_id == project_id).with_for_update())
    if agent is None:
        raise IdentityError(404, "AGENT_NOT_FOUND")
    agent.instructions_md = clean_instructions(instructions)
    audit(db, "AGENT_INSTRUCTIONS_SET", "agent_identity", agent.agent_id, actor_id=resolved.user.user_id,
          project_id=project_id, metadata={"length": len(agent.instructions_md or "")})
    return agent


def create_agent_grant(db: Session, resolved: ResolvedSession, project_id: str, actor_role: str, *,
                       agent_id: str, task_id: str | None, allowed_tools: list[str] | None,
                       allowed_paths: list[str] | None, model_classes: list[str] | None,
                       central_token_cap: int | None, local_token_cap: int | None, max_calls: int | None,
                       expires_in_minutes: int | None) -> AgentGrant:
    if actor_role not in ("OWNER", "ADMIN"):
        raise IdentityError(403, "FORBIDDEN")
    require_privileged_step_up(db, resolved)
    agent = db.scalar(select(AgentIdentity).where(AgentIdentity.agent_id == agent_id,
                                                  AgentIdentity.project_id == project_id))
    if agent is None:
        raise IdentityError(404, "NOT_FOUND")
    if agent.status != "ACTIVE":
        raise IdentityError(409, "AGENT_NOT_ACTIVE")
    if task_id is not None:
        task = db.get(Task, task_id)
        if task is None or task.project_id != project_id:
            raise IdentityError(404, "NOT_FOUND")
    tools = list(dict.fromkeys(allowed_tools or DEFAULT_AGENT_TOOLS))
    if MUTATING_TOOLS.intersection(tools) and agent.agent_type != "IMPLEMENTER":
        raise IdentityError(422, "MUTATION_REQUIRES_IMPLEMENTER")
    if COMMAND_TOOLS.intersection(tools) and task_id is None:
        raise IdentityError(422, "COMMAND_TOOLS_REQUIRE_TASK_SCOPE")
    ttl = timedelta(minutes=expires_in_minutes) if expires_in_minutes else AGENT_GRANT_MAX
    grant = AgentGrant(
        agent_id=agent_id, project_id=project_id, task_id=task_id, scopes=["TASK" if task_id else "PROJECT"],
        allowed_tools=tools, allowed_paths=allowed_paths or [], model_classes=model_classes or ["LOCAL"],
        central_token_cap=central_token_cap, local_token_cap=local_token_cap, max_calls=max_calls,
        expires_at=utcnow() + min(ttl, AGENT_GRANT_MAX), created_by_user_id=resolved.user.user_id,
    )
    db.add(grant)
    db.flush()
    security_event(db, "AGENT_GRANT_CREATED", outcome="ALLOW", actor_id=resolved.user.user_id,
                   project_id=project_id, target_type="agent_grant", target_id=grant.grant_id)
    return grant


def revoke_agent_grant(db: Session, resolved: ResolvedSession, project_id: str, actor_role: str,
                       grant_id: str) -> AgentGrant:
    if actor_role not in ("OWNER", "ADMIN"):
        raise IdentityError(403, "FORBIDDEN")
    grant = db.scalar(select(AgentGrant).where(AgentGrant.grant_id == grant_id,
                                               AgentGrant.project_id == project_id).with_for_update())
    if grant is None:
        raise IdentityError(404, "NOT_FOUND")
    if grant.revoked_at is None:
        grant.revoked_at = utcnow()
        grant.revoked_by_user_id = resolved.user.user_id
        grant.grant_version += 1
        security_event(db, "AGENT_GRANT_REVOKED", outcome="ALLOW", actor_id=resolved.user.user_id,
                       project_id=project_id, target_type="agent_grant", target_id=grant_id)
    return grant


def authorize_agent_tool(db: Session, grant_id: str, project_id: str, task_id: str, tool_name: str,
                         expected_grant_version: int | None = None) -> AgentGrant:
    """Re-checked immediately before every agent tool call (child 02: revocation at next call)."""
    grant = db.scalar(select(AgentGrant).where(AgentGrant.grant_id == grant_id))
    if grant is None or grant.project_id != project_id:
        raise IdentityError(404, "NOT_FOUND")
    agent = db.scalar(select(AgentIdentity).where(AgentIdentity.agent_id == grant.agent_id,
                                                  AgentIdentity.project_id == project_id))
    if grant.revoked_at is not None or agent is None or agent.status != "ACTIVE":
        raise IdentityError(403, "AGENT_GRANT_REVOKED")
    if utcnow() >= grant.expires_at:
        raise IdentityError(403, "AGENT_GRANT_EXPIRED")
    if expected_grant_version is not None and grant.grant_version != expected_grant_version:
        raise IdentityError(403, "AGENT_GRANT_VERSION_CHANGED")
    if grant.task_id is not None and grant.task_id != task_id:
        raise IdentityError(403, "AGENT_TASK_SCOPE")
    if tool_name not in (grant.allowed_tools or []):
        raise IdentityError(403, "AGENT_TOOL_NOT_GRANTED")
    return grant


EMAIL_CHANGE_TTL_SECONDS = 24 * 3600


def _email_change_signature(user_id: str, new_email: str, expires: int, current_email: str) -> str:
    import hashlib
    import hmac

    from .crypto_primitives import _data_key

    # Bound to the current address: once the change is applied the same link stops working (single use).
    return hmac.new(_data_key(), f"email|{user_id}|{new_email}|{expires}|{current_email}".encode(),
                    hashlib.sha256).hexdigest()


def request_email_change(db: Session, user_id: str, new_email: str, password: str) -> str:
    """Send a confirmation link to the NEW address; the account changes only when that link is opened."""
    import base64

    from . import mailer

    user = db.get(UserAccount, user_id)
    credential = db.scalar(select(AuthCredential).where(AuthCredential.user_id == user_id))
    if user is None or credential is None or not verify_password(credential.password_hash, password):
        raise IdentityError(403, "REAUTH_FAILED", "The password is not correct")
    normalized = normalize_email(new_email)
    if "@" not in normalized or len(normalized) > 254:
        raise IdentityError(422, "INVALID_EMAIL", "Enter a valid email address")
    if normalized == (user.email or ""):
        raise IdentityError(409, "SAME_EMAIL", "That is already your email address")
    if db.scalar(select(UserAccount).where(UserAccount.email == normalized)):
        raise IdentityError(409, "EMAIL_IN_USE", "Another account already uses that address")
    expires = int(utcnow().timestamp()) + EMAIL_CHANGE_TTL_SECONDS
    encoded = base64.urlsafe_b64encode(normalized.encode()).decode().rstrip("=")
    token = f"{user_id}.{encoded}.{expires}.{_email_change_signature(user_id, normalized, expires, user.email or '')}"
    result = mailer.send(normalized, "Confirm your new Secure Token email address",
                         f"Someone asked to use {normalized} for the Secure Token account of {user.display_name}.\n\n"
                         f"Confirm the change:\n{mailer.app_url()}/?confirm-email={token}\n\n"
                         "The link expires in 24 hours. If this was not you, ignore this email.\n")
    security_event(db, "EMAIL_CHANGE_REQUESTED", outcome="ALLOW", actor_id=user_id,
                   metadata={"delivery": result.status})
    return result.status


def confirm_email_change(db: Session, token: str) -> str:
    import base64
    import hmac

    try:
        user_id, encoded, expires_raw, signature = token.split(".", 3)
        new_email = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode()
        expires = int(expires_raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise IdentityError(400, "INVALID_TOKEN", "This confirmation link is not valid") from exc
    user = db.get(UserAccount, user_id)
    if user is None or expires < int(utcnow().timestamp()) or not hmac.compare_digest(
            signature, _email_change_signature(user_id, new_email, expires, user.email or "")):
        raise IdentityError(400, "INVALID_TOKEN", "This confirmation link is not valid or has expired")
    if db.scalar(select(UserAccount).where(UserAccount.email == new_email, UserAccount.user_id != user_id)):
        raise IdentityError(409, "EMAIL_IN_USE", "Another account already uses that address")
    user.email = new_email
    security_event(db, "EMAIL_CHANGED", outcome="ALLOW", actor_id=user_id)
    return new_email
