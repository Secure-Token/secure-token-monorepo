"""Seed an isolated schema for the browser journeys and serve the API on it.

Usage (started by playwright.config.ts): python e2e/serve.py --port 8765
Creates schema st_e2e_<hex>, four accounts (OWNER/ADMIN/MEMBER/VIEWER, no MFA, test-only password), a project on a
copy of tests/fixtures/bugfix-repo, and a DEBUG task whose PRE snapshot is approved and artifacts accepted, so the
Governance page can auto-plan. The schema is dropped on exit. Never point this at a real database.
"""
from __future__ import annotations

import argparse
import atexit
import json
import shutil
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.st_app.dev_db import isolated_database

PASSWORD = "E2e-only-Passw0rd!"  # test fixture credential for a throwaway schema


def seed(out: Path) -> dict:
    from src.st_app.database import SessionLocal, initialize_database
    from src.st_app.identity import add_owner_membership, create_account
    from src.st_app.identity_models import ProjectMembership
    from src.st_app.models import (
        AcceptanceCriterion,
        Project,
        ProjectSnapshot,
        Requirement,
        RequirementVersion,
        Task,
        utcnow,
    )
    from src.st_app.services import snapshot_directory
    from src.st_app.snapshots import manifest_hash
    from tests.integration.test_context_retrieval import accept_selected_artifacts

    initialize_database()
    repo = Path(tempfile.mkdtemp(prefix="st_e2e_repo_")) / "repo"
    shutil.copytree(ROOT / "tests" / "fixtures" / "bugfix-repo", repo)
    atexit.register(shutil.rmtree, repo.parent, True)
    tag = uuid4().hex[:6]
    users: dict[str, dict] = {}
    with SessionLocal() as db:
        for role in ("OWNER", "ADMIN", "MEMBER", "VIEWER"):
            email = f"{role.lower()}.{tag}@example.test"
            account = create_account(db, email, f"E2E {role.title()}", PASSWORD)
            users[role] = {"email": email, "user_id": account.user_id, "name": f"E2E {role.title()}"}
        project = Project(owner_user_id=users["OWNER"]["user_id"], name="Pager service", repository_path=str(repo),
                          is_authorized=True)
        db.add(project)
        db.flush()
        add_owner_membership(db, project, users["OWNER"]["user_id"])
        for role in ("ADMIN", "MEMBER", "VIEWER"):
            db.add(ProjectMembership(project_id=project.project_id, user_id=users[role]["user_id"], role=role,
                                     invited_by_user_id=users["OWNER"]["user_id"]))
        request = "The failing test shows an off-by-one: page_count drops the partial last page. Debug and fix it."
        task = Task(project_id=project.project_id, user_id=users["OWNER"]["user_id"], raw_request=request,
                    state="CREATED")
        db.add(task)
        db.flush()
        requirement = Requirement(task_id=task.task_id, stable_identifier="REQ-1", title="Fix page_count")
        db.add(requirement)
        db.flush()
        version = RequirementVersion(requirement_id=requirement.requirement_id, version_no=1, readiness_state="R2",
                                     approval_state="APPROVED", description=request,
                                     formal_spec_json={"task_category": "BUGFIX",
                                                       "verification_command": "python -m unittest discover -s tests -t ."},
                                     requirement_hash=uuid4().hex * 2, approved_at=utcnow(),
                                     approved_by_user_id=users["OWNER"]["user_id"])
        db.add(version)
        db.flush()
        db.add(AcceptanceCriterion(requirement_version_id=version.requirement_version_id, criterion_code="AC-1",
                                   description="all pager tests pass", criticality="MANDATORY"))
        root, items = snapshot_directory(repo, project.project_id)
        manifest = {"items": items, "requirement_document": {"requirement_version_id": version.requirement_version_id}}
        db.add(ProjectSnapshot(task_id=task.task_id, snapshot_kind="PRE", snapshot_hash=root, manifest_json=manifest,
                               manifest_hash=manifest_hash(manifest), status="APPROVED",
                               approved_by_user_id=users["OWNER"]["user_id"], approved_at=utcnow()))
        db.commit()
        accept_selected_artifacts(db, task.task_id, users["OWNER"]["user_id"])
        data = {"password": PASSWORD, "users": users, "project_id": project.project_id, "task_id": task.task_id,
                "task_request": request}
    out.write_text(json.dumps(data, indent=2))
    return data


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--out", default=str(ROOT / "e2e" / ".seed.json"))
    args = parser.parse_args()
    isolated_database()
    (ROOT / "e2e" / ".totp.json").unlink(missing_ok=True)  # secrets from a previous run belong to a dropped schema
    seed(Path(args.out))
    import uvicorn

    from src.st_app.main import app
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
