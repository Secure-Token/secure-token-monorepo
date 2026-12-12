"""Spec 02 acceptance: authentication, sessions, invitations, project RBAC, IDOR, agent grants."""
from __future__ import annotations

import threading
from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from src.st_app.crypto_primitives import totp_code, utcnow
from src.st_app.database import SessionLocal
from src.st_app.identity import IdentityError, authorize_agent_tool
from src.st_app.identity_models import AuthSession, ProjectMembership, SecurityEvent
from src.st_app.main import app
from src.st_app.models import UserAccount
from tests.support import (
    TEST_PASSWORD,
    SessionClient,
    login,
    provision_user,
    user_client,
)

anon = TestClient(app)


def enroll_totp_and_reauth(client: SessionClient) -> str:
    secret = client.post("/api/v1/auth/totp/enroll").json()["secret"]
    assert client.post("/api/v1/auth/totp/confirm", json={"code": totp_code(secret)}).status_code == 200
    reauth = client.post("/api/v1/auth/reauthenticate", json={"password": TEST_PASSWORD, "totp": totp_code(secret)})
    assert reauth.status_code == 200, reauth.text
    return secret


def new_project(client: SessionClient, tmp_path, name="Team project") -> str:
    tmp_path.mkdir(parents=True, exist_ok=True)
    response = client.post("/api/v1/projects", json={"name": name, "repository_path": str(tmp_path)})
    assert response.status_code == 201, response.text
    return response.json()["project_id"]


def invite_and_join(owner: SessionClient, project_id: str, role: str, display_name: str) -> SessionClient:
    email = f"{display_name.lower().replace(' ', '.')}.{uuid4().hex[:10]}@example.test"
    invitation = owner.post(f"/api/v1/projects/{project_id}/invitations", json={"email": email, "role": role})
    assert invitation.status_code == 201, invitation.text
    token = invitation.json()["token"]
    registered = anon.post("/api/v1/auth/register", json={
        "invitation_token": token, "email": email, "display_name": display_name, "password": TEST_PASSWORD})
    assert registered.status_code == 201, registered.text
    session_token, csrf = login(app, email)
    member = SessionClient(app, session_token, csrf, registered.json()["user_id"])
    accepted = member.post("/api/v1/auth/invitations/accept", json={"token": token})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["role"] == role
    return member


@pytest.fixture
def team(tmp_path):
    owner = user_client(app, "Owner")
    enroll_totp_and_reauth(owner)
    project_id = new_project(owner, tmp_path)
    admin = invite_and_join(owner, project_id, "ADMIN", "Admin Person")
    member = invite_and_join(owner, project_id, "MEMBER", "Member Person")
    viewer = invite_and_join(owner, project_id, "VIEWER", "Viewer Person")
    return {"owner": owner, "admin": admin, "member": member, "viewer": viewer, "project_id": project_id}


def membership_id(project_id: str, user_id: str) -> str:
    with SessionLocal() as db:
        return db.scalar(select(ProjectMembership.membership_id).where(
            ProjectMembership.project_id == project_id, ProjectMembership.user_id == user_id))


# ------------------------------------------------------------------ authentication
def test_anonymous_requests_are_denied_except_health_and_login():
    assert anon.get("/api/health").status_code == 200
    for method, path in [("get", "/api/projects"), ("get", "/api/tasks"), ("get", "/api/v1/me"),
                         ("post", "/api/tasks"), ("get", "/api/tools/registry"),
                         ("get", "/api/tasks/00000000-0000-0000-0000-000000000000/snapshots")]:
        assert getattr(anon, method)(path).status_code == 401, path


def test_public_signup_route_is_retired():
    client = user_client(app, "Signup Probe")
    assert client.post("/api/users", params={"display_name": "x"}).status_code == 410


def test_login_failures_are_generic_and_rate_limited():
    _, email = provision_user("Rate Limited")
    unknown = anon.post("/api/v1/auth/login", json={"email": "nobody@example.test", "password": "x" * 12})
    wrong = anon.post("/api/v1/auth/login", json={"email": email, "password": "wrong password!!"})
    assert unknown.status_code == wrong.status_code == 401
    assert unknown.json()["code"] == wrong.json()["code"] == "INVALID_CREDENTIALS"
    for _ in range(4):
        anon.post("/api/v1/auth/login", json={"email": email, "password": "wrong password!!"})
    locked = anon.post("/api/v1/auth/login", json={"email": email, "password": TEST_PASSWORD})
    assert locked.status_code == 429  # 5 failures in 15 minutes locks even the right password


