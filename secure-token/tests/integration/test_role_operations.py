"""Escalation chain (VIEWER/MEMBER/REVIEWER -> ADMIN -> OWNER), budgets, archive, exports, review comments."""
from __future__ import annotations

from uuid import uuid4

import pytest

from src.st_app import mailer
from src.st_app.database import SessionLocal
from src.st_app.identity_models import ProjectMembership
from src.st_app.main import app
from src.st_app.models import Project
from src.st_app.role_ops import RoleOpsError, check_budget
from tests.support import user_client


@pytest.fixture
def team(monkeypatch):
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(mailer, "send", lambda to, subject, text: sent.append((to, subject)))
    owner = user_client(app, "Esc Owner")
    project_id = owner.post("/api/v1/projects", json={"name": f"esc-{uuid4().hex[:6]}"}).json()["project_id"]
    people = {"OWNER": owner}
    with SessionLocal() as db:
        for role in ("ADMIN", "REVIEWER", "MEMBER", "VIEWER"):
            client = user_client(app, f"Esc {role.title()}")
            db.add(ProjectMembership(project_id=project_id, user_id=client.user_id, role=role,
                                     membership_status="ACTIVE"))
            people[role] = client
        db.commit()
    return {"project_id": project_id, "sent": sent, **people}


def _raise(client, project_id, **extra):
    body = {"kind": "REPORT", "subject": "Agent deleted my config", "body": "Task broke the build config.", **extra}
    return client.post(f"/api/v1/projects/{project_id}/escalations", json=body)


def _act(client, project_id, escalation_id, action, note=None):
    return client.post(f"/api/v1/projects/{project_id}/escalations/{escalation_id}/actions",
                       json={"action": action, "note": note})


@pytest.mark.parametrize("role", ["VIEWER", "MEMBER", "REVIEWER"])
def test_lower_roles_raise_to_admins_who_resolve(team, role):
    pid = team["project_id"]
    created = _raise(team[role], pid)
    assert created.status_code == 201, created.text
    esc = created.json()
    assert esc["tier"] == "ADMIN" and esc["state"] == "OPEN" and esc["raised_by_role"] == role
    assert any("New report" in subject for _, subject in team["sent"])  # admins were notified
    # The raiser and other low roles cannot handle it; the admin can.
    assert _act(team[role], pid, esc["escalation_id"], "RESOLVE").status_code == 403
    assert _act(team["ADMIN"], pid, esc["escalation_id"], "ACKNOWLEDGE").json()["state"] == "ACKNOWLEDGED"
    done = _act(team["ADMIN"], pid, esc["escalation_id"], "RESOLVE", "Restored the file")
    assert done.status_code == 200 and done.json()["state"] == "RESOLVED"
    assert _act(team["ADMIN"], pid, esc["escalation_id"], "REJECT", "late").status_code == 409


def test_admin_raises_to_owner_and_can_forward_member_items(team):
    pid = team["project_id"]
    own = _raise(team["ADMIN"], pid).json()
    assert own["tier"] == "OWNER"
    assert _act(team["ADMIN"], pid, own["escalation_id"], "RESOLVE").status_code == 403  # not their own
    member_item = _raise(team["MEMBER"], pid, kind="APPEAL", target_type="review_decision", target_id="rd-1").json()
    forwarded = _act(team["ADMIN"], pid, member_item["escalation_id"], "ESCALATE", "needs owner call")
    assert forwarded.json()["tier"] == "OWNER" and forwarded.json()["state"] == "OPEN"
    assert _act(team["ADMIN"], pid, member_item["escalation_id"], "RESOLVE").status_code == 403  # now owner's
    assert _act(team["OWNER"], pid, member_item["escalation_id"], "RESOLVE", "upheld").json()["state"] == "RESOLVED"
    history = team["MEMBER"].get(f"/api/v1/projects/{pid}/escalations/{member_item['escalation_id']}").json()
    assert [e["action"] for e in history["events"]] == ["RAISE", "ESCALATE", "RESOLVE"]


def test_owner_cannot_raise_and_appeals_need_a_target(team):
    pid = team["project_id"]
    assert _raise(team["OWNER"], pid).status_code == 400
    assert _raise(team["MEMBER"], pid, kind="APPEAL").status_code == 422


def test_visibility_follows_the_chain(team):
    pid = team["project_id"]
    _raise(team["VIEWER"], pid)
    _raise(team["MEMBER"], pid)
    _raise(team["ADMIN"], pid)
    seen = {role: len(team[role].get(f"/api/v1/projects/{pid}/escalations").json())
            for role in ("VIEWER", "MEMBER", "ADMIN", "OWNER")}
    assert seen == {"VIEWER": 1, "MEMBER": 1, "ADMIN": 3, "OWNER": 3}
    outsider = user_client(app, "Outsider")
    assert outsider.get(f"/api/v1/projects/{pid}/escalations").status_code == 404


