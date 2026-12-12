"""Organization hierarchy: one organization owner creates projects; admins manage only their own projects."""
from __future__ import annotations

import pytest
from sqlalchemy import update

from src.st_app.database import SessionLocal
from src.st_app.main import app
from src.st_app.models import UserAccount
from tests.integration.test_identity_rbac import (
    enroll_totp_and_reauth,
    invite_and_join,
    new_project,
)
from tests.support import user_client

pytestmark = pytest.mark.org_rules


@pytest.fixture
def org_owner():
    """Make a fresh account the organization owner for this test, then restore whoever held it before."""
    with SessionLocal() as db:
        previous = db.scalar(UserAccount.__table__.select().with_only_columns(UserAccount.user_id)
                             .where(UserAccount.org_role == "OWNER"))
        db.execute(update(UserAccount).where(UserAccount.org_role == "OWNER").values(org_role="MEMBER"))
        db.commit()
    owner = user_client(app, "Org Owner")
    with SessionLocal() as db:
        db.execute(update(UserAccount).where(UserAccount.user_id == owner.user_id).values(org_role="OWNER"))
        db.commit()
    enroll_totp_and_reauth(owner)
    yield owner
    with SessionLocal() as db:
        db.execute(update(UserAccount).where(UserAccount.org_role == "OWNER").values(org_role="MEMBER"))
        if previous:
            db.execute(update(UserAccount).where(UserAccount.user_id == previous).values(org_role="OWNER"))
        db.commit()


def test_only_the_org_owner_creates_projects(org_owner, tmp_path):
    me = org_owner.get("/api/v1/me").json()["account"]
    assert me["org_role"] == "OWNER" and me["can_create_project"] is True
    project_id = new_project(org_owner, tmp_path / "a")

    outsider = user_client(app, "Someone Else")
    assert outsider.get("/api/v1/me").json()["account"]["can_create_project"] is False
    denied = outsider.post("/api/v1/projects", json={"name": "Mine"})
    assert denied.status_code == 403 and "ORG_OWNER_ONLY" in denied.text

    reviewer = invite_and_join(org_owner, project_id, "REVIEWER", "Rev One")
    assert reviewer.post("/api/v1/projects", json={"name": "Nope"}).status_code == 403
    admin = invite_and_join(org_owner, project_id, "ADMIN", "Adm One")
    assert admin.post("/api/v1/projects", json={"name": "Nope"}).status_code == 403


def test_admins_see_and_manage_only_their_own_projects(org_owner, tmp_path):
    first = new_project(org_owner, tmp_path / "one", name="One")
    second = new_project(org_owner, tmp_path / "two", name="Two")
    admin_one = invite_and_join(org_owner, first, "ADMIN", "Admin First")
    admin_two = invite_and_join(org_owner, second, "ADMIN", "Admin Second")

    visible = {p["project_id"] for p in admin_one.get("/api/v1/me").json()["projects"]}
    assert first in visible and second not in visible
    assert admin_one.get(f"/api/v1/projects/{second}/members").status_code in (403, 404)
    assert admin_one.get(f"/api/v1/projects/{second}/member-candidates").status_code in (403, 404)
    owner_sees = {p["project_id"] for p in org_owner.get("/api/v1/me").json()["projects"]}
    assert {first, second} <= owner_sees

    enroll_totp_and_reauth(admin_one)
    candidates = admin_one.get(f"/api/v1/projects/{first}/member-candidates").json()
    assert "ADMIN" not in candidates["grantable_roles"]
    ids = {p["user_id"] for p in candidates["people"]}
    assert admin_one.user_id not in ids and admin_two.user_id in ids  # members of the project are not offered
    email = next(p["email"] for p in candidates["people"] if p["user_id"] == admin_two.user_id)
    assert admin_one.post(f"/api/v1/projects/{first}/members",
                          json={"email": email, "role": "ADMIN"}).status_code == 403
    added = admin_one.post(f"/api/v1/projects/{first}/members", json={"email": email, "role": "REVIEWER"})
    assert added.status_code == 201 and added.json()["result"] == "ADDED"
    assert {p["project_id"] for p in admin_two.get("/api/v1/me").json()["projects"]} >= {first, second}


def test_member_candidates_need_owner_or_admin(org_owner, tmp_path):
    project_id = new_project(org_owner, tmp_path / "c")
    member = invite_and_join(org_owner, project_id, "MEMBER", "Plain Member")
    assert member.get(f"/api/v1/projects/{project_id}/member-candidates").status_code == 403