def test_email_is_normalized_and_password_policy_enforced():
    _, email = provision_user("Normalized")
    assert anon.post("/api/v1/auth/login", json={"email": f"  {email.upper()} ", "password": TEST_PASSWORD}).status_code == 200
    with pytest.raises(IdentityError) as short:
        provision_user("Short", password="short")
    assert short.value.code == "PASSWORD_TOO_SHORT"
    with pytest.raises(IdentityError) as common:
        provision_user("Common", password="password1234")
    assert common.value.code == "PASSWORD_TOO_COMMON"


def test_session_cookie_is_httponly_and_token_is_stored_hashed():
    _, email = provision_user("Cookie")
    response = anon.post("/api/v1/auth/login", json={"email": email, "password": TEST_PASSWORD})
    cookie_header = ";".join(response.headers.get_list("set-cookie"))
    assert "st_session=" in cookie_header and "HttpOnly" in cookie_header and "SameSite=lax" in cookie_header
    raw = response.cookies["st_session"]
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(AuthSession).where(AuthSession.token_hash == raw)) == 0


def test_csrf_and_origin_are_required_for_mutations(tmp_path):
    client = user_client(app, "Csrf")
    no_csrf = client.post("/api/v1/projects", json={"name": "x"}, headers={"x-csrf-token": "forged"})
    assert no_csrf.status_code == 403 and "CSRF" in no_csrf.text
    bad_origin = client.post("/api/v1/projects", json={"name": "x"}, headers={"origin": "https://evil.example"})
    assert bad_origin.status_code == 403 and "ORIGIN" in bad_origin.text
    assert client.get("/api/v1/me").status_code == 200  # safe methods need no CSRF token


def test_logout_idle_expiry_and_suspension_take_effect_on_next_request():
    for scenario in ("logout", "idle", "absolute", "suspended"):
        client = user_client(app, f"Expiry {scenario}")
        assert client.get("/api/v1/me").status_code == 200
        with SessionLocal() as db:
            session = db.scalar(select(AuthSession).where(AuthSession.user_id == client.user_id))
            if scenario == "idle":
                session.idle_expires_at = utcnow() - timedelta(seconds=1)
            elif scenario == "absolute":
                session.absolute_expires_at = utcnow() - timedelta(seconds=1)
            elif scenario == "suspended":
                db.get(UserAccount, client.user_id).account_status = "SUSPENDED"
            db.commit()
        if scenario == "logout":
            assert client.post("/api/v1/auth/logout").status_code == 200
        assert client.get("/api/v1/me").status_code == 401, scenario


def test_totp_is_required_at_login_once_enrolled():
    user_id, email = provision_user("Totp User")
    token, csrf = login(app, email)
    client = SessionClient(app, token, csrf, user_id)
    secret = enroll_totp_and_reauth(client)
    missing = anon.post("/api/v1/auth/login", json={"email": email, "password": TEST_PASSWORD})
    assert missing.status_code == 401 and missing.json()["code"] == "MFA_REQUIRED"
    wrong = anon.post("/api/v1/auth/login", json={"email": email, "password": TEST_PASSWORD, "totp": "000000"})
    assert wrong.status_code == 401
    ok = anon.post("/api/v1/auth/login", json={"email": email, "password": TEST_PASSWORD, "totp": totp_code(secret)})
    assert ok.status_code == 200


def test_password_change_rotates_and_revokes_other_sessions():
    user_id, email = provision_user("Rotator")
    first = SessionClient(app, *login(app, email), user_id)
    second = SessionClient(app, *login(app, email), user_id)
    changed = second.post("/api/v1/auth/password/change", json={
        "current_password": TEST_PASSWORD, "new_password": "a brand new passphrase"})
    assert changed.status_code == 200
    assert first.get("/api/v1/me").status_code == 401
    assert second.get("/api/v1/me").status_code == 401  # the old cookie of the rotating session too
    assert anon.post("/api/v1/auth/login", json={"email": email, "password": "a brand new passphrase"}).status_code == 200