def test_access_request_grants_the_role_and_admin_needs_the_owner(team):
    pid = team["project_id"]
    up = _raise(team["VIEWER"], pid, kind="ACCESS_REQUEST", requested_role="MEMBER").json()
    _act(team["ADMIN"], pid, up["escalation_id"], "RESOLVE", "welcome")
    with SessionLocal() as db:
        role = db.query(ProjectMembership).filter_by(project_id=pid, user_id=team["VIEWER"].user_id).one().role
    assert role == "MEMBER"
    admin_req = _raise(team["MEMBER"], pid, kind="ACCESS_REQUEST", requested_role="ADMIN").json()
    assert _act(team["ADMIN"], pid, admin_req["escalation_id"], "RESOLVE").status_code == 403
    assert _act(team["OWNER"], pid, admin_req["escalation_id"], "RESOLVE").status_code == 200


def test_withdraw_only_by_raiser(team):
    pid = team["project_id"]
    esc = _raise(team["MEMBER"], pid).json()
    assert _act(team["ADMIN"], pid, esc["escalation_id"], "WITHDRAW").status_code == 403
    assert _act(team["MEMBER"], pid, esc["escalation_id"], "WITHDRAW").json()["state"] == "WITHDRAWN"


def test_budget_alert_then_hard_stop(team, monkeypatch):
    pid = team["project_id"]
    assert team["MEMBER"].put(f"/api/v1/projects/{pid}/budget", json={"monthly_token_budget": 10_000}).status_code == 403
    set_ = team["ADMIN"].put(f"/api/v1/projects/{pid}/budget", json={"monthly_token_budget": 10_000, "alert_percent": 80})
    assert set_.status_code == 200 and set_.json()["monthly_token_budget"] == 10_000
    used = {"n": 8_500}
    monkeypatch.setattr("src.st_app.role_ops.central_tokens_this_month", lambda _db, _pid, now=None: used["n"])
    with SessionLocal() as db:
        check_budget(db, pid)
        db.commit()
        assert db.get(Project, pid).budget_alerted_month is not None
    alerts = [s for _, s in team["sent"] if "monthly token budget" in s]
    with SessionLocal() as db:
        check_budget(db, pid)  # alerts once per month
        db.commit()
    assert len([s for _, s in team["sent"] if "monthly token budget" in s]) == len(alerts) >= 1
    used["n"] = 10_000
    with SessionLocal() as db, pytest.raises(RoleOpsError) as stop:
        check_budget(db, pid)
    assert stop.value.code == "MONTHLY_BUDGET_EXCEEDED"


def test_archive_makes_project_read_only_until_restore(team):
    pid = team["project_id"]
    assert team["ADMIN"].post(f"/api/v1/projects/{pid}/archive").status_code == 403
    assert team["OWNER"].post(f"/api/v1/projects/{pid}/archive").status_code == 200
    blocked = team["ADMIN"].put(f"/api/v1/projects/{pid}/budget", json={"monthly_token_budget": 5000})
    assert blocked.status_code == 409 and "PROJECT_ARCHIVED" in blocked.text
    assert _raise(team["MEMBER"], pid).status_code == 201  # the escalation chain stays open
    assert team["VIEWER"].get(f"/api/v1/projects/{pid}/budget").status_code == 200  # reads still work
    assert team["OWNER"].post(f"/api/v1/projects/{pid}/restore").status_code == 200
    assert team["ADMIN"].put(f"/api/v1/projects/{pid}/budget", json={"monthly_token_budget": 5000}).status_code == 200


def test_exports_by_role(team):
    pid = team["project_id"]
    usage = team["VIEWER"].get(f"/api/v1/projects/{pid}/exports/usage.csv")
    assert usage.status_code == 200 and usage.text.startswith("started_at,task_id,stage")
    assert team["ADMIN"].get(f"/api/v1/projects/{pid}/exports/audit.csv").status_code == 403
    audit = team["OWNER"].get(f"/api/v1/projects/{pid}/exports/audit.csv")
    assert audit.status_code == 200 and "USAGE_EXPORTED" in audit.text


def test_reviewer_inline_comments_and_change_requests(team):
    pid = team["project_id"]
    task = team["MEMBER"].post("/api/tasks", json={"project_id": pid, "user_id": team["MEMBER"].user_id,
                                                   "raw_request": "Totals are wrong"})
    assert task.status_code in (200, 201), task.text
    task_id = task.json()["task_id"]
    url = f"/api/v1/tasks/{task_id}/review-comments"
    assert team["MEMBER"].post(url, json={"path": "a.py", "body": "x"}).status_code == 403
    assert team["VIEWER"].post(url, json={"path": "a.py", "body": "x"}).status_code == 403
    change = team["REVIEWER"].post(url, json={"path": "src/totals.py", "line": 12, "body": "Off by one",
                                              "verdict": "REQUEST_CHANGES"})
    assert change.status_code == 201, change.text
    team["REVIEWER"].post(url, json={"path": "README.md", "body": "ok", "verdict": "APPROVE_FILE"})
    listed = team["VIEWER"].get(url).json()
    assert listed["files_with_open_change_requests"] == ["src/totals.py"] and len(listed["comments"]) == 2
    resolved = team["MEMBER"].post(f"{url}/{change.json()['comment_id']}/resolve")  # the task owner
    assert resolved.status_code == 200 and resolved.json()["resolved_at"]
    assert team["VIEWER"].get(url).json()["files_with_open_change_requests"] == []
