"""Operator bootstrap: first Core account and the synthetic Provider A/B demo tenants."""
from src.st_app.bootstrap import seed_pool_demo
from src.st_app.pool import service
from src.st_app.pool.auth import login
from src.st_app.pool.db import tenant_scope


def test_seed_pool_demo_creates_two_isolated_ready_tenants(monkeypatch):
    monkeypatch.setenv("ST_BOOTSTRAP_PASSWORD", "correct horse battery staple")
    summary = seed_pool_demo(domain="seed.example.test")
    a, b = summary["providers"]["A"], summary["providers"]["B"]
    assert a["provider_org_id"] != b["provider_org_id"]
    admin = login(a["accounts"]["admin"], "correct horse battery staple").actor
    assert admin.provider_org_id == a["provider_org_id"] and "PROVIDER_ORG_OWNER" in admin.roles
    with tenant_scope(a["provider_org_id"]) as db:
        policies = service.list_policies(db, admin)
    assert [p["state"] for p in policies] == ["ACTIVE"]
    assert policies[0]["author_id"] and policies[0]["approver_id"]  # both steps recorded
    with tenant_scope(b["provider_org_id"]) as db:
        assert service.list_claims(db, login(b["accounts"]["admin"], "correct horse battery staple").actor) == []
    assert set(a["service_tokens"]) == {"integration", "ledger"}
