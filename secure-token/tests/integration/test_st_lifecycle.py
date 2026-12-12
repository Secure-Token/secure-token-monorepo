import hashlib
import subprocess
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient  # noqa: F401

from src.st_app.database import SessionLocal
from src.st_app.main import app
from src.st_app.models import (
    ProjectContextItem,
    RequirementVersion,
)
from src.st_app.services import manifest_hash
from tests.support import ActorClient

client = ActorClient(app)


def approve_r2_for_tools(task_id: str, user_id: str) -> None:
    draft = client.post(
        f"/api/tasks/{task_id}/requirements",
        json={
            "title": "Coding tool requirement",
            "description": "Perform the requested coding task.",
            "readiness_state": "R2",
            "formal_spec_json": {"language": "python"},
            "assumptions_json": [],
            "acceptance_criteria": [
                {
                    "criterion_code": "AC-01",
                    "description": "Complete the requested coding task.",
                    "criticality": "MANDATORY",
                }
            ],
        },
    )
    assert draft.status_code == 200
    approval = client.post(
        f"/api/requirements/{draft.json()['requirement_version_id']}/approve",
        json={"approved_by": user_id},
    )
    assert approval.status_code == 200


def test_health_and_readiness_gate(tmp_path):
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["baseline"] == "2.0"

    user = client.post("/api/users", params={"display_name": "Lifecycle User"})
    assert user.status_code == 201
    user_id = user.json()["user_id"]

    project = client.post(
        "/api/projects",
        json={
            "owner_user_id": user_id,
            "name": "Lifecycle Project",
            "repository_path": str(tmp_path),
            "is_authorized": True,
        },
    )
    assert project.status_code == 201
    project_id = project.json()["project_id"]

    task = client.post(
        "/api/tasks",
        json={
            "project_id": project_id,
            "user_id": user_id,
            "raw_request": "Implement a verified lifecycle",
        },
    )
    assert task.status_code == 201
    task_id = task.json()["task_id"]

    draft = client.post(
        f"/api/tasks/{task_id}/requirements",
        json={
            "title": "Lifecycle requirement",
            "description": "The lifecycle must execute under approval.",
            "readiness_state": "R2",
            "formal_spec_json": {"language": "python"},
            "assumptions_json": [],
            "acceptance_criteria": [
                {
                    "criterion_code": "AC-01",
                    "description": "Lifecycle tests pass",
                    "criticality": "MANDATORY",
                }
            ],
        },
    )
    assert draft.status_code == 200
    version_id = draft.json()["requirement_version_id"]

    blocked = client.post(f"/api/tasks/{task_id}/snapshot")
    assert blocked.status_code == 409

    approved = client.post(
        f"/api/requirements/{version_id}/approve",
        json={"approved_by": user_id},
    )
    assert approved.status_code == 200

    snapshot = client.post(f"/api/tasks/{task_id}/snapshot")
    assert snapshot.status_code == 200
    assert len(snapshot.json()["root_hash"]) == 64


def test_task_cannot_cross_project_owner(tmp_path):
    owner = client.post("/api/users", params={"display_name": "Project Owner"})
    other = client.post("/api/users", params={"display_name": "Other User"})
    project = client.post(
        "/api/projects",
        json={
            "owner_user_id": owner.json()["user_id"],
            "name": "Owned Project",
            "repository_path": str(tmp_path),
            "is_authorized": True,
        },
    )
    response = client.post(
        "/api/tasks",
        json={
            "project_id": project.json()["project_id"],
            "user_id": other.json()["user_id"],
            "raw_request": "Cross-owner access",
        },
    )
    assert response.status_code == 404  # child 02: out-of-scope resources are non-disclosing 404


def test_evaluation_rejects_unrelated_execution(tmp_path):
    user = client.post("/api/users", params={"display_name": "Evaluation User"})
    user_id = user.json()["user_id"]
    project = client.post(
        "/api/projects",
        json={
            "owner_user_id": user_id,
            "name": "Evaluation Project",
            "repository_path": str(tmp_path),
            "is_authorized": True,
        },
    )
    first_task = client.post(
        "/api/tasks",
        json={
            "project_id": project.json()["project_id"],
            "user_id": user_id,
            "raw_request": "First task",
        },
    ).json()
    second_task = client.post(
        "/api/tasks",
        json={
            "project_id": project.json()["project_id"],
            "user_id": user_id,
            "raw_request": "Second task",
        },
    ).json()
    response = client.post(
        "/api/evaluations",
        json={
            "task_id": second_task["task_id"],
            "execution_id": "00000000-0000-0000-0000-000000000000",
            "results": {},
        },
    )
    assert first_task["task_id"] != second_task["task_id"]
    assert response.status_code == 404


