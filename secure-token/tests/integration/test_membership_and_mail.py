"""Project creation, adding members, invitations and MFA stay usable when mail or keys fail (no 500s)."""
from __future__ import annotations

import pytest

from src.st_app import mailer
from src.st_app.authz import CAPABILITIES
from src.st_app.crypto_primitives import totp_code
from src.st_app.main import app
from tests.integration.test_identity_rbac import (
    enroll_totp_and_reauth,
    invite_and_join,
    new_project,
)
from tests.support import TEST_PASSWORD, provision_user, user_client


def test_a_project_without_a_repository_gets_its_own_workspace():
    member = user_client(app, "Fresh")
    created = member.post("/api/v1/projects", json={"name": "  Empty start  "})
    assert created.status_code == 201, created.text
    assert created.json()["role"] == "OWNER"
    projects = member.get("/api/projects").json()
    path = next(p for p in projects if p["project_id"] == created.json()["project_id"])["repository_path"]
    assert "workspace-" in path  # its own workspace, never the server's working folder


def test_project_name_and_path_are_validated():
    user = user_client(app, "Validator")
    assert user.post("/api/v1/projects", json={"name": "   "}).status_code == 422
    missing = user.post("/api/v1/projects", json={"name": "x", "repository_path": "Z:/definitely/not/here"})
    assert missing.status_code == 422


def test_owner_adds_an_existing_account_directly(tmp_path):
    owner = user_client(app, "Owner A")
    enroll_totp_and_reauth(owner)
    project_id = new_project(owner, tmp_path)
    existing = user_client(app, "Existing Person")
    email = existing.get("/api/v1/me").json()["account"]["email"]
    added = owner.post(f"/api/v1/projects/{project_id}/members", json={"email": email, "role": "MEMBER"})
    assert added.status_code == 201 and added.json()["result"] == "ADDED", added.text
    me = existing.get("/api/v1/me").json()
    assert any(p["project_id"] == project_id and p["role"] == "MEMBER" for p in me["projects"])
    again = owner.post(f"/api/v1/projects/{project_id}/members", json={"email": email, "role": "MEMBER"})
    assert again.status_code == 409


def test_unknown_email_gets_an_invitation_with_delivery_status(tmp_path, monkeypatch):
    owner = user_client(app, "Owner B")
    enroll_totp_and_reauth(owner)
    project_id = new_project(owner, tmp_path)
    monkeypatch.setenv("ST_MAIL_OUTBOX", str(tmp_path / "mail"))
    invited = owner.post(f"/api/v1/projects/{project_id}/members",
                         json={"email": "nobody.yet@example.test", "role": "VIEWER"})
    body = invited.json()
    assert invited.status_code == 201 and body["result"] == "INVITED" and body["delivery"] == "OUTBOX"
    assert body["link"].endswith(body["token"])
    resent = owner.post(f"/api/v1/projects/{project_id}/invitations/{body['invitation_id']}/resend")
    assert resent.status_code == 201 and resent.json()["token"] != body["token"]


def test_mail_failure_never_breaks_an_invitation(tmp_path, monkeypatch):
    owner = user_client(app, "Owner C")
    enroll_totp_and_reauth(owner)
    project_id = new_project(owner, tmp_path)

    def broken(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(mailer, "_send", broken)
    invited = owner.post(f"/api/v1/projects/{project_id}/invitations",
                         json={"email": "mailfail@example.test", "role": "MEMBER"})
    assert invited.status_code == 201 and invited.json()["delivery"] == "FAILED"


def test_mfa_confirm_survives_a_mail_failure_and_reenrol_needs_reauth(monkeypatch):
    user = user_client(app, "Mfa Person")
    monkeypatch.setattr(mailer, "_send", lambda *a, **k: (_ for _ in ()).throw(ValueError("bad header")))
    secret = user.post("/api/v1/auth/totp/enroll").json()["secret"]
    confirmed = user.post("/api/v1/auth/totp/confirm", json={"code": totp_code(secret)})
    assert confirmed.status_code == 200 and confirmed.json()["notification"] == "FAILED"
    # Sign-in counted as a re-auth only within the window; simulate an old session by forcing a stale re-auth.
    from src.st_app.database import SessionLocal
    from src.st_app.identity_models import AuthSession

    with SessionLocal() as db:
        for row in db.query(AuthSession).filter(AuthSession.user_id == user.user_id):
            row.reauthenticated_at = None
        db.commit()
    assert user.post("/api/v1/auth/totp/enroll").status_code == 403
    reauth = user.post("/api/v1/auth/reauthenticate", json={"password": TEST_PASSWORD, "totp": totp_code(secret)})
    assert reauth.status_code == 200
    assert user.post("/api/v1/auth/totp/enroll").status_code == 200


def test_existing_account_registering_with_invitation_is_told_to_sign_in(tmp_path):
    owner = user_client(app, "Owner D")
    enroll_totp_and_reauth(owner)
    project_id = new_project(owner, tmp_path)
    email = "already.here@example.test"
    provision_user("Already Here", email=email)
    # The membership route adds them directly; the raw invitation route still issues a token.
    token = owner.post(f"/api/v1/projects/{project_id}/invitations",
                       json={"email": email, "role": "MEMBER"}).json()["token"]
    from fastapi.testclient import TestClient

    response = TestClient(app).post("/api/v1/auth/register", json={
        "invitation_token": token, "email": email, "display_name": "x", "password": TEST_PASSWORD})
    assert response.status_code == 409 and "sign in" in response.text


def test_clone_into_an_existing_non_repository_folder_is_a_clear_409(tmp_path, monkeypatch):
    from src.st_app import main

    monkeypatch.setenv("ST_REPOSITORY_ROOT", str(tmp_path))
    url = "https://github.com/example/demo"
    import hashlib

    slug = f"example-demo-{hashlib.sha256(url.encode()).hexdigest()[:12]}"
    (tmp_path / slug).mkdir()
    with pytest.raises(main.HTTPException) as caught:
        main._clone_public_repository(url)
    assert caught.value.status_code == 409


@pytest.mark.parametrize("role,allowed,denied", [
    ("OWNER", {"fileClaim", "manageTeam", "transferOwnership"}, set()),
    ("ADMIN", {"fileClaim", "manageTeam", "approveSnapshot"}, {"transferOwnership", "inviteAdmin"}),
    ("MEMBER", {"createTask", "giveFeedback"}, {"fileClaim", "manageTeam", "approveSnapshot"}),
    ("VIEWER", {"giveFeedback", "viewUsage"}, {"createTask", "fileClaim", "review"}),
])
def test_role_contract(role, allowed, denied):
    assert allowed <= CAPABILITIES[role] and not (denied & CAPABILITIES[role])


def test_me_sends_capabilities_and_navigation(tmp_path):
    owner = user_client(app, "Owner E")
    enroll_totp_and_reauth(owner)
    project_id = new_project(owner, tmp_path)
    viewer = invite_and_join(owner, project_id, "VIEWER", "Viewer E")
    entry = next(p for p in viewer.get("/api/v1/me").json()["projects"] if p["project_id"] == project_id)
    assert "createTask" not in entry["capabilities"] and "insurance" not in entry["navigation"]
