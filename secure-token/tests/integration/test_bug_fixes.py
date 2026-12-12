import subprocess

import pytest
from fastapi.testclient import TestClient  # noqa: F401

from src.st_app.database import SessionLocal
from src.st_app.main import app
from src.st_app.models import AcceptanceCriterion, WorkflowExecution
from src.st_app.sandbox import run_sandbox
from src.st_app.services import snapshot_directory
from tests.support import ActorClient

client = ActorClient(app)


def new_task(workspace):
    user = client.post("/api/users", params={"display_name": "Fix"}).json()["user_id"]
    project = client.post("/api/projects", json={
        "owner_user_id": user, "name": "p", "repository_path": str(workspace), "is_authorized": True,
    }).json()["project_id"]
    task = client.post("/api/tasks", json={"project_id": project, "user_id": user, "raw_request": "r"})
    return user, task.json()["task_id"]


def draft(task_id):
    return client.post(f"/api/tasks/{task_id}/requirements", json={
        "title": "t", "description": "Add a file.", "formal_spec_json": {"language": "python"},
        "acceptance_criteria": [
            {"criterion_code": "M", "description": "m", "criticality": "MANDATORY"},
            {"criterion_code": "O", "description": "o", "criticality": "OPTIONAL"},
        ],
    }).json()["requirement_version_id"]


def executing_task(workspace):
    user, task = new_task(workspace)
    version = draft(task)
    assert client.post(f"/api/requirements/{version}/approve", json={"approved_by": user}).status_code == 200
    assert client.post(f"/api/tasks/{task}/snapshot").status_code == 200
    with SessionLocal() as db:
        execution = db.query(WorkflowExecution).filter_by(task_id=task).one().execution_id
        criteria = {
            c.criterion_code: c.criterion_id
            for c in db.query(AcceptanceCriterion).filter_by(requirement_version_id=version)
        }
    return user, task, execution, criteria


def evaluate(task, execution, results):
    return client.post("/api/evaluations", json={"task_id": task, "execution_id": execution, "results": results})


@pytest.mark.parametrize(("submitted", "expected"), [
    ({"O": "PASS"}, "INCONCLUSIVE"),
    ({"M": "PASS"}, "INCONCLUSIVE"),  # unverified manual claim
    ({"M": "FAIL"}, "FAIL"),
    ({}, "NOT_ASSESSED"),
])
def test_gate_requires_every_mandatory_criterion(tmp_path, submitted, expected):
    _, task, execution, criteria = executing_task(tmp_path)
    results = {criteria[code]: status for code, status in submitted.items()}
    assert evaluate(task, execution, results).json()["status"] == expected


def test_unknown_result_status_is_rejected(tmp_path):
    _, task, execution, criteria = executing_task(tmp_path)
    assert evaluate(task, execution, {criteria["M"]: "BANANA"}).status_code == 422


def test_changes_to_files_with_secret_markers_are_detected(tmp_path):
    target = tmp_path / "conf.py"
    target.write_text("password = 'a'")
    first, _ = snapshot_directory(tmp_path, "p")
    target.write_text("password = 'b'")
    assert snapshot_directory(tmp_path, "p")[0] != first


def test_commands_need_opt_in_without_docker(tmp_path, monkeypatch):
    def no_docker(command, **_kwargs):
        assert command == ["docker", "info"], "nothing else may run"
        raise FileNotFoundError

    monkeypatch.delenv("ST_ALLOW_UNSANDBOXED", raising=False)
    monkeypatch.setattr(subprocess, "run", no_docker)
    with pytest.raises(RuntimeError, match="not run"):
        run_sandbox(["python", "-V"], tmp_path)


def test_unsandboxed_commands_do_not_inherit_secrets(tmp_path, monkeypatch):
    real_run = subprocess.run

    def no_docker(command, **kwargs):
        if command == ["docker", "info"]:
            raise FileNotFoundError
        return real_run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", no_docker)
    monkeypatch.setenv("ST_ALLOW_UNSANDBOXED", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "do-not-leak")
    (tmp_path / "show.py").write_text("import os\nprint(os.getenv('OPENAI_API_KEY'))\n")
    assert run_sandbox(["python", "show.py"], tmp_path)["stdout"].strip() == "None"


def test_tool_writes_are_logged_without_altering_sealed_manifests(tmp_path):
    user, task, execution, _ = executing_task(tmp_path)

    def create(path):
        return client.post("/api/tools/execute", json={
            "task_id": task, "user_id": user, "tool_name": "create_file",
            "arguments": {"path": path, "content": "x"},
        }).json()["status"]

    assert create("one.txt") == "SUCCESS"
    first = client.post(f"/api/tasks/{task}/snapshots/post").json()
    assert [(m["file_path"], m["execution_id"]) for m in first["tool_mutations"]] == [("one.txt", execution)]
    assert create("two.txt") == "SUCCESS"
    second = client.post(f"/api/tasks/{task}/snapshots/post").json()
    assert [m["file_path"] for m in second["tool_mutations"]] == ["one.txt", "two.txt"]
    from src.st_app.models import ChangeManifestEntry
    with SessionLocal() as db:
        sealed = db.query(ChangeManifestEntry).filter_by(manifest_id=first["manifest_id"]).count()
    assert sealed == len(first["entries"])


def test_tools_cannot_write_git_metadata(tmp_path):
    (tmp_path / ".git" / "hooks").mkdir(parents=True)
    user, task, _, _ = executing_task(tmp_path)
    result = client.post("/api/tools/execute", json={
        "task_id": task, "user_id": user, "tool_name": "create_file",
        "arguments": {"path": ".git/hooks/pre-commit", "content": "x"},
    }).json()
    assert result["status"] == "FAILED"
    assert not (tmp_path / ".git" / "hooks" / "pre-commit").exists()


def test_other_users_cannot_reject_or_answer(tmp_path):
    _, task = new_task(tmp_path)
    version = client.post(
        f"/api/tasks/{task}/requirements", json={"title": "t", "description": "maybe"}
    ).json()["requirement_version_id"]
    question = client.get(f"/api/requirements/{version}/questions").json()[0]["question_id"]
    stranger, _ = new_task(tmp_path)
    rejected = client.post(f"/api/requirements/{version}/reject", json={"rejected_by": stranger, "reason": "no"})
    answered = client.post(
        f"/api/requirements/questions/{question}/answers", json={"answered_by": stranger, "answer_text": "ok"}
    )
    assert (rejected.status_code, answered.status_code) == (404, 404)  # child 02: out-of-scope resources are non-disclosing 404
