"""PRE/POST snapshot lifecycle (child 05).

REQUESTED -> CAPTURING -> CAPTURED -> AWAITING_APPROVAL -> APPROVED; alternates STALE, REJECTED, FAILED,
CORRUPT, PARTIAL. Only an APPROVED PRE snapshot whose bound requirement is still the current approved
version, whose manifest still hashes to its recorded value and whose root hash the approver named
exactly, authorizes protected execution. Approval re-captures the workspace: if bytes changed since
capture the snapshot is STALE and a successor capture is required (never overwritten).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import (
    Project,
    ProjectSnapshot,
    Requirement,
    RequirementVersion,
    Task,
    utcnow,
)
from .sandbox import run_sandbox
from .services import snapshot_directory

BASELINE_EXECUTABLES = {"pytest", "python", "python.exe", "npm"}


class SnapshotError(Exception):
    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code, self.status = code, status


def manifest_hash(manifest: dict) -> str:
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _current_approved_requirement(db: Session, task_id: str) -> RequirementVersion | None:
    return db.execute(select(RequirementVersion).join(Requirement).where(
        Requirement.task_id == task_id, RequirementVersion.approval_state == "APPROVED")
        .order_by(RequirementVersion.approved_at.desc(), RequirementVersion.version_no.desc()).limit(1)).scalar()


def bound_requirement_id(snapshot: ProjectSnapshot) -> str | None:
    return ((snapshot.manifest_json or {}).get("requirement_document") or {}).get("requirement_version_id")


def current_pre_snapshot(db: Session, task_id: str) -> ProjectSnapshot | None:
    """The latest APPROVED PRE snapshot that is still current (requirement unchanged, manifest intact)."""
    snapshot = db.scalar(select(ProjectSnapshot).where(ProjectSnapshot.task_id == task_id,
                                                       ProjectSnapshot.snapshot_kind == "PRE",
                                                       ProjectSnapshot.status == "APPROVED")
                         .order_by(ProjectSnapshot.captured_at.desc()).limit(1))
    if snapshot is None:
        return None
    requirement = _current_approved_requirement(db, task_id)
    bound = bound_requirement_id(snapshot)
    if requirement is None or (bound is not None and bound != requirement.requirement_version_id):
        return None
    if snapshot.manifest_hash != manifest_hash(snapshot.manifest_json or {}):
        return None
    return snapshot


def mark_stale_if_superseded(db: Session, task_id: str) -> list[str]:
    """A newly approved successor requirement makes older approved PRE snapshots STALE."""
    requirement = _current_approved_requirement(db, task_id)
    changed = []
    for snapshot in db.scalars(select(ProjectSnapshot).where(ProjectSnapshot.task_id == task_id,
                                                             ProjectSnapshot.snapshot_kind == "PRE",
                                                             ProjectSnapshot.status.in_(("APPROVED", "AWAITING_APPROVAL",
                                                                                         "CAPTURED")))).all():
        bound = bound_requirement_id(snapshot)
        if requirement is None or (bound is not None and bound != requirement.requirement_version_id):
            snapshot.status, snapshot.status_reason = "STALE", "requirement superseded"
            changed.append(snapshot.project_snapshot_id)
    db.flush()
    return changed


def verify_integrity(db: Session, snapshot: ProjectSnapshot) -> bool:
    if snapshot.manifest_hash is None:
        return True  # legacy capture without a recorded manifest hash: nothing to compare (cannot be approved)
    if snapshot.manifest_hash != manifest_hash(snapshot.manifest_json or {}):
        snapshot.status, snapshot.status_reason = "CORRUPT", "manifest hash mismatch"
        db.flush()
        return False
    return True


def run_baseline_health(db: Session, snapshot: ProjectSnapshot, command: list[str], *, timeout: int = 300) -> dict:
    """Run the project's baseline checks on the captured workspace so pre-existing failures are recorded
    (and not later attributed to the change). The result is evidence, not a gate."""
    if snapshot.snapshot_kind != "PRE" or snapshot.status not in ("CAPTURED", "AWAITING_APPROVAL"):
        raise SnapshotError("INVALID_STATE", "baseline health runs on a captured PRE snapshot before approval")
    if not command or command[0] not in BASELINE_EXECUTABLES:
        raise SnapshotError("COMMAND_NOT_ALLOWED", "baseline command must be pytest/python/npm", status=422)
    if any(any(t in arg for t in ("&&", "|", ";", "`", "$(", "\n")) for arg in command):
        raise SnapshotError("COMMAND_NOT_ALLOWED", "shell metacharacters are not allowed", status=422)
    task = db.get_one(Task, snapshot.task_id)
    project = db.get_one(Project, task.project_id)
    result = run_sandbox(command, Path(project.repository_path), timeout=timeout)
    health = {"status": "PASS" if result["returncode"] == 0 else "FAIL", "command": command,
              "exit_code": result["returncode"], "isolation_level": result["isolation_level"],
              "stdout_sha256": hashlib.sha256(result["stdout"].encode()).hexdigest(),
              "stderr_sha256": hashlib.sha256(result["stderr"].encode()).hexdigest(),
              "stdout_tail": result["stdout"][-2000:], "ran_at": utcnow().isoformat()}
    snapshot.baseline_health = health
    db.flush()
    return health


def request_approval(db: Session, snapshot: ProjectSnapshot) -> ProjectSnapshot:
    if snapshot.status != "CAPTURED" or snapshot.snapshot_kind != "PRE":
        raise SnapshotError("INVALID_STATE", f"snapshot is {snapshot.status}")
    snapshot.manifest_hash = snapshot.manifest_hash or manifest_hash(snapshot.manifest_json or {})
    snapshot.status = "AWAITING_APPROVAL"
    db.flush()
    return snapshot


def approve(db: Session, snapshot: ProjectSnapshot, *, user_id: str, role: str, expected_root_hash: str) -> ProjectSnapshot:
    if role not in ("OWNER", "ADMIN"):
        raise SnapshotError("FORBIDDEN", "only OWNER/ADMIN approve a PRE snapshot", status=403)
    if snapshot.snapshot_kind != "PRE":
        raise SnapshotError("INVALID_STATE", "POST snapshots are evidence and are never approved")
    if snapshot.status == "CAPTURED":
        request_approval(db, snapshot)
    if snapshot.status != "AWAITING_APPROVAL":
        raise SnapshotError("INVALID_STATE", f"snapshot is {snapshot.status}")
    if expected_root_hash != snapshot.snapshot_hash:
        raise SnapshotError("ROOT_HASH_MISMATCH", "approval must name the exact captured root hash", status=422)
    if not verify_integrity(db, snapshot):
        raise SnapshotError("CORRUPT", "snapshot manifest failed integrity verification")
    requirement = _current_approved_requirement(db, snapshot.task_id)
    bound = bound_requirement_id(snapshot)
    if requirement is None or (bound is not None and bound != requirement.requirement_version_id):
        snapshot.status, snapshot.status_reason = "STALE", "requirement changed since capture"
        db.flush()
        raise SnapshotError("STALE", "requirement changed since capture; capture a successor snapshot")
    task = db.get_one(Task, snapshot.task_id)
    project = db.get_one(Project, task.project_id)
    live_root, _items = snapshot_directory(Path(project.repository_path), project.project_id)
    if live_root != snapshot.snapshot_hash:
        snapshot.status, snapshot.status_reason = "STALE", "workspace changed since capture"
        db.flush()
        raise SnapshotError("STALE", "workspace bytes changed since capture; capture a successor snapshot")
    snapshot.status, snapshot.status_reason = "APPROVED", None
    snapshot.approved_by_user_id, snapshot.approved_at = user_id, utcnow()
    db.flush()
    return snapshot


def reject(db: Session, snapshot: ProjectSnapshot, *, user_id: str, role: str, reason: str) -> ProjectSnapshot:
    if role not in ("OWNER", "ADMIN"):
        raise SnapshotError("FORBIDDEN", "only OWNER/ADMIN reject a PRE snapshot", status=403)
    if snapshot.status not in ("CAPTURED", "AWAITING_APPROVAL"):
        raise SnapshotError("INVALID_STATE", f"snapshot is {snapshot.status}")
    snapshot.status, snapshot.status_reason = "REJECTED", f"{user_id}: {reason}"[:255]
    db.flush()
    return snapshot


def snapshot_view(snapshot: ProjectSnapshot) -> dict:
    manifest = snapshot.manifest_json or {}
    return {"project_snapshot_id": snapshot.project_snapshot_id, "task_id": snapshot.task_id,
            "kind": snapshot.snapshot_kind, "status": snapshot.status, "status_reason": snapshot.status_reason,
            "root_hash": snapshot.snapshot_hash, "manifest_hash": snapshot.manifest_hash,
            "requirement_version_id": bound_requirement_id(snapshot), "git_head": snapshot.git_head,
            "git_dirty": snapshot.git_dirty, "files": len(manifest.get("items", [])),
            "excluded": sum(1 for i in manifest.get("items", []) if isinstance(i, dict) and i.get("excluded")),
            "baseline_health": {k: v for k, v in (snapshot.baseline_health or {}).items() if k != "stdout_tail"},
            "approved_by_user_id": snapshot.approved_by_user_id,
            "approved_at": snapshot.approved_at.isoformat() if snapshot.approved_at else None,
            "captured_at": snapshot.captured_at.isoformat()}
