"""Provider identities, sessions and role grants (child 16 §16.4, §E).

Provider sessions are a separate audience from Core sessions: different table, cookie and
route prefix, so a Core session can never call a provider mutation route (and vice versa).
Service identities (INTEGRATION_SERVICE, SYSTEM_LEDGER) authenticate with a bearer token
whose SHA-256 hash is stored; the raw token is shown exactly once.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..crypto_primitives import (
    hash_password,
    new_token,
    password_policy_violation,
    sha256_hex,
    utcnow,
    verify_password,
)
from .db import auth_lookup_scope, tenant_scope
from .models import (
    HUMAN_ROLES,
    OWNER_DUTIES,
    PROVIDER_ROLES,
    SERVICE_ROLES,
    ProviderAuditEvent,
    ProviderCredential,
    ProviderMembership,
    ProviderOrganization,
    ProviderRoleGrant,
    ProviderSession,
    ProviderUser,
)

IDLE_TIMEOUT = timedelta(minutes=30)
ABSOLUTE_TIMEOUT = timedelta(hours=12)
# Roles that may grant roles. A grantor can never grant a role to themselves (separation of duties).
GRANTING_ROLES = {"PROVIDER_ORG_OWNER"}
OWNER_ONLY_GRANTS = {"PROVIDER_ORG_OWNER", "SYSTEM_LEDGER", "INTEGRATION_SERVICE"}
_DUMMY_HASH = hash_password("timing-equaliser-not-a-real-password")


class PoolError(Exception):
    def __init__(self, status: int, code: str, message: str | None = None, headers: dict | None = None):
        super().__init__(message or code)
        self.status, self.code, self.message, self.headers = status, code, message or code, headers or {}


@dataclass
class ProviderActor:
    provider_org_id: str
    user_id: str
    kind: str                      # HUMAN | SERVICE
    roles: set[str] = field(default_factory=set)
    session_id: str | None = None

    def has(self, *roles: str) -> bool:
        return bool(self.roles & set(roles))

    def require(self, *roles: str) -> None:
        if not self.has(*roles):
            raise PoolError(403, "FORBIDDEN", "Role not permitted for this action")

    @property
    def actor_type(self) -> str:
        return "SERVICE" if self.kind == "SERVICE" else "HUMAN"


def audit(db: Session, actor: ProviderActor | None, action: str, entity_type: str, entity_id: str | None,
          result_code: str, *, org_id: str | None = None, state_version: int | None = None,
          policy_hash: str | None = None, evidence_hash: str | None = None, request_id: str | None = None,
          metadata: dict | None = None) -> None:
    """Structured audit. Callers pass identifiers and hashes only — never payloads or tokens."""
    resolved_org = org_id or (actor.provider_org_id if actor is not None else None)
    if resolved_org is None:
        raise ValueError("audit events need a provider org (explicit or from the actor)")
    db.add(ProviderAuditEvent(
        provider_org_id=resolved_org, actor_type=actor.actor_type if actor else "SYSTEM",
        actor_id=actor.user_id if actor else None, action=action, entity_type=entity_type, entity_id=entity_id,
        result_code=result_code, state_version=state_version, policy_hash=policy_hash,
        evidence_hash=evidence_hash, request_id=request_id, metadata_json=metadata or {},
    ))


def active_roles(db: Session, org_id: str, user_id: str) -> set[str]:
    now = utcnow()
    grants = db.scalars(select(ProviderRoleGrant).where(
        ProviderRoleGrant.provider_org_id == org_id, ProviderRoleGrant.provider_user_id == user_id,
        ProviderRoleGrant.revoked_at.is_(None))).all()
    roles = {g.role for g in grants if g.valid_from <= now and (g.expires_at is None or g.expires_at > now)}
    if "PROVIDER_ORG_OWNER" in roles:
        roles |= set(OWNER_DUTIES)  # the owner holds every pool duty
    return roles


def bootstrap_organization(name: str, owner_email: str, owner_name: str, owner_password: str, *,
                           legal_country: str = "ZZ", processing_region: str = "sim-1",
                           org_id: str | None = None) -> tuple[str, str]:
    """Platform-operator bootstrap of a simulated provider tenant with its first owner."""
    violation = password_policy_violation(owner_password)
    if violation:
        raise PoolError(422, "INVALID_INPUT", violation)
    org = ProviderOrganization(name=name, legal_country=legal_country, processing_region=processing_region)
    if org_id:
        org.provider_org_id = org_id
    else:
        from ..models import uuid_string
        org.provider_org_id = uuid_string()
    with tenant_scope(org.provider_org_id) as db:
        db.add(org)
        db.flush()
        owner = _create_user(db, org.provider_org_id, owner_email, owner_name, "HUMAN")
        db.add(ProviderCredential(provider_org_id=org.provider_org_id, provider_user_id=owner.provider_user_id,
                                  password_hash=hash_password(owner_password)))
        db.add(ProviderRoleGrant(provider_org_id=org.provider_org_id, provider_user_id=owner.provider_user_id,
                                 role="PROVIDER_ORG_OWNER", granted_by=None))
        audit(db, None, "provider_org.bootstrap", "provider_organization", org.provider_org_id, "OK",
              org_id=org.provider_org_id)
        db.commit()
        return org.provider_org_id, owner.provider_user_id


def _create_user(db: Session, org_id: str, email: str, display_name: str, kind: str) -> ProviderUser:
    email = email.strip().lower()
    with auth_lookup_scope() as lookup:  # e-mail is globally unique; check without revealing the tenant
        if lookup.scalar(select(ProviderUser.provider_user_id).where(ProviderUser.email == email)):
            raise PoolError(409, "INVALID_INPUT", "Email already registered")
    user = ProviderUser(provider_org_id=org_id, email=email, display_name=display_name.strip(), user_kind=kind)
    db.add(user)
    db.flush()
    db.add(ProviderMembership(provider_org_id=org_id, provider_user_id=user.provider_user_id))
    return user


def create_user(db: Session, actor: ProviderActor, email: str, display_name: str, roles: list[str],
                password: str | None = None) -> dict:
    """Create a human (password) or service (token) identity in the actor's tenant."""
    actor.require(*GRANTING_ROLES)
    roles = sorted(set(roles))
    if not roles or any(role not in PROVIDER_ROLES for role in roles):
        raise PoolError(422, "INVALID_INPUT", "Unknown provider role: people are OWNER or CLAIMANT")
    if set(roles) & OWNER_ONLY_GRANTS and not actor.has("PROVIDER_ORG_OWNER"):
        raise PoolError(403, "FORBIDDEN", "Only the provider owner may grant administrative or service roles")
    is_service = bool(set(roles) & set(SERVICE_ROLES))
    if is_service and set(roles) - set(SERVICE_ROLES):
        raise PoolError(422, "INVALID_INPUT", "Service identities cannot hold human roles")
    user = _create_user(db, actor.provider_org_id, email, display_name, "SERVICE" if is_service else "HUMAN")
    token = None
    if is_service:
        token = "stp_" + new_token()
        db.add(ProviderCredential(provider_org_id=actor.provider_org_id, provider_user_id=user.provider_user_id,
                                  service_token_hash=sha256_hex(token)))
    else:
        violation = password_policy_violation(password or "")
        if violation or password is None:
            raise PoolError(422, "INVALID_INPUT", violation or "A password is required")
        db.add(ProviderCredential(provider_org_id=actor.provider_org_id, provider_user_id=user.provider_user_id,
                                  password_hash=hash_password(password)))
    for role in roles:
        db.add(ProviderRoleGrant(provider_org_id=actor.provider_org_id, provider_user_id=user.provider_user_id,
                                 role=role, granted_by=actor.user_id))
    audit(db, actor, "provider_user.create", "provider_user", user.provider_user_id, "OK",
          metadata={"roles": roles, "kind": user.user_kind})
    db.commit()
    return {"provider_user_id": user.provider_user_id, "roles": roles, "kind": user.user_kind,
            "service_token": token}


