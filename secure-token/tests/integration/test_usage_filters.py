"""Usage tiles drill down: local-model calls and failed calls, including calls made outside any task."""
from __future__ import annotations

from src.st_app.database import SessionLocal
from src.st_app.main import app
from src.st_app.models import ModelCall, Project, Task
from tests.support import user_client


def _call(db, project_id, task_id, locality, status):
    db.add(ModelCall(project_id=project_id, task_id=task_id, stage="CHAT", provider_id="ollama" if locality == "LOCAL"
                     else "groq", model_id="m", execution_class=locality, request_hash="0" * 64, status=status,
                     prompt_hash="0" * 64))


def test_local_and_failed_filters():
    client = user_client(app, "Usage owner")
    me = client.get("/api/v1/me").json()["account"]["user_id"]
    with SessionLocal() as db:
        project = Project(owner_user_id=me, name="usage-filters", repository_path=".", is_authorized=True)
        db.add(project)
        db.flush()
        from src.st_app.identity_models import ProjectMembership
        db.add(ProjectMembership(project_id=project.project_id, user_id=me, role="OWNER", membership_status="ACTIVE"))
        task = Task(project_id=project.project_id, user_id=me, raw_request="x", state="CREATED")
        db.add(task)
        db.flush()
        _call(db, project.project_id, task.task_id, "LOCAL", "SUCCEEDED")
        _call(db, project.project_id, task.task_id, "CENTRAL", "FAILED")
        _call(db, project.project_id, None, "LOCAL", "TIMEOUT")  # workspace chat: no task
        db.commit()
        pid = project.project_id
    base = f"/api/v1/projects/{pid}/model-calls"
    local = client.get(base, params={"locality": "local"}).json()["calls"]
    assert len(local) == 2 and {c["locality"] for c in local} == {"LOCAL"}
    failed = client.get(base, params={"status": "failed"}).json()["calls"]
    assert {c["status"] for c in failed} == {"FAILED", "TIMEOUT"}
    assert client.get(base, params={"locality": "moon"}).status_code == 422
