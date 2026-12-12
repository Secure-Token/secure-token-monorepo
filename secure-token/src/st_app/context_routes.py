"""Child 03 / 14 APIs: repository index, memory v2 (project + private), context packets, retrieval metrics.

Authorization is server-side: project routes resolve membership in enforce_core_access; private memory
is reachable only by its owner and its routes deliberately avoid the project-resolving `memory_id` name.
Packet bodies are returned only to the task owner, OWNER/ADMIN; everyone else gets manifest metadata.
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .authz import Principal, current_principal, require_project_role
from .context_models import ContextPacket, RetrievalItem, RetrievalRun
from .context_service import (
    MEMORY_KINDS_SHARED,
    ContextError,
    PacketRequest,
    build_context_packet,
    create_memory,
    index_repository,
    memory_view,
    read_artifact_bytes,
    resolve_memory_conflict,
    retrieval_metrics,
    revise_memory,
)
from .database import get_db
from .models import MemoryEntry, Task

router = APIRouter()
READERS = ("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")
WRITERS = ("OWNER", "ADMIN", "MEMBER")
STATUS = {"NOT_FOUND": 404, "FORBIDDEN": 403, "CONFLICT": 409, "PRIVATE_SCOPE": 422, "PROJECT_REQUIRED": 422,
          "SECRET_DETECTED": 422, "NOT_ACTIVE": 409, "REPOSITORY_UNAVAILABLE": 409, "INTEGRITY_FAILURE": 500,
          "UNAVAILABLE": 410}


def _fail(error: ContextError):
    raise HTTPException(STATUS.get(error.code, 400), f"{error.code}: {error}")


class MemoryIn(BaseModel):
    content: str = Field(min_length=1, max_length=20000)
    memory_kind: str = "PROJECT_FACT"
    subject_key: str | None = Field(default=None, max_length=160)
    change_reason: str = Field(default="created", max_length=500)
    source_refs: list = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0, le=1)
    valid_to: datetime | None = None


class MemoryRevision(BaseModel):
    expected_version_no: int
    content: str = Field(min_length=1, max_length=20000)
    change_reason: str = Field(min_length=1, max_length=500)
    valid_to: datetime | None = None


class ConflictResolution(BaseModel):
    subject_key: str
    winner_memory_id: str
    reason: str = Field(min_length=1, max_length=1000)


class PacketIn(BaseModel):
    stage: str = Field(max_length=32)
    query: str = Field(min_length=1, max_length=4000)
    locality: str = Field(default="CENTRAL", pattern="^(CENTRAL|LOCAL)$")
    model_context_window: int = Field(default=128000, ge=1024)
    explicit_paths: list[str] = Field(default_factory=list, max_length=50)
    planner_justification: str | None = Field(default=None, max_length=2000)
    token_budget: int | None = Field(default=None, ge=256)
    prompt_template_version: str = "core-v1"
    model_key: str = "unspecified"


# ------------------------------------------------------------------ index
@router.post("/api/v1/projects/{project_id}/index")
def reindex(project_id: str, commit_sha: str | None = None,
            principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "MEMBER")),
            db: Session = Depends(get_db)):
    try:
        summary = index_repository(db, project_id, actor_type="USER", actor_id=principal.user_id, commit_sha=commit_sha)
    except ContextError as error:
        _fail(error)
    db.commit()
    return summary


# ------------------------------------------------------------------ project memory
@router.get("/api/v1/projects/{project_id}/memories")
def list_memories(project_id: str, principal: Principal = Depends(require_project_role(*READERS)),
                  db: Session = Depends(get_db)):
    rows = db.scalars(select(MemoryEntry).where(MemoryEntry.project_id == project_id, MemoryEntry.scope == "PROJECT")
                      .order_by(MemoryEntry.created_at.desc())).all()
    return [memory_view(db, row) for row in rows]


@router.post("/api/v1/projects/{project_id}/memories", status_code=201)
def add_memory(project_id: str, body: MemoryIn, principal: Principal = Depends(require_project_role(*WRITERS)),
               db: Session = Depends(get_db)):
    if body.memory_kind not in MEMORY_KINDS_SHARED:
        raise HTTPException(422, "memory_kind not allowed for project memory (PRIVATE_USER uses /api/v1/me/memories)")
    if body.memory_kind == "DECISION" and principal.project_role not in ("OWNER", "ADMIN"):
        raise HTTPException(403, "FORBIDDEN: only OWNER/ADMIN record project decisions")
    try:
        entry = create_memory(db, actor_type="USER", actor_id=principal.user_id, project_id=project_id,
                              content=body.content, memory_kind=body.memory_kind, subject_key=body.subject_key,
                              change_reason=body.change_reason, source_refs=body.source_refs,
                              confidence=body.confidence, valid_to=body.valid_to)
    except ContextError as error:
        _fail(error)
    db.commit()
    return memory_view(db, entry)


@router.post("/api/v1/memories/{memory_id}/revisions")
def revise(memory_id: str, body: MemoryRevision, principal: Principal = Depends(require_project_role(*WRITERS)),
           db: Session = Depends(get_db)):
    entry = db.get_one(MemoryEntry, memory_id)
    if entry.memory_kind == "DECISION" and principal.project_role not in ("OWNER", "ADMIN"):
        raise HTTPException(403, "FORBIDDEN: only OWNER/ADMIN revise project decisions")
    try:
        revise_memory(db, memory_id, expected_version_no=body.expected_version_no, content=body.content,
                      actor_type="USER", actor_id=principal.user_id, change_reason=body.change_reason,
                      valid_to=body.valid_to)
    except ContextError as error:
        db.rollback()
        _fail(error)
    db.commit()
    return memory_view(db, db.get_one(MemoryEntry, memory_id))


@router.post("/api/v1/projects/{project_id}/memories/resolve-conflict")
def resolve_conflict(project_id: str, body: ConflictResolution,
                     principal: Principal = Depends(require_project_role("OWNER", "ADMIN")),
                     db: Session = Depends(get_db)):
    try:
        resolve_memory_conflict(db, project_id, body.subject_key, body.winner_memory_id,
                                resolver_user_id=principal.user_id, reason=body.reason)
    except ContextError as error:
        _fail(error)
    db.commit()
    return {"resolved": body.subject_key, "winner_memory_id": body.winner_memory_id}


# ------------------------------------------------------------------ private memory (owner only, no project)
@router.get("/api/v1/me/memories")
def my_memories(principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    rows = db.scalars(select(MemoryEntry).where(MemoryEntry.scope == "PRIVATE",
                                                MemoryEntry.owner_user_id == principal.user_id)
                      .order_by(MemoryEntry.created_at.desc())).all()
    return [memory_view(db, row) for row in rows]


@router.post("/api/v1/me/memories", status_code=201)
def add_my_memory(body: MemoryIn, principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    try:
        entry = create_memory(db, actor_type="USER", actor_id=principal.user_id, content=body.content,
                              memory_kind="PRIVATE_USER", change_reason=body.change_reason, valid_to=body.valid_to)
    except ContextError as error:
        _fail(error)
    db.commit()
    return memory_view(db, entry)


@router.post("/api/v1/me/memories/{private_memory_id}/revisions")
def revise_my_memory(private_memory_id: str, body: MemoryRevision, principal: Principal = Depends(current_principal),
                     db: Session = Depends(get_db)):
    entry = db.get(MemoryEntry, private_memory_id)
    if entry is None or entry.scope != "PRIVATE" or entry.owner_user_id != principal.user_id:
        raise HTTPException(404, "NOT_FOUND")  # never confirm another user's private memory exists
    try:
        revise_memory(db, private_memory_id, expected_version_no=body.expected_version_no, content=body.content,
                      actor_type="USER", actor_id=principal.user_id, change_reason=body.change_reason,
                      valid_to=body.valid_to)
    except ContextError as error:
        db.rollback()
        _fail(error)
    db.commit()
    return memory_view(db, db.get_one(MemoryEntry, private_memory_id))


# ------------------------------------------------------------------ context packets
def _may_read_body(principal: Principal, task: Task) -> bool:
    return principal.project_role in ("OWNER", "ADMIN") or task.user_id == principal.user_id


@router.post("/api/v1/tasks/{task_id}/context-packets", status_code=201)
def create_packet(task_id: str, body: PacketIn, principal: Principal = Depends(require_project_role(*WRITERS)),
                  db: Session = Depends(get_db)):
    task = db.get_one(Task, task_id)  # route guard already resolved task_id to a project the caller belongs to
    if not _may_read_body(principal, task):
        raise HTTPException(403, "FORBIDDEN: only the task owner or a project OWNER/ADMIN builds packets")
    try:
        result = build_context_packet(db, PacketRequest(task_id=task_id, actor_type="USER", actor_id=principal.user_id,
                                                        **body.model_dump()))
    except ContextError as error:
        _fail(error)
    db.commit()
    if result["status"] == "BLOCKED":
        raise HTTPException(409, {"code": result["blocked_reason"], "retrieval_run_id": result["retrieval_run_id"]})
    return result


@router.get("/api/v1/tasks/{task_id}/context-packets")
def list_packets(task_id: str, principal: Principal = Depends(require_project_role(*READERS)),
                 db: Session = Depends(get_db)):
    rows = db.scalars(select(ContextPacket).where(ContextPacket.task_id == task_id)
                      .order_by(ContextPacket.created_at.desc())).all()
    return [{"context_packet_id": p.context_packet_id, "stage": p.stage, "locality": p.locality,
             "token_estimate": p.token_estimate, "token_budget": p.token_budget, "packet_hash": p.packet_hash,
             "requirement_hash": p.requirement_hash, "snapshot_hash": p.snapshot_hash,
             "policy_version": p.retrieval_policy_version, "items": len(p.manifest.get("items", [])),
             "created_at": p.created_at.isoformat()} for p in rows]


@router.get("/api/v1/tasks/{task_id}/context-packets/{context_packet_id}")
def get_packet(task_id: str, context_packet_id: str, principal: Principal = Depends(require_project_role(*READERS)),
               db: Session = Depends(get_db)):
    packet = db.get(ContextPacket, context_packet_id)
    if packet is None or packet.task_id != task_id:
        raise HTTPException(404, "NOT_FOUND")
    task = db.get_one(Task, task_id)  # route guard already resolved task_id to a project the caller belongs to
    run = db.get_one(RetrievalRun, packet.retrieval_run_id)
    items = db.scalars(select(RetrievalItem).where(RetrievalItem.retrieval_run_id == run.retrieval_run_id)
                       .order_by(RetrievalItem.ordinal)).all()
    view = {"context_packet_id": packet.context_packet_id, "manifest": packet.manifest,
            "token_estimate": packet.token_estimate, "token_budget": packet.token_budget,
            "packet_hash": packet.packet_hash, "retrieval": [
                {"ordinal": i.ordinal, "source_type": i.source_type, "source_id": i.source_id, "locator": i.locator,
                 "included": i.included, "selection_reason": i.selection_reason,
                 "exclusion_reason": i.exclusion_reason, "scores": i.scores, "freshness": i.freshness_status,
                 "tokens": i.token_estimate} for i in items]}
    if _may_read_body(principal, task):
        view["text"] = read_artifact_bytes(db, packet.content_artifact_id, actor_type="USER",
                                           actor_id=principal.user_id, purpose="packet-view", authorized=True).decode()
        db.commit()
    return view


@router.get("/api/v1/projects/{project_id}/retrieval-metrics")
def project_retrieval_metrics(project_id: str, principal: Principal = Depends(require_project_role(*READERS)),
                              db: Session = Depends(get_db)):
    return retrieval_metrics(db, project_id)