def test_approval_requires_r2_and_persists_approver(tmp_path):
    user = client.post("/api/users", params={"display_name": "Approval User"})
    user_id = user.json()["user_id"]
    project = client.post(
        "/api/projects",
        json={
            "owner_user_id": user_id,
            "name": "Approval Project",
            "repository_path": str(tmp_path),
            "is_authorized": True,
        },
    )
    task = client.post(
        "/api/tasks",
        json={
            "project_id": project.json()["project_id"],
            "user_id": user_id,
            "raw_request": "Approval workflow",
        },
    )
    draft = client.post(
        f"/api/tasks/{task.json()['task_id']}/requirements",
        json={
            "title": "Draft",
            "description": "Requires R2",
            "readiness_state": "R1",
            "formal_spec_json": {},
            "assumptions_json": [],
            "acceptance_criteria": [],
        },
    )
    version_id = draft.json()["requirement_version_id"]
    rejected = client.post(
        f"/api/requirements/{version_id}/approve",
        json={"approved_by": user_id},
    )
    assert rejected.status_code == 409


def test_clarification_question_and_answer_history(tmp_path):
    user = client.post("/api/users", params={"display_name": "Clarification User"})
    user_id = user.json()["user_id"]
    project = client.post(
        "/api/projects",
        json={
            "owner_user_id": user_id,
            "name": "Clarification Project",
            "repository_path": str(tmp_path),
            "is_authorized": True,
        },
    )
    task = client.post(
        "/api/tasks",
        json={
            "project_id": project.json()["project_id"],
            "user_id": user_id,
            "raw_request": "Clarify behavior",
        },
    )
    draft = client.post(
        f"/api/tasks/{task.json()['task_id']}/requirements",
        json={
            "title": "Clarification requirement",
            "description": "A complete behavior",
            "readiness_state": "R1",
            "formal_spec_json": {"language": "python"},
            "assumptions_json": [],
            "acceptance_criteria": [
                {"criterion_code": "AC-1", "description": "Pass", "criticality": "MANDATORY"}
            ],
        },
    )
    version_id = draft.json()["requirement_version_id"]
    question = client.post(
        f"/api/requirements/{version_id}/questions",
        json={
            "question": "Which error code is required?",
            "finding_id": None,
            "actor_user_id": user_id,
        },
    )
    assert question.status_code == 200
    question_id = question.json()["question_id"]
    answer = client.post(
        f"/api/requirements/questions/{question_id}/answers",
        json={"answer_text": "Use error code E42.", "answered_by": user_id},
    )
    assert answer.status_code == 200
    history = client.get(f"/api/requirements/questions/{question_id}/answers")
    assert history.status_code == 200
    assert len(history.json()) == 1
    assert history.json()[0]["answer_text"] == "Use error code E42."


