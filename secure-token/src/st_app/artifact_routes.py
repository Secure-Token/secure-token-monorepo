"""Child 07 APIs: selection manifest (inspect before generation), request/skip, accept, generate, accept, regenerate."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import artifacts as art
from .artifact_models import (
    ArtifactDecisionItem,
    ArtifactDecisionManifest,
    GeneratedArtifact,
)
from .authz import Principal, require_project_role
from .database import get_db
from .harness import HarnessError

router = APIRouter()
READERS = ("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")
WRITERS = ("OWNER", "ADMIN", "MEMBER")


class HashIn(BaseModel):
    hash: str = Field(min_length=64, max_length=64)


class ItemChange(BaseModel):
    artifact_type: str = Field(min_length=2, max_length=24)
    action: str = Field(pattern="^(REQUEST|SKIP)$")
    reason: str = Field(min_length=1, max_length=2000)


class RegenerateIn(BaseModel):
    reason: str = Field(min_length=1, max_length=255)


def _fail(db: Session, error: HarnessError):
    db.commit()  # keep discovered STALE/SUPERSEDED transitions
    raise HTTPException(error.status, f"{error.code}: {error}")


def _manifest(db: Session, task_id: str, manifest_id: str) -> ArtifactDecisionManifest:
    manifest = db.get(ArtifactDecisionManifest, manifest_id)
    if manifest is None or manifest.task_id != task_id:
        raise HTTPException(404, "NOT_FOUND")
    return manifest


def _artifact(db: Session, task_id: str, artifact_id: str) -> GeneratedArtifact:
    artifact = db.get(GeneratedArtifact, artifact_id)
    if artifact is None or artifact.task_id != task_id:
        raise HTTPException(404, "NOT_FOUND")
    return artifact


@router.post("/api/v1/tasks/{task_id}/artifact-manifests", status_code=201)
def propose(task_id: str, principal: Principal = Depends(require_project_role(*WRITERS)), db: Session = Depends(get_db)):
    try:
        manifest = art.propose_manifest(db, task_id, user_id=principal.user_id)
    except HarnessError as error:
        _fail(db, error)
    db.commit()
    return art.manifest_view(db, manifest)


@router.get("/api/v1/tasks/{task_id}/artifact-manifests")
def list_manifests(task_id: str, principal: Principal = Depends(require_project_role(*READERS)),
                   db: Session = Depends(get_db)):
    rows = db.scalars(select(ArtifactDecisionManifest).where(ArtifactDecisionManifest.task_id == task_id)
                      .order_by(ArtifactDecisionManifest.created_at.desc())).all()
    return [art.manifest_view(db, m) for m in rows]


@router.post("/api/v1/tasks/{task_id}/artifact-manifests/{manifest_id}/items")
def change_item(task_id: str, manifest_id: str, body: ItemChange,
                principal: Principal = Depends(require_project_role(*WRITERS)), db: Session = Depends(get_db)):
    _manifest(db, task_id, manifest_id)
    try:
        if body.action == "REQUEST":
            art.request_artifact(db, manifest_id, body.artifact_type, reason=body.reason)
        else:
            art.waive_artifact(db, manifest_id, body.artifact_type, user_id=principal.user_id,
                               role=principal.role, reason=body.reason)
    except HarnessError as error:
        db.rollback()
        _fail(db, error)
    db.commit()
    return art.manifest_view(db, db.get_one(ArtifactDecisionManifest, manifest_id))


@router.post("/api/v1/tasks/{task_id}/artifact-manifests/{manifest_id}/accept")
def accept_manifest(task_id: str, manifest_id: str, body: HashIn,
                    principal: Principal = Depends(require_project_role(*WRITERS)), db: Session = Depends(get_db)):
    manifest = _manifest(db, task_id, manifest_id)
    try:
        art.accept_manifest(db, manifest_id, user_id=principal.user_id, role=principal.role,
                            manifest_hash=body.hash)
    except HarnessError as error:
        _fail(db, error)
    db.commit()
    return art.manifest_view(db, manifest)


@router.post("/api/v1/tasks/{task_id}/artifact-manifests/{manifest_id}/generate", status_code=201)
def generate(task_id: str, manifest_id: str, principal: Principal = Depends(require_project_role(*WRITERS)),
             db: Session = Depends(get_db)):
    _manifest(db, task_id, manifest_id)
    items = db.scalars(select(ArtifactDecisionItem).where(ArtifactDecisionItem.manifest_id == manifest_id,
                                                          ArtifactDecisionItem.decision == "GENERATE")).all()
    try:
        rows = [art.generate_artifact(db, item, user_id=principal.user_id) for item in items]
    except HarnessError as error:
        db.rollback()
        _fail(db, error)
    db.commit()
    return [art.artifact_view(r) for r in rows]


@router.get("/api/v1/tasks/{task_id}/artifacts")
def list_artifacts(task_id: str, principal: Principal = Depends(require_project_role(*READERS)),
                   db: Session = Depends(get_db)):
    art.refresh_staleness(db, task_id)
    db.commit()
    rows = db.scalars(select(GeneratedArtifact).where(GeneratedArtifact.task_id == task_id)
                      .order_by(GeneratedArtifact.artifact_type, GeneratedArtifact.version_no)).all()
    return [art.artifact_view(r) for r in rows]


@router.get("/api/v1/tasks/{task_id}/artifacts/{artifact_id}")
def get_artifact(task_id: str, artifact_id: str, principal: Principal = Depends(require_project_role(*READERS)),
                 db: Session = Depends(get_db)):
    return art.artifact_view(_artifact(db, task_id, artifact_id), with_content=True)


@router.post("/api/v1/tasks/{task_id}/artifacts/{artifact_id}/accept")
def accept_artifact(task_id: str, artifact_id: str, body: HashIn,
                    principal: Principal = Depends(require_project_role(*WRITERS)), db: Session = Depends(get_db)):
    artifact = _artifact(db, task_id, artifact_id)
    try:
        art.accept_artifact(db, artifact, user_id=principal.user_id, role=principal.role,
                            content_hash=body.hash)
    except HarnessError as error:
        _fail(db, error)
    db.commit()
    return art.artifact_view(artifact)


@router.post("/api/v1/tasks/{task_id}/artifacts/{artifact_id}/regenerate", status_code=201)
def regenerate(task_id: str, artifact_id: str, body: RegenerateIn,
               principal: Principal = Depends(require_project_role(*WRITERS)), db: Session = Depends(get_db)):
    artifact = _artifact(db, task_id, artifact_id)
    try:
        row = art.regenerate(db, artifact, user_id=principal.user_id, reason=body.reason)
    except HarnessError as error:
        _fail(db, error)
    db.commit()
    return art.artifact_view(row)
