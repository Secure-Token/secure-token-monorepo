
from fastapi.testclient import TestClient  # noqa: F401

from src.st_app import main
from src.st_app.providers import OllamaAdapter
from tests.support import ActorClient, fake_infer

client = ActorClient(main.app)


def new_task(workspace, request="Add input validation"):
    user = client.post("/api/users", params={"display_name": "Regression"}).json()["user_id"]
    project = client.post("/api/projects", json={
        "owner_user_id": user, "name": "p", "repository_path": str(workspace), "is_authorized": True,
    }).json()["project_id"]
    task = client.post("/api/tasks", json={"project_id": project, "user_id": user, "raw_request": request})
    return user, task.json()["task_id"]


def test_post_snapshot_runs_the_task_evaluator(tmp_path, monkeypatch):
    async def passing(requirement, _manifest, _evidence, **_kwargs):
        return {"model": "stub", "results": [
            {"criterion_code": c["criterion_code"], "status": "PASS", "reason": "Looks complete to me.", "evidence_paths": []}
            for c in requirement["criteria"]
        ]}

    monkeypatch.setattr(main, "evaluate_task_with_ollama", passing)
    user, task = new_task(tmp_path)
    version = client.post(f"/api/tasks/{task}/requirements", json={
        "title": "t", "description": "Add a file.", "formal_spec_json": {"language": "python"},
        "acceptance_criteria": [{"criterion_code": "M", "description": "m"}],
    }).json()["requirement_version_id"]
    assert client.post(f"/api/requirements/{version}/approve", json={"approved_by": user}).status_code == 200
    assert client.post(f"/api/tasks/{task}/snapshot").status_code == 200
    evaluation = client.post(f"/api/tasks/{task}/snapshots/post").json()["automatic_evaluation"]
    # The evaluator runs, but model advice alone can never grant PASS.
    assert (evaluation["status"], evaluation["error"]) == ("INCONCLUSIVE", None)
    assert evaluation["criteria"][0]["advisory"] is None or evaluation["criteria"][0]["advisory"]["status"] == "PASS"


def test_first_review_version_can_be_handed_off_once_per_task(tmp_path, monkeypatch):
    monkeypatch.setattr(OllamaAdapter, "infer", fake_infer)
    (tmp_path / ".gitignore").write_text("*.log\n", encoding="utf-8")
    (tmp_path / "binary.bin").write_bytes(b"\x00\x01")
    (tmp_path / "secret.py").write_text("api_key = 'value'\n", encoding="utf-8")
    # Two tasks with identical content must not collide on the handoff package hash.
    for _ in range(2):
        user, task = new_task(tmp_path, "Identical request")
        version = client.post(f"/api/tasks/{task}/analyze-review").json()["requirement_version_id"]
        client.post(f"/api/requirements/{version}/approve", json={"approved_by": user})
        assert client.post(f"/api/tasks/{task}/generate-documents").status_code == 200
        handoff = client.post(f"/api/tasks/{task}/handoff")
        assert handoff.status_code == 200, handoff.text
        assert client.post(f"/api/tasks/{task}/handoff").status_code == 409
        snapshots = client.get(f"/api/tasks/{task}/snapshots").json()
        before, after = (
            {item["path"]: item["sha256"] for item in snapshot["manifest_json"]["items"]}
            for snapshot in snapshots
        )
        assert before == after, "an unchanged repository must produce an unchanged manifest"


def test_missing_handoff_is_empty_not_an_error(tmp_path):
    user, task = new_task(tmp_path)
    response = client.get(f"/api/tasks/{task}/harness/handoff", params={"actor_user_id": user})
    assert (response.status_code, response.json()) == (200, None)


def test_unknown_criticality_is_a_validation_error(tmp_path):
    _, task = new_task(tmp_path)
    response = client.post(f"/api/tasks/{task}/requirements", json={
        "title": "t", "description": "d",
        "acceptance_criteria": [{"description": "d", "criticality": "BOGUS"}],
    })
    assert response.status_code == 422