def grant_role(db: Session, actor: ProviderActor, user_id: str, role: str) -> None:
    actor.require(*GRANTING_ROLES)
    if role not in HUMAN_ROLES:
        raise PoolError(422, "INVALID_INPUT", "People are granted PROVIDER_ORG_OWNER or CLAIMANT")
    if user_id == actor.user_id:
        raise PoolError(403, "SELF_REVIEW_FORBIDDEN", "Actors cannot grant roles to themselves")
    if role in OWNER_ONLY_GRANTS and not actor.has("PROVIDER_ORG_OWNER"):
        raise PoolError(403, "FORBIDDEN")
    user = db.get(ProviderUser, user_id)
    if user is None or user.user_kind != "HUMAN":
        raise PoolError(404, "NOT_FOUND")
    if role not in active_roles(db, actor.provider_org_id, user_id):
        db.add(ProviderRoleGrant(provider_org_id=actor.provider_org_id, provider_user_id=user_id, role=role,
                                 granted_by=actor.user_id))
    audit(db, actor, "provider_role.grant", "provider_user", user_id, "OK", metadata={"role": role})
    db.commit()


def revoke_role(db: Session, actor: ProviderActor, user_id: str, role: str) -> None:
    actor.require(*GRANTING_ROLES)
    if user_id == actor.user_id and role == "PROVIDER_ORG_OWNER":
        raise PoolError(409, "INVALID_INPUT", "The owner cannot revoke their own ownership")
    now = utcnow()
    grants = db.scalars(select(ProviderRoleGrant).where(
        ProviderRoleGrant.provider_user_id == user_id, ProviderRoleGrant.role == role,
        ProviderRoleGrant.revoked_at.is_(None))).all()
    if not grants:
        raise PoolError(404, "NOT_FOUND")
    for grant in grants:
        grant.revoked_at = now
    audit(db, actor, "provider_role.revoke", "provider_user", user_id, "OK", metadata={"role": role})
    db.commit()


