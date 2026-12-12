"""Insurance claims: picking a task captures the claimant, task, outcome and token evidence automatically."""
from src.st_app.main import app
from tests.support import user_client


def test_claim_preview_captures_claimant_and_blocks_unfinished_task(tmp_path):
    owner = user_client(app, "Claim Owner")
    project = owner.post("/api/v1/projects", json={"name": "Claims", "repository_path": str(tmp_path)})
    assert project.status_code == 201, project.text
    project_id = project.json()["project_id"]
    task = owner.post("/api/tasks", json={"project_id": project_id, "user_id": owner.user_id,
                                          "raw_request": "Fix the payment timeout"})
    assert task.status_code == 201, task.text
    task_id = task.json()["task_id"]

    preview = owner.get(f"/api/v1/projects/{project_id}/tasks/{task_id}/pool-claim-preview")
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["claimant"]["user_id"] == owner.user_id
    assert body["task"]["task_id"] == task_id
    assert body["usage"]["model_calls"] == 0
    assert body["eligible"] is False
    assert any("never reached execution" in p for p in body["problems"])


def test_claim_preview_is_project_scoped(tmp_path):
    owner = user_client(app, "Claim Owner Two")
    outsider = user_client(app, "Outsider")
    project_id = owner.post("/api/v1/projects", json={"name": "Scoped",
                                                       "repository_path": str(tmp_path)}).json()["project_id"]
    task_id = owner.post("/api/tasks", json={"project_id": project_id, "user_id": owner.user_id,
                                             "raw_request": "Anything"}).json()["task_id"]
    assert outsider.get(f"/api/v1/projects/{project_id}/tasks/{task_id}/pool-claim-preview").status_code in (403, 404)