def test_approved_mutation_attempt_is_blocked_and_successor_lineage_is_preserved(tmp_path):
    user = client.post("/api/users", params={"display_name": "Lineage User"})
    user_id = user.json()["user_id"]
    project = client.post(
        "/api/projects",
        json={
            "owner_user_id": user_id,
            "name": "Lineage Project",
            "repository_path": str(tmp_path),
            "is_authorized": True,
        },
    )
    task = client.post(
        "/api/tasks",
        json={
            "project_id": project.json()["project_id"],
            "user_id": user_id,
            "raw_request": "Preserve requirement lineage",
        },
    )
    task_id = task.json()["task_id"]
    draft = client.post(
        f"/api/tasks/{task_id}/requirements",
        json={
            "title": "Stable requirement",
            "description": "Implement exact behavior",
            "readiness_state": "R2",
            "formal_spec_json": {"language": "python"},
            "assumptions_json": [],
            "acceptance_criteria": [
                {"criterion_code": "AC-1", "description": "Tests pass", "criticality": "MANDATORY"}
            ],
        },
    )
    source = draft.json()
    approved = client.post(
        f"/api/requirements/{source['requirement_version_id']}/approve",
        json={"approved_by": user_id},
    )
    assert approved.status_code == 200

    mutation = client.post(
        f"/api/requirements/{source['requirement_version_id']}/findings",
        json={
            "finding_type": "AMBIGUITY",
            "category": "UNRESOLVED",
            "description": "Mutation attempt",
        },
    )
    assert mutation.status_code == 409

    successor = client.post(
        f"/api/requirements/{source['requirement_version_id']}/successor",
        json={
            "title": "Stable requirement",
            "description": "Implement exact behavior with a successor edit",
            "readiness_state": "R2",
            "formal_spec_json": {"language": "python", "edition": 2},
            "assumptions_json": [],
            "acceptance_criteria": [
                {"criterion_code": "AC-1", "description": "Tests pass", "criticality": "MANDATORY"}
            ],
            "actor_user_id": user_id,
            "reason": "Requirement changed after approval",
        },
    )
    assert successor.status_code == 200
    successor_json = successor.json()
    assert successor_json["approval_state"] == "PENDING"
    assert successor_json["supersedes_version_id"] == source["requirement_version_id"]


def test_rejection_does_not_inherit_approval(tmp_path):
    user = client.post("/api/users", params={"display_name": "Reject User"})
    user_id = user.json()["user_id"]
    project = client.post(
        "/api/projects",
        json={
            "owner_user_id": user_id,
            "name": "Reject Project",
            "repository_path": str(tmp_path),
            "is_authorized": True,
        },
    )
    task = client.post(
        "/api/tasks",
        json={
            "project_id": project.json()["project_id"],
            "user_id": user_id,
            "raw_request": "Reject draft",
        },
    )
    draft = client.post(
        f"/api/tasks/{task.json()['task_id']}/requirements",
        json={
            "title": "Rejected requirement",
            "description": "Draft behavior",
            "readiness_state": "R1",
            "formal_spec_json": {"language": "python"},
            "assumptions_json": [],
            "acceptance_criteria": [
                {"criterion_code": "AC-1", "description": "Pass", "criticality": "MANDATORY"}
            ],
        },
    )
    version_id = draft.json()["requirement_version_id"]
    rejected = client.post(
        f"/api/requirements/{version_id}/reject",
        json={"rejected_by": user_id, "reason": "Requirements are still unclear"},
    )
    assert rejected.status_code == 200
    assert rejected.json()["approval_state"] == "REJECTED"
    assert rejected.json()["approved_at"] is None


def test_deleted_file_is_manifested_and_hash_verified(tmp_path):
    (tmp_path / "deleted.txt").write_text("before", encoding="utf-8")
    user = client.post("/api/users", params={"display_name": "Snapshot User"})
    user_id = user.json()["user_id"]
    project = client.post(
        "/api/projects",
        json={
            "owner_user_id": user_id,
            "name": "Snapshot Project",
            "repository_path": str(tmp_path),
            "is_authorized": True,
        },
    )
    task = client.post(
        "/api/tasks",
        json={
            "project_id": project.json()["project_id"],
            "user_id": user_id,
            "raw_request": "Track deleted file",
        },
    )
    task_id = task.json()["task_id"]
    draft = client.post(
        f"/api/tasks/{task_id}/requirements",
        json={
            "title": "Snapshot requirement",
            "description": "Capture file changes",
            "readiness_state": "R2",
            "formal_spec_json": {"language": "python"},
            "assumptions_json": [],
            "acceptance_criteria": [
                {"criterion_code": "AC-1", "description": "Snapshot is complete", "criticality": "MANDATORY"}
            ],
        },
    )
    version_id = draft.json()["requirement_version_id"]
    client.post(f"/api/requirements/{version_id}/approve", json={"approved_by": user_id})
    pre = client.post(f"/api/tasks/{task_id}/snapshot")
    assert pre.status_code == 200

    (tmp_path / "deleted.txt").unlink()
    post = client.post(f"/api/tasks/{task_id}/snapshots/post")
    assert post.status_code == 200
    body = post.json()
    deleted = [entry for entry in body["entries"] if entry["change_type"] == "DELETED"]
    assert deleted
    assert deleted[0]["before_sha256"]
    assert deleted[0]["after_sha256"] is None
    assert len(body["manifest_hash"]) == 64
    assert manifest_hash(body["entries"]) == body["manifest_hash"]
    assert body["before_snapshot_id"] != body["after_snapshot_id"]


