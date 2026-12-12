# ruff: noqa: F811  (the shared ctx fixture is imported, so test parameters shadow it by design)
"""Child 05 acceptance: PRE snapshot approval binds the exact root hash; stale/corrupt never authorize."""
from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from src.st_app import snapshots as s
from src.st_app.database import SessionLocal
from src.st_app.harness import approved_baseline
from src.st_app.models import ProjectSnapshot, Requirement, RequirementVersion, utcnow
from src.st_app.services import snapshot_directory
from tests.integration.test_context_retrieval import ctx  # noqa: F401


def capture(ctx) -> str:
    with SessionLocal() as db:
        version_id = db.scalar(select(RequirementVersion.requirement_version_id).join(Requirement)
                               .where(Requirement.task_id == ctx["task_id"]))
        root, items = snapshot_directory(Path(ctx["root"]), ctx["project_id"])
        manifest = {"items": items, "requirement_document": {"requirement_version_id": version_id}}
        snap = ProjectSnapshot(task_id=ctx["task_id"], snapshot_kind="PRE", snapshot_hash=root, manifest_json=manifest,
                               status="AWAITING_APPROVAL", manifest_hash=s.manifest_hash(manifest))
        db.add(snap)
        db.commit()
        return snap.project_snapshot_id


def test_approval_requires_owner_and_exact_root_hash_then_authorizes(ctx):
    snapshot_id = capture(ctx)
    with SessionLocal() as db:
        snap = db.get(ProjectSnapshot, snapshot_id)
        with pytest.raises(s.SnapshotError) as exc:
            s.approve(db, snap, user_id=ctx["owner"], role="MEMBER", expected_root_hash=snap.snapshot_hash)
        assert exc.value.code == "FORBIDDEN"
        with pytest.raises(s.SnapshotError) as exc:
            s.approve(db, snap, user_id=ctx["owner"], role="OWNER", expected_root_hash="0" * 64)
        assert exc.value.code == "ROOT_HASH_MISMATCH"
        s.approve(db, snap, user_id=ctx["owner"], role="OWNER", expected_root_hash=snap.snapshot_hash)
        db.commit()
        _version, current = approved_baseline(db, ctx["task_id"])
        assert current.project_snapshot_id == snapshot_id  # newest approved snapshot is the baseline


def test_workspace_change_before_approval_makes_it_stale(ctx):
    snapshot_id = capture(ctx)
    (ctx["root"] / "src" / "auth.py").write_text("# changed\n")
    with SessionLocal() as db:
        snap = db.get(ProjectSnapshot, snapshot_id)
        with pytest.raises(s.SnapshotError) as exc:
            s.approve(db, snap, user_id=ctx["owner"], role="OWNER", expected_root_hash=snap.snapshot_hash)
        assert exc.value.code == "STALE"
        db.commit()
        assert db.get(ProjectSnapshot, snapshot_id).status == "STALE"


def test_superseded_requirement_stales_approved_snapshot(ctx):
    with SessionLocal() as db:
        requirement_id = db.scalar(select(Requirement.requirement_id).where(Requirement.task_id == ctx["task_id"]))
        db.add(RequirementVersion(requirement_id=requirement_id, version_no=2, readiness_state="R2",
                                  approval_state="APPROVED", description="v2", requirement_hash="e" * 64,
                                  approved_at=utcnow(), approved_by_user_id=ctx["owner"]))
        db.flush()
        assert approved_baseline(db, ctx["task_id"])[1] is None  # bound to v1: no longer authorizes
        assert len(s.mark_stale_if_superseded(db, ctx["task_id"])) == 1
        db.commit()


def test_snapshot_content_is_immutable_and_approved_cannot_be_reopened(ctx):
    with SessionLocal() as db:
        snap = db.scalar(select(ProjectSnapshot).where(ProjectSnapshot.task_id == ctx["task_id"]))
        for statement in ("UPDATE project_snapshot SET manifest_json = '{}' WHERE project_snapshot_id = :i",
                          "UPDATE project_snapshot SET status = 'AWAITING_APPROVAL' WHERE project_snapshot_id = :i",
                          "DELETE FROM project_snapshot WHERE project_snapshot_id = :i"):
            with pytest.raises(DBAPIError, match="immutable|only become"):
                db.execute(text(statement), {"i": snap.project_snapshot_id})
            db.rollback()


def test_baseline_health_records_preexisting_state(ctx):
    snapshot_id = capture(ctx)
    with SessionLocal() as db:
        snap = db.get(ProjectSnapshot, snapshot_id)
        with pytest.raises(s.SnapshotError):
            s.run_baseline_health(db, snap, ["git", "status"])
        health = s.run_baseline_health(db, snap, ["python", "-c", "raise SystemExit(3)"], timeout=60)
        assert health["status"] == "FAIL" and health["exit_code"] == 3
        db.commit()