# ------------------------------------------------------------------ invitations
def test_invitations_are_email_bound_single_use_and_privileged(tmp_path):
    owner = user_client(app, "Inviter")
    project_id = new_project(owner, tmp_path)
    no_mfa = owner.post(f"/api/v1/projects/{project_id}/invitations", json={"email": "a@example.test", "role": "MEMBER"})
    assert no_mfa.status_code == 403 and no_mfa.json()["code"] == "MFA_ENROLLMENT_REQUIRED"
    enroll_totp_and_reauth(owner)
    owner_role = owner.post(f"/api/v1/projects/{project_id}/invitations", json={"email": "o@example.test", "role": "OWNER"})
    assert owner_role.status_code == 422
    invitation = owner.post(f"/api/v1/projects/{project_id}/invitations",
                            json={"email": "Bound@Example.test", "role": "MEMBER"}).json()
    token = invitation["token"]
    wrong_email = anon.post("/api/v1/auth/register", json={
        "invitation_token": token, "email": "other@example.test", "display_name": "x", "password": TEST_PASSWORD})
    assert wrong_email.status_code == 404
    no_invite = anon.post("/api/v1/auth/register", json={
        "invitation_token": "not-a-real-token-value", "email": "bound@example.test", "display_name": "x",
        "password": TEST_PASSWORD})
    assert no_invite.status_code == 404
    assert anon.post("/api/v1/auth/register", json={
        "invitation_token": token, "email": "bound@example.test", "display_name": "Bound", "password": TEST_PASSWORD,
    }).status_code == 201
    invitee = SessionClient(app, *login(app, "bound@example.test"))
    assert invitee.post("/api/v1/auth/invitations/accept", json={"token": token}).status_code == 200
    assert invitee.post("/api/v1/auth/invitations/accept", json={"token": token}).status_code == 404  # single use


def test_expired_and_revoked_invitations_cannot_be_used(tmp_path):
    owner = user_client(app, "Expirer")
    enroll_totp_and_reauth(owner)
    project_id = new_project(owner, tmp_path)
    user_id, email = provision_user("Late Joiner")
    late = SessionClient(app, *login(app, email), user_id)
    expired = owner.post(f"/api/v1/projects/{project_id}/invitations", json={"email": email, "role": "VIEWER"}).json()
    from src.st_app.identity_models import ProjectInvitation

    with SessionLocal() as db:
        db.get(ProjectInvitation, expired["invitation_id"]).expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    assert late.post("/api/v1/auth/invitations/accept", json={"token": expired["token"]}).status_code == 404
    revoked = owner.post(f"/api/v1/projects/{project_id}/invitations", json={"email": email, "role": "VIEWER"}).json()
    assert owner.post(f"/api/v1/projects/{project_id}/invitations/{revoked['invitation_id']}/revoke").status_code == 200
    assert late.post("/api/v1/auth/invitations/accept", json={"token": revoked["token"]}).status_code == 404


def test_concurrent_invitation_acceptance_is_single_use(tmp_path):
    owner = user_client(app, "Racer Owner")
    enroll_totp_and_reauth(owner)
    project_id = new_project(owner, tmp_path)
    user_id, email = provision_user("Racer")
    invitation = owner.post(f"/api/v1/projects/{project_id}/invitations", json={"email": email, "role": "MEMBER"}).json()
    clients = [SessionClient(app, *login(app, email), user_id) for _ in range(4)]
    results: list[int] = []
    threads = [threading.Thread(target=lambda c=c: results.append(
        c.post("/api/v1/auth/invitations/accept", json={"token": invitation["token"]}).status_code)) for c in clients]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results).count(200) == 1


# ------------------------------------------------------------------ role matrix
def test_viewer_reads_but_cannot_mutate_execute_or_approve(team, tmp_path):
    viewer, owner, project_id = team["viewer"], team["owner"], team["project_id"]
    dashboard = viewer.get(f"/api/v1/projects/{project_id}/dashboard").json()
    assert dashboard["role"] == "VIEWER" and dashboard["mutations_allowed"] is False
    assert dashboard["dashboard_route"].endswith("/read") and "members" not in dashboard
    created = viewer.post("/api/tasks", json={"project_id": project_id, "user_id": viewer.user_id,
                                              "raw_request": "viewer write"})
    assert created.status_code == 403
    task = owner.post("/api/tasks", json={"project_id": project_id, "user_id": owner.user_id,
                                          "raw_request": "Owner task"})
    assert task.status_code == 201, task.text
    assert viewer.get(f"/api/tasks/{task.json()['task_id']}/snapshots").status_code == 200
    assert viewer.post(f"/api/tasks/{task.json()['task_id']}/snapshot", json={}).status_code == 403
    assert viewer.get(f"/api/v1/projects/{project_id}/members").status_code == 403


