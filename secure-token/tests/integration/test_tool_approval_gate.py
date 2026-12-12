from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient  # noqa: F401
from sqlalchemy.orm import sessionmaker

from src.st_app.database import Base, get_db
from src.st_app.main import app
from src.st_app.models import Requirement, RequirementVersion, WorkflowExecution
from tests.support import ActorClient


@pytest.fixture
def api(postgres_engine):
    Base.metadata.create_all(postgres_engine)
    test_sessions = sessionmaker(
        bind=postgres_engine, autoflush=False, autocommit=False
    )

    def override_get_db():
        db = test_sessions()
        try:
            yield db
        finally:
            db.close()

    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    try:
        yield ActorClient(app, test_sessions), test_sessions
    finally:
        if previous_override is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous_override


def create_task(client, workspace, name="Tool gate"):
    workspace.mkdir(parents=True, exist_ok=True)
    user = client.post("/api/users", params={"display_name": name}).json()
    project_response = client.post(
        "/api/projects",
        json={
            "owner_user_id": user["user_id"],
            "name": name,
            "repository_path": str(workspace),
            "is_authorized": True,
        },
    )
    assert project_response.status_code == 201
    task_response = client.post(
        "/api/tasks",
        json={
            "project_id": project_response.json()["project_id"],
            "user_id": user["user_id"],
            "raw_request": "Create a requested workspace file.",
        },
    )
    assert task_response.status_code == 201
    return user["user_id"], task_response.json()["task_id"]


def create_r2_requirement(client, task_id, approve_as=None):
    draft = client.post(
        f"/api/tasks/{task_id}/requirements",
        json={
            "title": "Tool execution requirement",
            "description": "Create the requested workspace file.",
            "readiness_state": "R2",
            "formal_spec_json": {"language": "python"},
            "assumptions_json": [],
            "acceptance_criteria": [
                {
                    "criterion_code": "AC-01",
                    "description": "Create the requested file in the authorized workspace.",
                    "criticality": "MANDATORY",
                }
            ],
        },
    )
    assert draft.status_code == 200
    version = draft.json()
    if approve_as is not None:
        approval = client.post(
            f"/api/requirements/{version['requirement_version_id']}/approve",
            json={"approved_by": approve_as},
        )
        assert approval.status_code == 200
        version = approval.json()
    return version


def create_additional_requirement(sessions, task_id, user_id, approved, created_at):
    with sessions() as db:
        requirement = Requirement(
            task_id=task_id,
            stable_identifier=f"REQ-{uuid4().hex.upper()}",
            title="Additional task requirement",
            created_at=created_at,
        )
        db.add(requirement)
        db.flush()
        version = RequirementVersion(
            requirement_id=requirement.requirement_id,
            version_no=1,
            readiness_state="R2",
            approval_state="APPROVED" if approved else "PENDING",
            description="Additional task requirement.",
            formal_spec_json={"language": "python"},
            assumptions_json=[],
            requirement_hash="a" * 64,
            approved_by_user_id=user_id if approved else None,
            approved_at=datetime.now(UTC) if approved else None,
        )
        db.add(version)
        db.commit()
        return version.requirement_version_id


def execute_create_file(client, task_id, user_id, file_name="created.txt", execution_id=None):
    payload = {
        "task_id": task_id,
        "user_id": user_id,
        "tool_name": "create_file",
        "arguments": {"path": file_name, "content": "created"},
    }
    if execution_id is not None:
        payload["execution_id"] = execution_id
    return client.post("/api/tools/execute", json=payload)


def test_approved_r2_allows_tool_execution_and_records_audit(api, tmp_path):
    client, sessions = api
    user_id, task_id = create_task(client, tmp_path)
    version = create_r2_requirement(client, task_id, approve_as=user_id)
    with sessions() as db:
        execution = WorkflowExecution(
            task_id=task_id,
            requirement_version_id=version["requirement_version_id"],
            state="CREATED",
        )
        db.add(execution)
        db.commit()
        execution_id = execution.execution_id

    response = execute_create_file(
        client,
        task_id,
        user_id,
        execution_id=execution_id,
    )

    assert response.status_code == 200
    assert response.json()["status"] == "SUCCESS"
    assert (tmp_path / "created.txt").read_text(encoding="utf-8") == "created"
    operations = client.get(
        f"/api/tasks/{task_id}/tool-operations",
        params={"user_id": user_id},
    )
    assert operations.status_code == 200
    assert len(operations.json()) == 1
    assert version["approval_state"] == "APPROVED"


def test_tool_execution_without_requirement_is_blocked_without_mutation(api, tmp_path):
    client, _ = api
    user_id, task_id = create_task(client, tmp_path)

    response = execute_create_file(client, task_id, user_id)

    assert response.status_code == 409
    assert not (tmp_path / "created.txt").exists()
    operations = client.get(
        f"/api/tasks/{task_id}/tool-operations",
        params={"user_id": user_id},
    )
    assert operations.json() == []


def test_unapproved_r2_blocks_tool_execution_without_mutation(api, tmp_path):
    client, _ = api
    user_id, task_id = create_task(client, tmp_path)
    version = create_r2_requirement(client, task_id)
    assert version["readiness_state"] == "R2"
    assert version["approval_state"] == "PENDING"

    response = execute_create_file(client, task_id, user_id)

    assert response.status_code == 409
    assert not (tmp_path / "created.txt").exists()


