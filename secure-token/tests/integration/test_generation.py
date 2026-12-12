"""Design generation through the routes (with a stand-in model) and plan templates reused without planning calls."""
from __future__ import annotations

from uuid import uuid4

import pytest

from src.st_app import generation
from src.st_app.database import SessionLocal
from src.st_app.identity_models import ProjectMembership
from src.st_app.main import app
from tests.integration.test_journeys import (
    VERIFY,
    ScriptedEngineer,
    approve_snapshot_and_artifacts,
    drive,
    engineer,  # noqa: F401  (pytest fixture)
    onboard,
    provision_agents,
    run_unittests,
    seed_task,
)
from tests.support import user_client

SVG_REPLY = ('Sure!\n<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 100"><title>Login flow</title>'
             '<rect x="10" y="10" width="80" height="30" fill="#1f6feb" onclick="steal()"/>'
             '<script>steal()</script><text x="20" y="30" font-size="12">Login</text></svg>')


@pytest.fixture
def studio(monkeypatch):
    calls: list[str] = []

    def fake_gateway(project_id, task_id):
        async def call(prompt):
            calls.append(prompt)
            return (SVG_REPLY if len(calls) != 99 else "", "fake-designer", f"call-{len(calls)}")
        return call

    monkeypatch.setattr(generation, "_gateway_call", fake_gateway)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    owner = user_client(app, "Design Owner")
    project_id = owner.post("/api/v1/projects", json={"name": f"design-{uuid4().hex[:6]}"}).json()["project_id"]
    viewer = user_client(app, "Design Viewer")
    with SessionLocal() as db:
        db.add(ProjectMembership(project_id=project_id, user_id=viewer.user_id, role="VIEWER", membership_status="ACTIVE"))
        db.commit()
    return {"owner": owner, "viewer": viewer, "project_id": project_id, "calls": calls}


def test_design_is_generated_sanitized_stored_and_served_safely(studio):
    pid = studio["project_id"]
    made = studio["owner"].post(f"/api/v1/projects/{pid}/designs", json={
        "kind": "DIAGRAM", "brief": "Login flow: user -> API -> database", "palette": ["#1f6feb", "#ffffff"]})
    assert made.status_code == 201, made.text
    design = made.json()
    assert design["format"] == "SVG" and design["mime_type"] == "image/svg+xml" and design["fallback_reason"] is None
    assert "#1f6feb, #ffffff" in studio["calls"][0] and "viewBox=\"0 0 800 600\"" in studio["calls"][0]

    content = studio["viewer"].get(f"/api/v1/projects/{pid}/designs/{design['artifact_id']}/content")
    assert content.status_code == 200 and content.headers["content-type"].startswith("image/svg+xml")
    assert "sandbox" in content.headers["content-security-policy"]
    body = content.text
    assert "Login" in body and "<script" not in body and "onclick" not in body

    listed = studio["viewer"].get(f"/api/v1/projects/{pid}/designs").json()
    assert [d["kind"] for d in listed] == ["DIAGRAM"]
    assert studio["viewer"].post(f"/api/v1/projects/{pid}/designs",
                                 json={"kind": "ICON", "brief": "a gear icon"}).status_code == 403


def test_raster_request_without_image_provider_falls_back_to_svg(studio):
    made = studio["owner"].post(f"/api/v1/projects/{studio['project_id']}/designs",
                                json={"kind": "ILLUSTRATION", "brief": "a lighthouse at dusk", "raster": True})
    assert made.status_code == 201 and made.json()["format"] == "SVG"
    assert made.json()["fallback_reason"].startswith("RASTER_UNAVAILABLE")


def test_bad_input_is_refused(studio):
    pid = studio["project_id"]
    assert studio["owner"].post(f"/api/v1/projects/{pid}/designs",
                                json={"kind": "VIDEO", "brief": "a film"}).status_code == 422
    assert studio["owner"].post(f"/api/v1/projects/{pid}/designs",
                                json={"kind": "ICON", "brief": "gear", "palette": ["red; x"]}).status_code == 422
    outsider = user_client(app, "Outsider")
    assert outsider.get(f"/api/v1/projects/{pid}/designs").status_code == 404


# ------------------------------------------------------------------ plan templates
def test_a_successful_plan_becomes_a_template_and_a_new_task_reuses_it(tmp_path, engineer):  # noqa: F811
    model = engineer(ScriptedEngineer())
    team = onboard(tmp_path, "greenfield")
    request = "Build a command-line todo app with add, list and done, persisted to JSON, with tests."
    spec = {"task_category": "NEW_PRODUCT", "modules": ["todo"], "verification_command": VERIFY}
    criteria = [("AC-1", "add/list/done work"), ("AC-2", "automated tests pass")]
    first = seed_task(team, request, spec, criteria)
    approve_snapshot_and_artifacts(team, first)
    provision_agents(team, ["CONTEXT_CURATOR", "PLANNER", "IMPLEMENTER", "TESTER"], first["task_id"])
    planned = team["owner"].post(f"/api/v1/tasks/{first['task_id']}/plans/auto", json={}).json()
    team["owner"].post(f"/api/v1/tasks/{first['task_id']}/plans/{planned['plan_id']}/activate")
    rows = drive(team, first["task_id"], planned["plan_id"])
    assert all(r.state == "SUCCEEDED" for r in rows.values())

    viewer_try = team["viewer"].post(f"/api/v1/tasks/{first['task_id']}/plans/{planned['plan_id']}/template",
                                     json={"name": "CLI app"})
    assert viewer_try.status_code == 403
    saved = team["member"].post(f"/api/v1/tasks/{first['task_id']}/plans/{planned['plan_id']}/template",
                                json={"name": "CLI app with tests", "description": "research, design, build, test"})
    assert saved.status_code == 201, saved.text
    template = saved.json()
    assert template["task_count"] == len(rows)
    impl = next(t for t in template["tasks"] if t["task_key"] == "impl-todo")
    assert "design" in impl["depends_on"] and "edit_file" in impl["allowed_tools"]

    # A second, similar request: same project, fresh tree, plan from the template.
    for path in ("todo", "tests/test_todo.py"):
        target = team["repo"] / path
        if target.is_dir():
            import shutil
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
    second = seed_task(team, request, spec, criteria)
    approve_snapshot_and_artifacts(team, second)
    provision_agents_again = team["owner"].get(f"/api/v1/projects/{team['project_id']}/agents")
    assert provision_agents_again.status_code == 200
    prompts_before = len(model.prompts)
    used = team["member"].post(f"/api/v1/tasks/{second['task_id']}/plans/from-template",
                               json={"template_id": template["template_id"]})
    assert used.status_code == 201, used.text
    assert len(model.prompts) == prompts_before  # no planning model call
    assert sorted(t["task_key"] for t in used.json()["tasks"]) == sorted(t["task_key"] for t in template["tasks"])
    team["member"].post(f"/api/v1/tasks/{second['task_id']}/plans/{used.json()['plan_id']}/activate")
    rows = drive(team, second["task_id"], used.json()["plan_id"])
    assert all(r.state == "SUCCEEDED" for r in rows.values()), {k: (r.state, r.failure_code, r.blocker_type) for k, r in rows.items()}
    assert run_unittests(team["repo"]) == 0
    listed = team["viewer"].get(f"/api/v1/projects/{team['project_id']}/templates").json()
    assert listed[0]["use_count"] == 1
