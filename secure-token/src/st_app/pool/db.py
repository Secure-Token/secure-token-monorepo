"""Tenant-scoped database sessions for the provider domain (child 16 §E).

Each transaction opened by a provider session first executes
``SET LOCAL ROLE st_pool_rls`` and ``set_config('app.provider_org_id', <tenant>, true)``.
Both are transaction-local, so a pooled connection never carries tenant context into its next
use. A session without tenant context still assumes the restricted role and therefore sees no
tenant rows at all (fail closed).
"""
from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import event, text
from sqlalchemy.orm import Session, sessionmaker

from ..database import engine

POOL_ROLE = os.getenv("ST_POOL_DB_ROLE", "st_pool_rls")
PoolSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


@event.listens_for(PoolSessionLocal, "after_begin")
def _apply_tenant_context(session: Session, _transaction, connection) -> None:
    mode = session.info.get("pool_mode", "tenant")
    connection.execute(text(f"SET LOCAL ROLE {POOL_ROLE}"))
    org = session.info.get("provider_org_id")
    if org:
        connection.execute(text("SELECT set_config('app.provider_org_id', :org, true)"), {"org": org})
    if mode == "auth_lookup":
        connection.execute(text("SELECT set_config('app.provider_auth_lookup', 'on', true)"))
    elif mode == "discovery":
        connection.execute(text("SELECT set_config('app.provider_discovery', 'on', true)"))


def tenant_session(provider_org_id: str | None) -> Session:
    session = PoolSessionLocal()
    session.info["pool_mode"] = "tenant"
    session.info["provider_org_id"] = provider_org_id
    return session


@contextmanager
def tenant_scope(provider_org_id: str | None) -> Iterator[Session]:
    session = tenant_session(provider_org_id)
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@contextmanager
def auth_lookup_scope() -> Iterator[Session]:
    """Pre-tenant identity resolution: may only SELECT provider_user/credential/session rows."""
    session = PoolSessionLocal()
    session.info["pool_mode"] = "auth_lookup"
    try:
        yield session
    finally:
        session.close()


@contextmanager
def system_scope() -> Iterator[Session]:
    """Tenant discovery only: still the restricted role; may SELECT provider_organization rows."""
    session = PoolSessionLocal()
    session.info["pool_mode"] = "discovery"
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def bind_tenant(session: Session, provider_org_id: str) -> None:
    """Switch a not-yet-bound session to a tenant; applies from the next transaction."""
    if session.in_transaction():
        session.commit()
    session.info["provider_org_id"] = provider_org_id
    session.info["pool_mode"] = "tenant"