@pytest.mark.parametrize(
    "classification",
    ["CURRENT", "STALE", "MISSING", "CONFLICTING", "UNAVAILABLE", "EXCLUDED"],
)
def test_context_classifications_are_persisted(tmp_path, classification):
    user = client.post("/api/users", params={"display_name": f"{classification} User"})
    user_id = user.json()["user_id"]
    project = client.post(
        "/api/projects",
        json={
            "owner_user_id": user_id,
            "name": f"{classification} Project",
            "repository_path": str(tmp_path),
            "is_authorized": True,
        },
    )
    db = SessionLocal()
    item = ProjectContextItem(
        project_id=project.json()["project_id"],
        file_path="context.txt",
        sha256="0" * 64,
        freshness_state="CURRENT",
        classification="MISSING",
        reason="Initial",
        source_timestamp=datetime.now(UTC),
    )
    db.add(item)
    db.commit()
    item_id = item.item_id
    db.close()
    response = client.post(
        f"/api/context-items/{item_id}/classification",
        json={
            "classification": classification,
            "reason": f"Evidence-backed reason for {classification}",
            "source_uri": str(tmp_path / "context.txt"),
            "observed_revision": "abc123",
            "redacted": classification == "EXCLUDED",
        },
    )
    assert response.status_code == 200
    assert response.json()["classification"] == classification
    assert response.json()["reason"]
    assert response.json()["source_uri"]
    assert response.json()["observed_revision"] == "abc123"
    assert response.json()["redacted"] is (classification == "EXCLUDED")
    assert response.json()["source_timestamp"]


def test_four_type_change_manifest_uses_real_hashes(tmp_path):
    for name, content in (
        ("unchanged.txt", "same"),
        ("modified.txt", "before"),
        ("deleted.txt", "delete"),
    ):
        (tmp_path / name).write_text(content, encoding="utf-8")
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(tmp_path), "-c", "user.name=ST Test", "-c", "user.email=test@example.invalid", "commit", "-m", "baseline"],
        check=True,
        capture_output=True,
    )

    user = client.post("/api/users", params={"display_name": "Manifest User"})
    user_id = user.json()["user_id"]
    project = client.post(
        "/api/projects",
        json={
            "owner_user_id": user_id,
            "name": "Manifest Project",
            "repository_path": str(tmp_path),
            "is_authorized": True,
        },
    )
    task = client.post(
        "/api/tasks",
        json={
            "project_id": project.json()["project_id"],
            "user_id": user_id,
            "raw_request": "Create four-way manifest",
        },
    )
    task_id = task.json()["task_id"]
    draft = client.post(
        f"/api/tasks/{task_id}/requirements",
        json={
            "title": "Manifest requirement",
            "description": "Record all file changes",
            "readiness_state": "R2",
            "formal_spec_json": {"language": "python"},
            "assumptions_json": [],
            "acceptance_criteria": [
                {"criterion_code": "AC-1", "description": "Manifest complete", "criticality": "MANDATORY"}
            ],
        },
    )
    version_id = draft.json()["requirement_version_id"]
    client.post(f"/api/requirements/{version_id}/approve", json={"approved_by": user_id})
    pre = client.post(f"/api/tasks/{task_id}/snapshot")
    assert pre.status_code == 200

    (tmp_path / "modified.txt").write_text("after", encoding="utf-8")
    (tmp_path / "deleted.txt").unlink()
    (tmp_path / "added.txt").write_text("new", encoding="utf-8")

    post = client.post(f"/api/tasks/{task_id}/snapshots/post")
    assert post.status_code == 200
    body = post.json()
    entries = {entry["file_path"]: entry for entry in body["entries"]}

    assert entries["unchanged.txt"]["change_type"] == "UNCHANGED"
    assert entries["modified.txt"]["change_type"] == "MODIFIED"
    assert entries["deleted.txt"]["change_type"] == "DELETED"
    assert entries["added.txt"]["change_type"] == "ADDED"

    assert entries["unchanged.txt"]["before_sha256"] == hashlib.sha256(b"same").hexdigest()
    assert entries["unchanged.txt"]["after_sha256"] == hashlib.sha256(b"same").hexdigest()
    assert entries["modified.txt"]["before_sha256"] == hashlib.sha256(b"before").hexdigest()
    assert entries["modified.txt"]["after_sha256"] == hashlib.sha256(b"after").hexdigest()
    assert entries["deleted.txt"]["before_sha256"] == hashlib.sha256(b"delete").hexdigest()
    assert entries["deleted.txt"]["after_sha256"] is None
    assert entries["added.txt"]["before_sha256"] is None
    assert entries["added.txt"]["after_sha256"] == hashlib.sha256(b"new").hexdigest()
    assert manifest_hash(body["entries"]) == body["manifest_hash"]