def test_non_r2_version_cannot_authorize_tool_execution(api, tmp_path):
    client, sessions = api
    user_id, task_id = create_task(client, tmp_path)
    version = create_r2_requirement(client, task_id, approve_as=user_id)
    with sessions() as db:
        approved_version = db.get(RequirementVersion, version["requirement_version_id"])
        approved_version.readiness_state = "R1"
        db.commit()

    response = execute_create_file(client, task_id, user_id)

    assert response.status_code == 409
    assert not (tmp_path / "created.txt").exists()


def test_superseded_approval_cannot_authorize_tool_execution(api, tmp_path):
    client, _ = api
    user_id, task_id = create_task(client, tmp_path)
    approved = create_r2_requirement(client, task_id, approve_as=user_id)
    successor = client.post(
        f"/api/requirements/{approved['requirement_version_id']}/successor",
        json={
            "title": "Tool execution requirement",
            "description": "Create the requested workspace file after review.",
            "readiness_state": "R2",
            "formal_spec_json": {},
            "assumptions_json": [],
            "acceptance_criteria": [],
            "actor_user_id": user_id,
            "reason": "A newer version supersedes the approved version.",
        },
    )
    assert successor.status_code == 200
    assert successor.json()["approval_state"] == "PENDING"

    response = execute_create_file(client, task_id, user_id)

    assert response.status_code == 409
    assert not (tmp_path / "created.txt").exists()


def test_newest_requirement_cannot_hide_older_unapproved_requirement(api, tmp_path):
    client, sessions = api
    user_id, task_id = create_task(client, tmp_path)
    older_requirement = create_r2_requirement(client, task_id)
    assert older_requirement["approval_state"] == "PENDING"
    create_additional_requirement(
        sessions,
        task_id,
        user_id,
        approved=True,
        created_at=datetime.now(UTC) + timedelta(seconds=10),
    )

    response = execute_create_file(client, task_id, user_id)

    assert response.status_code == 409
    assert not (tmp_path / "created.txt").exists()


def test_newest_requirement_cannot_hide_older_superseded_requirement(api, tmp_path):
    client, sessions = api
    user_id, task_id = create_task(client, tmp_path)
    approved = create_r2_requirement(client, task_id, approve_as=user_id)
    successor = client.post(
        f"/api/requirements/{approved['requirement_version_id']}/successor",
        json={
            "title": "Tool execution requirement",
            "description": "Revised requirement pending approval.",
            "readiness_state": "R1",
            "formal_spec_json": {"language": "python"},
            "assumptions_json": [],
            "acceptance_criteria": [],
            "actor_user_id": user_id,
            "reason": "The older version has been superseded.",
        },
    )
    assert successor.status_code == 200
    create_additional_requirement(
        sessions,
        task_id,
        user_id,
        approved=True,
        created_at=datetime.now(UTC) + timedelta(seconds=10),
    )

    response = execute_create_file(client, task_id, user_id)

    assert response.status_code == 409
    assert not (tmp_path / "created.txt").exists()


def test_all_latest_versions_across_multiple_requirements_allow_execution(api, tmp_path):
    client, sessions = api
    user_id, task_id = create_task(client, tmp_path)
    approved = create_r2_requirement(client, task_id, approve_as=user_id)
    additional_version_id = create_additional_requirement(
        sessions,
        task_id,
        user_id,
        approved=True,
        created_at=datetime.now(UTC) + timedelta(seconds=10),
    )

    response = execute_create_file(client, task_id, user_id)

    assert response.status_code == 200
    assert response.json()["status"] == "SUCCESS"
    assert (tmp_path / "created.txt").exists()
    assert approved["approval_state"] == "APPROVED"
    assert additional_version_id


def test_execution_bound_to_another_tasks_approval_is_rejected(api, tmp_path):
    client, sessions = api
    user_a, task_a = create_task(client, tmp_path / "task-a", name="Task A")
    user_b, task_b = create_task(client, tmp_path / "task-b", name="Task B")
    approved_b = create_r2_requirement(client, task_b, approve_as=user_b)
    approved_a = create_r2_requirement(client, task_a, approve_as=user_a)

    with sessions() as db:
        execution = WorkflowExecution(
            task_id=task_a,
            requirement_version_id=approved_b["requirement_version_id"],
            state="CREATED",
        )
        db.add(execution)
        db.commit()
        execution_id = execution.execution_id

    response = execute_create_file(
        client,
        task_a,
        user_a,
        execution_id=execution_id,
    )

    assert approved_a["approval_state"] == "APPROVED"
    assert response.status_code == 409
    assert not (tmp_path / "task-a" / "created.txt").exists()


def test_owner_and_workspace_traversal_checks_remain_in_force(api, tmp_path):
    client, _ = api
    user_id, task_id = create_task(client, tmp_path)
    foreign_id, _ = create_task(client, tmp_path / "foreign", name="Foreign")
    create_r2_requirement(client, task_id, approve_as=user_id)

    foreign = execute_create_file(client, task_id, foreign_id)
    assert foreign.status_code == 404  # child 02: out-of-scope resources are non-disclosing 404

    traversal = client.post(
        "/api/tools/execute",
        json={
            "task_id": task_id,
            "user_id": user_id,
            "tool_name": "create_file",
            "arguments": {"path": "../outside.txt", "content": "blocked"},
        },
    )
    assert traversal.status_code == 200
    assert traversal.json()["status"] == "FAILED"
    assert not (tmp_path.parent / "outside.txt").exists()
    operations = client.get(
        f"/api/tasks/{task_id}/tool-operations",
        params={"user_id": user_id},
    )
    assert len(operations.json()) == 1