@dataclass
class IssuedProviderSession:
    token: str
    csrf_token: str
    actor: ProviderActor


def login(email: str, password: str) -> IssuedProviderSession:
    email = email.strip().lower()
    with auth_lookup_scope() as lookup:
        row = lookup.execute(select(ProviderUser, ProviderCredential).join(
            ProviderCredential, ProviderCredential.provider_user_id == ProviderUser.provider_user_id).where(
            ProviderUser.email == email)).first()
    stored_hash = row[1].password_hash if row is not None else None
    if row is None or stored_hash is None:
        verify_password(_DUMMY_HASH, password)  # equalise timing for unknown accounts
        raise PoolError(401, "AUTHENTICATION_FAILED", "Invalid email or password")
    user = row[0]
    if user.status != "ACTIVE" or not verify_password(stored_hash, password):
        raise PoolError(401, "AUTHENTICATION_FAILED", "Invalid email or password")
    token, csrf = new_token(), new_token()
    now = utcnow()
    with tenant_scope(user.provider_org_id) as db:
        session = ProviderSession(provider_org_id=user.provider_org_id, provider_user_id=user.provider_user_id,
                                  token_hash=sha256_hex(token), csrf_token_hash=sha256_hex(csrf),
                                  idle_expires_at=now + IDLE_TIMEOUT, absolute_expires_at=now + ABSOLUTE_TIMEOUT)
        db.add(session)
        db.flush()
        actor = ProviderActor(user.provider_org_id, user.provider_user_id, "HUMAN",
                              active_roles(db, user.provider_org_id, user.provider_user_id), session.session_id)
        audit(db, actor, "provider_auth.login", "provider_session", session.session_id, "OK")
        db.commit()
        actor.session_id = session.session_id
    return IssuedProviderSession(token, csrf, actor)


def resolve_session(raw_token: str | None, csrf_token: str | None, *, require_csrf: bool) -> ProviderActor | None:
    if not raw_token:
        return None
    with auth_lookup_scope() as lookup:
        session = lookup.scalar(select(ProviderSession).where(ProviderSession.token_hash == sha256_hex(raw_token)))
    now = utcnow()
    if session is None or session.revoked_at or session.idle_expires_at <= now or session.absolute_expires_at <= now:
        return None
    if require_csrf and (not csrf_token or sha256_hex(csrf_token) != session.csrf_token_hash):
        raise PoolError(403, "CSRF_INVALID", "CSRF token missing or invalid")
    with tenant_scope(session.provider_org_id) as db:
        live = db.get(ProviderSession, session.session_id)
        user = db.get(ProviderUser, session.provider_user_id)
        if live is None or user is None or user.status != "ACTIVE":
            return None
        if (now - live.last_seen_at).total_seconds() > 60:
            live.last_seen_at = now
            live.idle_expires_at = min(now + IDLE_TIMEOUT, live.absolute_expires_at)
            db.commit()
        return ProviderActor(session.provider_org_id, session.provider_user_id, "HUMAN",
                             active_roles(db, session.provider_org_id, session.provider_user_id), session.session_id)


def resolve_service_token(raw_token: str | None) -> ProviderActor | None:
    if not raw_token or not raw_token.startswith("stp_"):
        return None
    with auth_lookup_scope() as lookup:
        row = lookup.execute(select(ProviderUser, ProviderCredential).join(
            ProviderCredential, ProviderCredential.provider_user_id == ProviderUser.provider_user_id).where(
            ProviderCredential.service_token_hash == sha256_hex(raw_token))).first()
    if row is None or row[0].status != "ACTIVE" or row[0].user_kind != "SERVICE":
        return None
    user = row[0]
    with tenant_scope(user.provider_org_id) as db:
        roles = active_roles(db, user.provider_org_id, user.provider_user_id)
    return ProviderActor(user.provider_org_id, user.provider_user_id, "SERVICE", roles & set(SERVICE_ROLES))


def logout(actor: ProviderActor) -> None:
    with tenant_scope(actor.provider_org_id) as db:
        session = db.get(ProviderSession, actor.session_id)
        if session and session.revoked_at is None:
            session.revoked_at = utcnow()
            audit(db, actor, "provider_auth.logout", "provider_session", session.session_id, "OK")
            db.commit()
