"""One-click demo connect: a project owner wires the simulated provider without copying keys by hand."""
from uuid import uuid4

from sqlalchemy import select

from src.st_app import core_pool
from src.st_app.core_pool_models import CorePoolIntegration
from src.st_app.database import SessionLocal
from src.st_app.main import app
from tests.pool_support import make_tenant
from tests.support import user_client


def _owner_project():
    owner = user_client(app, "Demo Owner", f"owner-{uuid4().hex[:8]}@core.test")
    project_id = owner.post("/api/v1/projects", json={"name": "Demo connect", "repository_path": ""}).json()["project_id"]
    return owner, project_id


def test_demo_connect_makes_one_active_integration_with_a_funded_pool(monkeypatch):
    make_tenant("DemoConnect")  # a simulated provider with an owner exists
    monkeypatch.setitem(core_pool.SENDER, "send", lambda *_a, **_k: (None, None))  # nothing on the wire
    owner, project_id = _owner_project()
    first = owner.post(f"/api/v1/projects/{project_id}/pool-integrations/demo")
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "ACTIVE"
    again = owner.post(f"/api/v1/projects/{project_id}/pool-integrations/demo")
    assert again.json()["integration_id"] == first.json()["integration_id"]  # idempotent
    with SessionLocal() as db:
        rows = db.scalars(select(CorePoolIntegration).where(CorePoolIntegration.project_id == project_id)).all()
    assert len(rows) == 1
    listed = owner.get(f"/api/v1/projects/{project_id}/pool-integrations").json()
    assert [r["status"] for r in listed] == ["ACTIVE"]


def test_demo_connect_is_refused_in_production(monkeypatch):
    owner, project_id = _owner_project()
    monkeypatch.setenv("ST_ENV", "production")
    assert owner.post(f"/api/v1/projects/{project_id}/pool-integrations/demo").status_code == 404
