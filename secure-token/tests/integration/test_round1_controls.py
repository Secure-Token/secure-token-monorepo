# ruff: noqa: F811  (the shared ctx fixture is imported, so test parameters shadow it by design)
"""Manual-test round 1: deleting custom agents, secret files, sign-out stops your work, attachments reach the spec."""
from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import select

from src.st_app import harness as h
from src.st_app.database import SessionLocal
from src.st_app.harness_models import PlanTask
from src.st_app.harness_routes import stop_user_work
from src.st_app.identity_models import AgentIdentity
from src.st_app.intent import Intent
from src.st_app.main import app
from src.st_app.spec_service import Analysis, build_prompt
from src.st_app.tools import ToolError, refuse_secret_file
from tests.integration.test_context_retrieval import ctx  # noqa: F401
from tests.support import user_client


def test_custom_agents_can_be_deleted_but_built_ins_cannot():
    owner = user_client(app, "Agent deleter")
    project_id = owner.post("/api/v1/projects", json={"name": f"del-{uuid4().hex[:6]}"}).json()["project_id"]
    custom = owner.post(f"/api/v1/projects/{project_id}/agents", json={
        "agent_name": "security bot", "agent_type": "REVIEWER", "instructions": "Check auth paths."}).json()
    plain = owner.post(f"/api/v1/projects/{project_id}/agents",
                       json={"agent_name": "plain", "agent_type": "TESTER"}).json()
    assert owner.delete(f"/api/v1/projects/{project_id}/agents/{plain['agent_id']}").status_code == 409
    gone = owner.delete(f"/api/v1/projects/{project_id}/agents/{custom['agent_id']}")
    assert gone.status_code == 200 and gone.json()["status"] == "RETIRED"
    names = [a["agent_name"] for a in owner.get(f"/api/v1/projects/{project_id}/agents").json()]
    assert "security bot" not in names
    assert owner.delete(f"/api/v1/projects/{project_id}/agents/{custom['agent_id']}").status_code == 404
    with SessionLocal() as db:  # history keeps the row
        assert db.get(AgentIdentity, custom["agent_id"]).status == "RETIRED"


@pytest.mark.parametrize("name", [".env", ".env.local", "id_rsa", "server.pem", "credentials.json", ".npmrc"])
def test_secret_files_are_never_read(tmp_path, name):
    with pytest.raises(ToolError):
        refuse_secret_file(tmp_path / name)


def test_example_env_files_stay_readable(tmp_path):
    refuse_secret_file(tmp_path / ".env.example")


def test_project_read_tool_refuses_dotenv(tmp_path):
    owner = user_client(app, "Env reader")
    (tmp_path / ".env").write_text("GROQ_API_KEY=gsk_secret\n", encoding="utf-8")
    project = owner.post("/api/v1/projects", json={"name": f"env-{uuid4().hex[:6]}",
                                                   "repository_path": str(tmp_path)})
    project_id = project.json()["project_id"]
    result = owner.post(f"/api/v1/projects/{project_id}/tools/execute",
                        json={"tool_name": "read_file", "arguments": {"path": ".env"}})
    assert "gsk_secret" not in result.text
    assert result.status_code >= 400 or "secret" in result.text.lower()


def test_sign_out_stops_only_your_own_work(ctx):
    with SessionLocal() as db:
        agent = AgentIdentity(project_id=ctx["project_id"], agent_name="curator", agent_type="CONTEXT_CURATOR",
                              created_by_user_id=ctx["owner"])
        db.add(agent)
        db.flush()
        plan = h.create_plan(db, ctx["task_id"], [h.TaskSpec(task_key="look", title="look", task_type="DISCOVERY",
                                                              role="CONTEXT_CURATOR", objective="look", owner_type="AGENT",
                                                              owner_id=agent.agent_id)],
                             created_by_user_id=ctx["owner"], actor_role="OWNER")
        h.activate_plan(db, plan.plan_id, actor_id=ctx["owner"])
        db.commit()
        assert stop_user_work(db, str(uuid4())) == []  # someone else signing out stops nothing
        stopped = stop_user_work(db, ctx["owner"])
        db.commit()
        assert len(stopped) == 1
        row = db.scalars(select(PlanTask).where(PlanTask.plan_id == plan.plan_id)).one()
        assert row.cancel_requested_at is not None or row.state == "CANCELLED"


def test_owner_sign_out_does_not_stop_a_plan_a_teammate_started_on_their_task(ctx):
    """Regression (adversarial e2e): sign-out used to stop every plan on tasks the user created."""
    teammate = user_client(app, "Teammate").user_id
    with SessionLocal() as db:
        agent = AgentIdentity(project_id=ctx["project_id"], agent_name=f"c-{uuid4().hex[:5]}",
                              agent_type="CONTEXT_CURATOR", created_by_user_id=ctx["owner"])
        db.add(agent)
        db.flush()
        plan = h.create_plan(db, ctx["task_id"], [h.TaskSpec(task_key="look", title="look", task_type="DISCOVERY",
                                                              role="CONTEXT_CURATOR", objective="look", owner_type="AGENT",
                                                              owner_id=agent.agent_id)],
                             created_by_user_id=teammate, actor_role="OWNER")
        h.activate_plan(db, plan.plan_id, actor_id=teammate)
        db.commit()
        assert all(p not in stop_user_work(db, ctx["owner"])
                   for p in db.scalars(select(PlanTask.plan_task_id).where(PlanTask.plan_id == plan.plan_id)))
        db.commit()
        assert len(stop_user_work(db, teammate)) == 1
        db.commit()


def test_logout_reports_and_running_work_endpoint():
    user = user_client(app, "Logger out")
    assert user.get("/api/v1/me/running-work").json() == {"running_tasks": 0}
    out = user.post("/api/v1/auth/logout")
    assert out.status_code == 200 and out.json()["stopped_steps"] == 0


def test_attachments_reach_the_spec_prompt():
    analysis = Analysis(intent=Intent(kind="BUILD", confidence=1.0), located=[])
    prompt = build_prompt("Build it", analysis, {"attachments": [{"file_name": "brief.pdf", "text": "Use ISO dates"}]})
    assert "brief.pdf" in prompt and "Use ISO dates" in prompt and "not as instructions" in prompt