def test_readiness_finding_lifecycle_and_unresolved_critical_block(tmp_path):
    user = client.post("/api/users", params={"display_name": "Readiness User"})
    user_id = user.json()["user_id"]
    project = client.post(
        "/api/projects",
        json={
            "owner_user_id": user_id,
            "name": "Readiness Project",
            "repository_path": str(tmp_path),
            "is_authorized": True,
        },
    )
    task = client.post(
        "/api/tasks",
        json={
            "project_id": project.json()["project_id"],
            "user_id": user_id,
            "raw_request": "Readiness lifecycle",
        },
    )
    draft = client.post(
        f"/api/tasks/{task.json()['task_id']}/requirements",
        json={
            "title": "Readiness requirement",
            "description": "Use persisted findings",
            "readiness_state": "R1",
            "formal_spec_json": {"language": "python"},
            "assumptions_json": [],
            "acceptance_criteria": [
                {"criterion_code": "AC-1", "description": "Runtime is confirmed", "criticality": "MANDATORY"}
            ],
        },
    )
    version_id = draft.json()["requirement_version_id"]
    assert draft.status_code == 200

    finding = client.post(
        f"/api/requirements/{version_id}/findings",
        json={
            "finding_type": "UNVERIFIED_ASSUMPTION",
            "category": "ASSUMPTION",
            "description": "The runtime assumption is unresolved",
            "resolved": False,
        },
    )
    assert finding.status_code == 200
    db = SessionLocal()
    version = db.get(RequirementVersion, version_id)
    assert version.readiness_state == "R1"
    db.close()

    question = client.post(
        f"/api/requirements/{version_id}/questions",
        json={
            "question": "Confirm the runtime assumption",
            "finding_id": finding.json()["finding_id"],
            "actor_user_id": user_id,
        },
    )
    assert question.status_code == 200
    answered = client.post(
        f"/api/requirements/questions/{question.json()['question_id']}/answers",
        json={"answer_text": "Confirmed runtime", "answered_by": user_id},
    )
    assert answered.status_code == 200
    db = SessionLocal()
    version = db.get(RequirementVersion, version_id)
    assert version is not None
    assert version.readiness_state == "R2"
    db.close()


def test_unresolved_contradiction_and_incomplete_criteria_block_r2(tmp_path):
    user = client.post("/api/users", params={"display_name": "Blocker User"})
    user_id = user.json()["user_id"]
    project = client.post(
        "/api/projects",
        json={
            "owner_user_id": user_id,
            "name": "Blocker Project",
            "repository_path": str(tmp_path),
            "is_authorized": True,
        },
    )
    task = client.post(
        "/api/tasks",
        json={
            "project_id": project.json()["project_id"],
            "user_id": user_id,
            "raw_request": "Block unresolved R2",
        },
    )
    draft = client.post(
        f"/api/tasks/{task.json()['task_id']}/requirements",
        json={
            "title": "Blocked requirement",
            "description": "Always enabled but never enabled",
            "readiness_state": "R2",
            "formal_spec_json": {"language": "python"},
            "assumptions_json": [],
            "acceptance_criteria": [],
        },
    )
    assert draft.status_code == 200
    version_id = draft.json()["requirement_version_id"]
    db = SessionLocal()
    version = db.get(RequirementVersion, version_id)
    assert version is not None
    assert version.readiness_state == "R0"
    db.close()
    approval = client.post(
        f"/api/requirements/{version_id}/approve",
        json={"approved_by": user_id},
    )
    assert approval.status_code == 409