def test_member_creates_and_works_own_task_but_not_others(team):
    owner, member, admin, project_id = team["owner"], team["member"], team["admin"], team["project_id"]
    mine = member.post("/api/tasks", json={"project_id": project_id, "user_id": member.user_id,
                                           "raw_request": "Fix the login timeout bug"})
    assert mine.status_code == 201, mine.text
    theirs = owner.post("/api/tasks", json={"project_id": project_id, "user_id": owner.user_id,
                                            "raw_request": "Owner task"}).json()
    assert member.post(f"/api/tasks/{mine.json()['task_id']}/snapshot", json={}).status_code != 403
    assert member.post(f"/api/tasks/{theirs['task_id']}/snapshot",
                       json={}).status_code == 403  # a MEMBER only works their own tasks
    admin_task = admin.post("/api/tasks", json={"project_id": project_id, "user_id": admin.user_id,
                                                "raw_request": "Admin task"})
    assert admin_task.status_code == 201, admin_task.text


def test_member_cannot_administer_and_sees_limited_member_list(team):
    member, project_id = team["member"], team["project_id"]
    members = member.get(f"/api/v1/projects/{project_id}/members").json()
    assert all(set(item) == {"display_name", "role"} for item in members)
    assert member.post(f"/api/v1/projects/{project_id}/invitations",
                       json={"email": "x@example.test", "role": "VIEWER"}).status_code == 403
    target = membership_id(project_id, team["viewer"].user_id)
    assert member.patch(f"/api/v1/projects/{project_id}/members/{target}",
                        json={"role": "ADMIN", "row_version": 1}).status_code == 403
    assert member.post(f"/api/v1/projects/{project_id}/agent-grants", json={"agent_id": "x"}).status_code == 403


def test_admin_cannot_touch_owner_or_grant_admin(team):
    admin, owner, project_id = team["admin"], team["owner"], team["project_id"]
    enroll_totp_and_reauth(admin)
    owner_membership = membership_id(project_id, owner.user_id)
    assert admin.delete(f"/api/v1/projects/{project_id}/members/{owner_membership}").json()["code"] == "OWNER_PROTECTED"
    assert admin.patch(f"/api/v1/projects/{project_id}/members/{owner_membership}",
                       json={"role": "MEMBER", "row_version": 1}).status_code == 403
    assert admin.post(f"/api/v1/projects/{project_id}/ownership-transfer",
                      json={"membership_id": membership_id(project_id, admin.user_id)}).status_code == 403
    assert admin.post(f"/api/v1/projects/{project_id}/invitations",
                      json={"email": "new.admin@example.test", "role": "ADMIN"}).json()["code"] == "ADMIN_CANNOT_GRANT_ADMIN"


def test_role_change_applies_on_next_request_and_removal_denies(team):
    owner, member, project_id = team["owner"], team["member"], team["project_id"]
    target = membership_id(project_id, member.user_id)
    assert owner.patch(f"/api/v1/projects/{project_id}/members/{target}",
                       json={"role": "VIEWER", "row_version": 99}).json()["code"] == "STALE_ROW_VERSION"
    assert owner.patch(f"/api/v1/projects/{project_id}/members/{target}",
                       json={"role": "VIEWER", "row_version": 1}).status_code == 200
    assert member.get(f"/api/v1/projects/{project_id}/dashboard").json()["role"] == "VIEWER"  # no re-login
    assert owner.delete(f"/api/v1/projects/{project_id}/members/{target}").status_code == 200
    assert member.get(f"/api/v1/projects/{project_id}/dashboard").status_code == 404
    with SessionLocal() as db:  # audit history survives removal
        assert db.scalar(select(func.count()).select_from(SecurityEvent).where(
            SecurityEvent.project_id == project_id, SecurityEvent.target_id == target)) >= 2


def test_ownership_transfer_keeps_exactly_one_owner_under_concurrency(team):
    owner, admin, member, project_id = team["owner"], team["admin"], team["member"], team["project_id"]
    targets = [membership_id(project_id, admin.user_id), membership_id(project_id, member.user_id)]
    results: list[int] = []
    threads = [threading.Thread(target=lambda t=t: results.append(owner.post(
        f"/api/v1/projects/{project_id}/ownership-transfer", json={"membership_id": t}).status_code)) for t in targets]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(200) == 1
    with SessionLocal() as db:
        owners = db.scalar(select(func.count()).select_from(ProjectMembership).where(
            ProjectMembership.project_id == project_id, ProjectMembership.role == "OWNER",
            ProjectMembership.membership_status == "ACTIVE"))
    assert owners == 1


def test_last_owner_cannot_be_removed_or_demoted(team):
    owner, project_id = team["owner"], team["project_id"]
    mine = membership_id(project_id, owner.user_id)
    assert owner.delete(f"/api/v1/projects/{project_id}/members/{mine}").status_code == 403
    assert owner.patch(f"/api/v1/projects/{project_id}/members/{mine}",
                       json={"role": "ADMIN", "row_version": 1}).status_code == 403


