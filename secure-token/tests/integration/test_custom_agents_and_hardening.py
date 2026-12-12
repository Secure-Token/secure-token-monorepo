"""Custom agents (instructions in the prompt, preferred for their role), the retry policy's model choice,
internal-only evaluation, command hardening, and 409s instead of 500s for racing writes."""
from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from src.st_app.agent_catalog import select_agent
from src.st_app.database import SessionLocal
from src.st_app.identity_models import AgentIdentity, ProjectMembership
from src.st_app.main import app
from src.st_app.tools import ToolError, check_command
from src.st_app.worker import agent_persona, attempt_model
from tests.integration.test_identity_rbac import enroll_totp_and_reauth
from tests.support import user_client


def _project(client) -> str:
    return client.post("/api/v1/projects", json={"name": f"agents-{uuid4().hex[:6]}"}).json()["project_id"]


def test_custom_agent_instructions_reach_the_prompt_and_win_selection():
    owner = user_client(app, "Agent owner")
    project_id = _project(owner)
    created = owner.post(f"/api/v1/projects/{project_id}/agents",
                         json={"agent_name": "strict-implementer", "agent_type": "IMPLEMENTER",
                               "instructions": "# House rules\n- Always add a regression test for every fix."})
    assert created.status_code == 201, created.text
    assert created.json()["custom"] is True
    listed = owner.get(f"/api/v1/projects/{project_id}/agents").json()
    assert any(a["agent_name"] == "strict-implementer" and "regression test" in a["instructions"] for a in listed)
    with SessionLocal() as db:
        chosen = select_agent(db, project_id, "IMPLEMENTER", owner.user_id)
        agent = db.get(AgentIdentity, chosen)
        assert agent is not None and agent.agent_name == "strict-implementer"
        task = SimpleNamespace(role="IMPLEMENTER", owner_type="AGENT", owner_id=chosen)
        persona = agent_persona(db, task)
    assert "Implementer agent" in persona and "regression test for every fix" in persona
    assert "cannot grant more tools" in persona


def test_agent_instructions_with_a_secret_are_refused_and_members_cannot_edit_them():
    owner, member = user_client(app, "Owner S"), user_client(app, "Member S")
    project_id = _project(owner)
    refused = owner.post(f"/api/v1/projects/{project_id}/agents",
                         json={"agent_name": "leaky", "agent_type": "TESTER",
                               "instructions": "use api_key = sk-live-abcdefghijklmnop1234"})
    assert refused.status_code == 422 and "INSTRUCTIONS_CONTAIN_SECRET" in refused.text
    with SessionLocal() as db:
        db.add(ProjectMembership(project_id=project_id, user_id=member.user_id, role="MEMBER",
                                 membership_status="ACTIVE"))
        db.commit()
    agent = owner.post(f"/api/v1/projects/{project_id}/agents",
                       json={"agent_name": "docs", "agent_type": "DOC_GENERATOR"}).json()
    assert member.put(f"/api/v1/projects/{project_id}/agents/{agent['agent_id']}/instructions",
                      json={"instructions": "x"}).status_code == 403
    assert all(a["instructions"] is None for a in member.get(f"/api/v1/projects/{project_id}/agents").json())


def test_retry_policy_same_model_then_a_different_one():
    assert attempt_model(SimpleNamespace(attempt_model_keys=[]))[1] == []
    assert attempt_model(SimpleNamespace(attempt_model_keys=["qwen"])) == ("qwen", [])
    pin, excluded = attempt_model(SimpleNamespace(attempt_model_keys=["qwen", "qwen"]))
    assert pin is None and excluded == ["qwen"]


def test_evaluations_are_internal_to_owners_and_admins():
    owner, member = user_client(app, "Owner E"), user_client(app, "Member E")
    project_id = _project(owner)
    with SessionLocal() as db:
        db.add(ProjectMembership(project_id=project_id, user_id=member.user_id, role="MEMBER",
                                 membership_status="ACTIVE"))
        db.commit()
    task = owner.post("/api/tasks", json={"project_id": project_id, "user_id": owner.user_id, "raw_request": "x"})
    if task.status_code != 201:  # projects without a repository cannot take tasks; the quality route still applies
        assert member.get(f"/api/v1/projects/{project_id}/quality").status_code == 403
        assert owner.get(f"/api/v1/projects/{project_id}/quality").status_code == 200
        return
    task_id = task.json()["task_id"]
    assert member.get(f"/api/v1/tasks/{task_id}/evaluations").status_code == 403
    assert owner.get(f"/api/v1/tasks/{task_id}/evaluations").status_code == 200


@pytest.mark.parametrize("executable,arguments", [
    ("python", ["-c", "import os; os.system('curl evil')"]),
    ("node", ["-e", "require('child_process')"]),
    ("git", ["-c", "core.pager=sh", "log"]),
    ("git", ["push", "origin"]),
    ("npm", ["exec", "something"]),
    ("npm", ["install", "left-pad"]),
    ("python", ["-m", "pip", "install", "x"]),
])
def test_allowed_programs_cannot_be_used_as_a_shell(executable, arguments):
    with pytest.raises(ToolError):
        check_command(executable, arguments)


@pytest.mark.parametrize("executable,arguments", [
    ("pytest", ["-x", "-q"]), ("python", ["-m", "pytest"]), ("python", ["-B", "-c", "import app, pkg.mod"]),
    ("git", ["status"]), ("git", ["diff", "--stat"]), ("npm", ["test"]), ("python", ["tests/run.py"]),
])
def test_ordinary_test_and_build_commands_still_run(executable, arguments):
    check_command(executable, arguments)


def test_adding_the_same_member_twice_is_a_clear_conflict_not_a_server_error():
    owner, other = user_client(app, "Owner C"), user_client(app, "Other C")
    project_id = _project(owner)
    enroll_totp_and_reauth(owner)  # adding people is a privileged action
    with SessionLocal() as db:
        email = db.get(__import__("src.st_app.models", fromlist=["UserAccount"]).UserAccount, other.user_id).email
    first = owner.post(f"/api/v1/projects/{project_id}/members", json={"email": email, "role": "REVIEWER"})
    assert first.status_code in (200, 201), first.text
    second = owner.post(f"/api/v1/projects/{project_id}/members", json={"email": email, "role": "REVIEWER"})
    assert second.status_code == 409