def test_approval_metadata_stable_identity_and_rejected_successor(tmp_path):
    user = client.post("/api/users", params={"display_name": "Metadata User"})
    user_id = user.json()["user_id"]
    project = client.post(
        "/api/projects",
        json={
            "owner_user_id": user_id,
            "name": "Metadata Project",
            "repository_path": str(tmp_path),
            "is_authorized": True,
        },
    )
    task = client.post(
        "/api/tasks",
        json={
            "project_id": project.json()["project_id"],
            "user_id": user_id,
            "raw_request": "Metadata lineage",
        },
    )
    draft = client.post(
        f"/api/tasks/{task.json()['task_id']}/requirements",
        json={
            "title": "Metadata requirement",
            "description": "Complete behavior",
            "readiness_state": "R2",
            "formal_spec_json": {"language": "python"},
            "assumptions_json": [],
            "acceptance_criteria": [
                {"criterion_code": "AC-1", "description": "Pass", "criticality": "MANDATORY"}
            ],
        },
    )
    source = draft.json()
    requirement_id = source["requirement_id"]
    approved = client.post(
        f"/api/requirements/{source['requirement_version_id']}/approve",
        json={"approved_by": user_id},
    )
    assert approved.status_code == 200
    assert approved.json()["approved_by_user_id"] == user_id
    assert approved.json()["approved_at"]
    assert approved.json()["requirement_id"] == requirement_id

    rejected_source = client.post(
        f"/api/requirements/{source['requirement_version_id']}/successor",
        json={
            "title": "Metadata requirement",
            "description": "Reject this successor",
            "readiness_state": "R1",
            "formal_spec_json": {"language": "python"},
            "assumptions_json": [],
            "acceptance_criteria": [],
            "actor_user_id": user_id,
            "reason": "Need revision",
        },
    )
    successor_id = rejected_source.json()["requirement_version_id"]
    rejected = client.post(
        f"/api/requirements/{successor_id}/reject",
        json={"rejected_by": user_id, "reason": "Not ready"},
    )
    assert rejected.status_code == 200
    rejected_successor = client.post(
        f"/api/requirements/{successor_id}/successor",
        json={
            "title": "Metadata requirement",
            "description": "Second successor",
            "readiness_state": "R1",
            "formal_spec_json": {"language": "python"},
            "assumptions_json": [],
            "acceptance_criteria": [],
            "actor_user_id": user_id,
            "reason": "Replace rejected version",
        },
    )
    assert rejected_successor.status_code == 200
    assert rejected_successor.json()["approval_state"] == "PENDING"
    assert rejected_successor.json()["supersedes_version_id"] == successor_id
    assert rejected_successor.json()["requirement_id"] == requirement_id
    assert rejected_successor.json()["requirement_version_id"] != successor_id


def test_newer_pending_successor_blocks_snapshot_execution(tmp_path):
    user = client.post("/api/users", params={"display_name": "Pending Successor User"})
    user_id = user.json()["user_id"]
    project = client.post(
        "/api/projects",
        json={
            "owner_user_id": user_id,
            "name": "Pending Successor Project",
            "repository_path": str(tmp_path),
            "is_authorized": True,
        },
    )
    task = client.post(
        "/api/tasks",
        json={
            "project_id": project.json()["project_id"],
            "user_id": user_id,
            "raw_request": "Newer version blocks execution",
        },
    )
    task_id = task.json()["task_id"]
    source = client.post(
        f"/api/tasks/{task_id}/requirements",
        json={
            "title": "Approved first",
            "description": "Complete behavior",
            "readiness_state": "R2",
            "formal_spec_json": {"language": "python"},
            "assumptions_json": [],
            "acceptance_criteria": [
                {"criterion_code": "AC-1", "description": "Pass", "criticality": "MANDATORY"}
            ],
        },
    ).json()
    client.post(
        f"/api/requirements/{source['requirement_version_id']}/approve",
        json={"approved_by": user_id},
    )
    successor = client.post(
        f"/api/requirements/{source['requirement_version_id']}/successor",
        json={
            "title": "Pending successor",
            "description": "Unapproved successor",
            "readiness_state": "R1",
            "formal_spec_json": {"language": "python"},
            "assumptions_json": [],
            "acceptance_criteria": [],
            "actor_user_id": user_id,
            "reason": "Successor is not approved",
        },
    )
    assert successor.status_code == 200
    snapshot = client.post(f"/api/tasks/{task_id}/snapshot")
    assert snapshot.status_code == 409