# ------------------------------------------------------------------ isolation
def test_cross_project_ids_and_lists_never_leak(team, tmp_path):
    owner, project_a = team["owner"], team["project_id"]
    task = owner.post("/api/tasks", json={"project_id": project_a, "user_id": owner.user_id,
                                          "raw_request": "Secret A task"}).json()
    outsider = user_client(app, "Outsider")
    project_b = new_project(outsider, tmp_path / "b", "Project B")
    assert outsider.get(f"/api/tasks/{task['task_id']}/snapshots").status_code == 404
    assert outsider.get(f"/api/v1/projects/{project_a}/dashboard").status_code == 404
    assert outsider.post("/api/tasks", json={"project_id": project_a, "user_id": outsider.user_id,
                                             "raw_request": "inject"}).status_code == 404
    assert {p["project_id"] for p in outsider.get("/api/projects").json()} == {project_b}
    assert all(t["project_id"] == project_b for t in outsider.get("/api/tasks").json())
    # A body that mixes a reachable project with another project's task is rejected without disclosure.
    assert outsider.post("/api/tools/execute", json={"task_id": task["task_id"], "user_id": outsider.user_id,
                                                     "tool_name": "read_file", "arguments": {"path": "x"}}).status_code == 404


def test_forged_actor_ids_are_rejected(team):
    member, owner, project_id = team["member"], team["owner"], team["project_id"]
    forged = member.post("/api/tasks", json={"project_id": project_id, "user_id": owner.user_id,
                                             "raw_request": "pretend to be owner"})
    assert forged.status_code == 403 and "ACTOR_MISMATCH" in forged.text


# ------------------------------------------------------------------ agents
def test_agent_grants_are_scoped_revocable_and_expire(team):
    owner, member, project_id = team["owner"], team["member"], team["project_id"]
    task = owner.post("/api/tasks", json={"project_id": project_id, "user_id": owner.user_id,
                                          "raw_request": "Agent task"}).json()
    reviewer = owner.post(f"/api/v1/projects/{project_id}/agents",
                          json={"agent_name": "rev", "agent_type": "REVIEWER"}).json()
    bad = owner.post(f"/api/v1/projects/{project_id}/agent-grants",
                     json={"agent_id": reviewer["agent_id"], "allowed_tools": ["modify_file"]})
    assert bad.json()["code"] == "MUTATION_REQUIRES_IMPLEMENTER"
    grant = owner.post(f"/api/v1/projects/{project_id}/agent-grants",
                       json={"agent_id": reviewer["agent_id"], "task_id": task["task_id"]}).json()
    assert grant["allowed_tools"] == ["read_file", "list_directory", "search_code", "inspect_diff"]
    with SessionLocal() as db:
        assert authorize_agent_tool(db, grant["grant_id"], project_id, task["task_id"], "read_file")
        for tool, task_id, code in [("modify_file", task["task_id"], "AGENT_TOOL_NOT_GRANTED"),
                                    ("read_file", "another-task", "AGENT_TASK_SCOPE")]:
            with pytest.raises(IdentityError) as denied:
                authorize_agent_tool(db, grant["grant_id"], project_id, task_id, tool)
            assert denied.value.code == code
    assert owner.post(f"/api/v1/projects/{project_id}/agent-grants/{grant['grant_id']}/revoke").status_code == 200
    with SessionLocal() as db, pytest.raises(IdentityError) as revoked:
        authorize_agent_tool(db, grant["grant_id"], project_id, task["task_id"], "read_file")
    assert revoked.value.code == "AGENT_GRANT_REVOKED"
    assert member.get(f"/api/v1/projects/{project_id}/agent-grants").status_code == 403


def test_agent_from_another_project_cannot_be_granted(team, tmp_path):
    other_owner = user_client(app, "Other owner")
    enroll_totp_and_reauth(other_owner)
    other_project = new_project(other_owner, tmp_path / "other", "Other")
    foreign_agent = other_owner.post(f"/api/v1/projects/{other_project}/agents",
                                     json={"agent_name": "x", "agent_type": "TESTER"}).json()
    response = team["owner"].post(f"/api/v1/projects/{team['project_id']}/agent-grants",
                                  json={"agent_id": foreign_agent["agent_id"]})
    assert response.status_code == 404


def test_security_events_never_store_raw_tokens(team):
    with SessionLocal() as db:
        events = db.scalars(select(SecurityEvent).where(SecurityEvent.project_id == team["project_id"])).all()
        assert events
        for event in events:
            assert "token" not in str(event.metadata_json).lower()
