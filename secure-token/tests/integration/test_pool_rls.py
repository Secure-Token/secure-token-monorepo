"""Child 16 §E: PostgreSQL-enforced tenant isolation for the simulated Pool."""
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from src.st_app.models import utcnow
from src.st_app.pool.db import system_scope, tenant_scope
from src.st_app.pool.models import (
    TENANT_TABLES,
    PoolReserve,
    ProviderOrganization,
    SimulatedLedgerEntry,
)


def _org(name: str) -> str:
    org_id = str(uuid4())
    with tenant_scope(org_id) as db:
        db.add(ProviderOrganization(provider_org_id=org_id, name=name, legal_country="ZZ",
                                    processing_region="sim-1"))
        db.commit()
    return org_id


def _reserve(org_id: str) -> str:
    now = utcnow()
    reserve_id = str(uuid4())
    with tenant_scope(org_id) as db:
        db.add(PoolReserve(reserve_id=reserve_id, provider_org_id=org_id, client_ref="c", cycle_start=now,
                           cycle_end=now, currency="SIMCUR", monthly_limit=Decimal(100), balance=Decimal(100)))
        db.commit()
    return reserve_id


def test_role_is_restricted_and_every_tenant_table_forces_rls():
    with system_scope() as db:
        role = db.execute(text("SELECT rolsuper, rolbypassrls, rolcanlogin FROM pg_roles "
                               "WHERE rolname = 'st_pool_rls'")).one()
        assert tuple(role) == (False, False, False)
        rows = db.execute(text(
            "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, pg_get_userbyid(c.relowner) "
            "FROM pg_class c WHERE c.relnamespace = current_schema()::regnamespace AND c.relkind = 'r'"
        )).all()
    flags = {name: (rls, force, owner) for name, rls, force, owner in rows}
    for table in TENANT_TABLES:
        assert flags[table][:2] == (True, True), table
        assert flags[table][2] != "st_pool_rls", table  # role never owns tenant tables


def test_cross_tenant_reads_return_nothing_and_missing_context_fails_closed():
    org_a, org_b = _org("Provider A (synthetic)"), _org("Provider B (synthetic)")
    _reserve(org_a)
    with tenant_scope(org_b) as db:
        assert db.scalars(select(PoolReserve)).all() == []
        assert [o.provider_org_id for o in db.scalars(select(ProviderOrganization))] == [org_b]
    with tenant_scope(None) as db:
        assert db.scalars(select(ProviderOrganization)).all() == []
        assert db.scalars(select(PoolReserve)).all() == []
    with tenant_scope(org_a) as db:
        assert len(db.scalars(select(PoolReserve)).all()) == 1


def test_writing_into_another_tenant_is_rejected_by_with_check():
    org_a, org_b = _org("A"), _org("B")
    with tenant_scope(org_a) as db:
        now = utcnow()
        db.add(PoolReserve(provider_org_id=org_b, client_ref="x", cycle_start=now, cycle_end=now,
                           currency="SIMCUR", monthly_limit=Decimal(1), balance=Decimal(1)))
        with pytest.raises(ProgrammingError, match="row-level security"):
            db.commit()


def test_ledger_is_append_only_and_role_cannot_touch_core_tables():
    org = _org("Ledger org")
    reserve_id = _reserve(org)
    with tenant_scope(org) as db:
        entry = SimulatedLedgerEntry(provider_org_id=org, reserve_id=reserve_id, account="RESERVE",
                                     entry_type="FUNDING", reserve_delta=Decimal(100), currency="SIMCUR",
                                     idempotency_key=f"fund:{uuid4()}", correlation_key="fund", posted_by="system")
        db.add(entry)
        db.commit()
        with pytest.raises(DBAPIError):
            db.execute(text("UPDATE simulated_ledger_entry SET reserve_delta = 0"))
        db.rollback()
        with pytest.raises(DBAPIError):
            db.execute(text("DELETE FROM simulated_ledger_entry"))
        db.rollback()
        for core_table in ("project", "task", "user_account", "core_evidence_export"):
            with pytest.raises(ProgrammingError, match="permission denied"):
                db.execute(text(f"SELECT 1 FROM {core_table} LIMIT 1"))
            db.rollback()


def test_tenant_context_does_not_leak_across_pooled_transactions():
    org = _org("Leak check")
    with tenant_scope(org) as db:
        assert db.execute(text("SELECT current_setting('app.provider_org_id', true)")).scalar() == org
    with tenant_scope(None) as db:
        assert db.execute(text("SELECT current_setting('app.provider_org_id', true)")).scalar() in (None, "")
        assert db.execute(text("SELECT current_user")).scalar() == "st_pool_rls"