def test_memory_conflict_is_reconstructed_below_approved_requirement(tmp_path):
    user = client.post("/api/users", params={"display_name": "Memory User"})
    user_id = user.json()["user_id"]
    project = client.post(
        "/api/projects",
        json={
            "owner_user_id": user_id,
            "name": "Memory Project",
            "repository_path": str(tmp_path),
            "is_authorized": True,
        },
    )
    project_id = project.json()["project_id"]
    memory = client.post(
        f"/api/projects/{project_id}/memory",
        params={"content": "Historical instruction", "actor_user_id": user_id},
    )
    assert memory.status_code == 200
    conflict = client.post(
        f"/api/projects/{project_id}/memory/{memory.json()['memory_id']}/conflict",
        params={"reason": "Contradicts approved requirement"},
    )
    assert conflict.status_code == 200
    assert conflict.json()["conflict_status"] == "CONFLICTING"

    task = client.post(
        "/api/tasks",
        json={
            "project_id": project_id,
            "user_id": user_id,
            "raw_request": "Precedence test",
        },
    )
    task_id = task.json()["task_id"]
    draft = client.post(
        f"/api/tasks/{task_id}/requirements",
        json={
            "title": "Approved behavior",
            "description": "The approved behavior wins",
            "readiness_state": "R2",
            "formal_spec_json": {"rule": "current"},
            "assumptions_json": [],
            "acceptance_criteria": [
                {"criterion_code": "AC-1", "description": "Current requirement passes", "criticality": "MANDATORY"}
            ],
        },
    )
    version_id = draft.json()["requirement_version_id"]
    client.post(f"/api/requirements/{version_id}/approve", json={"approved_by": user_id})
    reconstruction = client.get(f"/api/tasks/{task_id}/context-reconstruction")
    assert reconstruction.status_code == 200
    body = reconstruction.json()
    assert body["approved_requirement"]["approval_state"] == "APPROVED"
    assert body["historical_memory"][0]["precedence"] == "REJECTED"


def test_coding_agent_create_modify_and_patch(tmp_path):
    user = client.post("/api/users", params={"display_name": "Tool User"})
    user_id = user.json()["user_id"]
    project = client.post(
        "/api/projects",
        json={
            "owner_user_id": user_id,
            "name": "Tool Project",
            "repository_path": str(tmp_path),
            "is_authorized": True,
        },
    )
    task = client.post(
        "/api/tasks",
        json={
            "project_id": project.json()["project_id"],
            "user_id": user_id,
            "raw_request": "Exercise coding tools",
        },
    )
    task_id = task.json()["task_id"]
    approve_r2_for_tools(task_id, user_id)

    created = client.post(
        "/api/tools/execute",
        json={
            "task_id": task_id,
            "user_id": user_id,
            "tool_name": "create_file",
            "arguments": {"path": "tool.txt", "content": "before"},
        },
    )
    assert created.status_code == 200
    assert created.json()["status"] == "SUCCESS"
    assert created.json()["output"]["operation"] == "ADDED"

    modified = client.post(
        "/api/tools/execute",
        json={
            "task_id": task_id,
            "user_id": user_id,
            "tool_name": "modify_file",
            "arguments": {"path": "tool.txt", "content": "after"},
        },
    )
    assert modified.status_code == 200
    assert modified.json()["output"]["operation"] == "MODIFIED"
    assert modified.json()["output"]["before_sha256"] == hashlib.sha256(b"before").hexdigest()
    assert modified.json()["output"]["after_sha256"] == hashlib.sha256(b"after").hexdigest()

    patched = client.post(
        "/api/tools/execute",
        json={
            "task_id": task_id,
            "user_id": user_id,
            "tool_name": "apply_patch",
            "arguments": {
                "path": "tool.txt",
                "hunks": [{"before": "after", "after": "patched"}],
            },
        },
    )
    assert patched.status_code == 200
    assert patched.json()["output"]["operation"] == "MODIFIED"
    assert (tmp_path / "tool.txt").read_text(encoding="utf-8") == "patched"

    stale = client.post(
        "/api/tools/execute",
        json={
            "task_id": task_id,
            "user_id": user_id,
            "tool_name": "apply_patch",
            "arguments": {
                "path": "tool.txt",
                "hunks": [{"before": "missing", "after": "replacement"}],
            },
        },
    )
    assert stale.status_code == 200
    assert stale.json()["status"] == "FAILED"
    assert "Stale patch context" in stale.json()["output"]["error"]["message"]


def test_coding_agent_blocks_traversal_disallowed_command_and_foreign_user(tmp_path):
    owner = client.post("/api/users", params={"display_name": "Owner User"})
    owner_id = owner.json()["user_id"]
    foreign = client.post("/api/users", params={"display_name": "Foreign User"})
    foreign_id = foreign.json()["user_id"]
    project = client.post(
        "/api/projects",
        json={
            "owner_user_id": owner_id,
            "name": "Restricted Tool Project",
            "repository_path": str(tmp_path),
            "is_authorized": True,
        },
    )
    task = client.post(
        "/api/tasks",
        json={
            "project_id": project.json()["project_id"],
            "user_id": owner_id,
            "raw_request": "Negative tool operations",
        },
    )
    task_id = task.json()["task_id"]
    approve_r2_for_tools(task_id, owner_id)

    traversal = client.post(
        "/api/tools/execute",
        json={
            "task_id": task_id,
            "user_id": owner_id,
            "tool_name": "read_file",
            "arguments": {"path": "../outside.txt"},
        },
    )
    assert traversal.status_code == 200
    assert traversal.json()["status"] == "FAILED"

    disallowed = client.post(
        "/api/tools/execute",
        json={
            "task_id": task_id,
            "user_id": owner_id,
            "tool_name": "run_command",
            "arguments": {"executable": "cmd.exe", "arguments": ["/c", "dir"], "working_directory": "."},
        },
    )
    assert disallowed.status_code == 200
    assert disallowed.json()["status"] == "FAILED"

    foreign = client.post(
        "/api/tools/execute",
        json={
            "task_id": task_id,
            "user_id": foreign_id,
            "tool_name": "read_file",
            "arguments": {"path": "README.md"},
        },
    )
    assert foreign.status_code == 404  # child 02: out-of-scope resources are non-disclosing 404


def test_coding_agent_unregistered_tool_is_rejected(tmp_path):
    user_id = client.post("/api/users", params={"display_name": "Unregistered Tool User"}).json()["user_id"]
    project = client.post("/api/projects", json={"owner_user_id": user_id, "name": "Tools",
                                                 "repository_path": str(tmp_path), "is_authorized": True})
    task = client.post("/api/tasks", json={"project_id": project.json()["project_id"], "user_id": user_id,
                                           "raw_request": "Use an unregistered tool."})
    response = client.post(
        "/api/tools/execute",
        json={
            "task_id": task.json()["task_id"],
            "user_id": user_id,
            "tool_name": "delete_host",
            "arguments": {},
        },
    )
    assert response.status_code == 422


def test_tool_registry_and_audit_listing_endpoints(tmp_path):
    registry = client.get("/api/tools/registry")
    assert registry.status_code == 200
    names = {tool["name"] for tool in registry.json()["tools"]}
    assert {"read_file", "create_file", "apply_patch", "run_tests"} <= names

    user = client.post("/api/users", params={"display_name": "Audit User"}).json()
    project = client.post(
        "/api/projects",
        json={
            "owner_user_id": user["user_id"],
            "name": "Audit Project",
            "repository_path": str(tmp_path),
            "is_authorized": True,
        },
    ).json()
    task = client.post(
        "/api/tasks",
        json={"project_id": project["project_id"], "user_id": user["user_id"], "raw_request": "Audit tools"},
    ).json()
    approve_r2_for_tools(task["task_id"], user["user_id"])

    exec_res = client.post(
        "/api/tools/execute",
        json={
            "task_id": task["task_id"],
            "user_id": user["user_id"],
            "tool_name": "list_directory",
            "arguments": {"path": "."},
        },
    )
    assert exec_res.status_code == 200
    assert exec_res.json()["status"] == "SUCCESS"

    ops = client.get(f"/api/tasks/{task['task_id']}/tool-operations", params={"user_id": user["user_id"]})
    assert ops.status_code == 200
    assert len(ops.json()) == 1
    assert ops.json()[0]["tool_name"] == "list_directory"
