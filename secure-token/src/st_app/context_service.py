"""Versioned data, memory and token-efficient retrieval (child 03).

Invariants enforced here (and backed by DB constraints/triggers in f2a9c4d6e810):
- Bytes live in a content-addressed blob store, deduplicated only inside one (project|user, class)
  scope; every read re-verifies the SHA-256 and records an access event.
- Secret-bearing files are never indexed, never chunked and never placed in a packet.
- Memory content is versioned; history is never rewritten. Same-subject disagreement becomes
  CONFLICTING for *both* entries until a human resolves it (newest is not authoritative).
- PRIVATE memory has no project and is never a retrieval candidate for a project packet.
- Retrieval: ACL and staleness filters run *before* ranking; ranking v1 weights are fixed and
  versioned; packets respect stage caps and never drop the approved requirement or mandatory ACs.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from . import code_index
from .context_models import (
    ArtifactAccessEvent,
    ArtifactBlob,
    ArtifactRegistry,
    ContextChunk,
    ContextPacket,
    ContextPacketItem,
    MemoryVersion,
    RepositoryIndexFile,
    RetrievalCache,
    RetrievalItem,
    RetrievalRun,
)
from .identity import active_membership
from .models import (
    AcceptanceCriterion,
    MemoryEntry,
    Project,
    Requirement,
    RequirementVersion,
    Task,
    utcnow,
)
from .services import SECRET_PATTERN
from .usage import estimate_tokens

INDEX_VERSION = "idx-v1"
RETRIEVAL_POLICY_VERSION = "retrieval-v1"
TOKEN_METHOD = "utf8-bytes-div4"
RANK_WEIGHTS = {"path_symbol": 0.35, "lexical": 0.25, "authority_freshness": 0.20, "dependency": 0.10,
                "usefulness": 0.10}
CENTRAL_CAP, CENTRAL_COMPLEX_CAP, LOCAL_CAP = 8000, 12000, 4000
SECTION_SHARE = {"REQUIREMENT": 0.20, "DECISION": 0.10, "SOURCE": 0.50, "DEPENDENCY": 0.10, "TASK_STATE": 0.10}
CHUNK_TARGET, CHUNK_MAX = 700, 1000
MAX_INDEXED_FILE_BYTES = 512 * 1024
CACHE_TTL = timedelta(hours=24)
MEMORY_KINDS_SHARED = ("PROJECT_FACT", "DECISION", "PROCEDURAL", "SEMANTIC", "EPISODIC", "SUMMARY")
MEMORY_SECTION = {"DECISION": "DECISION", "EPISODIC": "TASK_STATE", "SUMMARY": "TASK_STATE"}
IGNORED_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".st_blobs",
                ".st_repositories", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
LANGUAGES = {".py": "python", ".ts": "typescript", ".tsx": "typescript", ".js": "javascript", ".jsx": "javascript",
             ".md": "markdown", ".json": "json", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml", ".sql": "sql",
             ".html": "html", ".css": "css", ".txt": "text", ".go": "go", ".rs": "rust", ".java": "java"}
SYMBOL_PATTERNS = {
    "python": re.compile(r"^(?:async\s+def|def|class)\s+([A-Za-z_]\w*)"),
    "typescript": re.compile(r"^(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function|class|interface|type|const)\s+([A-Za-z_$][\w$]*)"),
    "javascript": re.compile(r"^(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function|class|const)\s+([A-Za-z_$][\w$]*)"),
    "markdown": re.compile(r"^#{1,6}\s+(.+)"),
}
IMPORT_PATTERNS = (re.compile(r"^\s*from\s+([.\w]+)\s+import"), re.compile(r"^\s*import\s+([.\w]+)"),
                   re.compile(r"""from\s+['"]([^'"]+)['"]"""), re.compile(r"""require\(['"]([^'"]+)['"]\)"""))


class ContextError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class MemoryConflict(ContextError):
    def __init__(self, message: str):
        super().__init__("CONFLICT", message)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ===================================================================== blob store / artifacts
def blob_root() -> Path:
    root = Path(os.getenv("ST_BLOB_ROOT", str(Path(__file__).resolve().parents[2] / ".st_blobs")))
    root.mkdir(parents=True, exist_ok=True)
    return root


def _blob_path(storage_key: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{2}/[0-9a-f]{64}-[0-9a-f]{12}", storage_key):
        raise ContextError("STORAGE_KEY_INVALID", "storage key rejected")
    return blob_root() / storage_key


def store_artifact(db: Session, *, data: bytes, kind: str, mime_type: str, classification: str,
                   actor_type: str, actor_id: str, project_id: str | None = None, task_id: str | None = None,
                   owner_type: str | None = None, owner_id: str | None = None, source_revision: str | None = None,
                   source_ref: dict | None = None, retention_class: str = "PROJECT_LIFETIME") -> ArtifactRegistry:
    if classification == "SECRET":
        raise ContextError("SECRET_NOT_STORABLE", "secret material is never stored as an artifact")
    private = classification == "USER_PRIVATE"
    visibility = "PRIVATE" if private else ("TASK" if classification in ("TASK_RESTRICTED", "AGENT_RESTRICTED") else "PROJECT")
    if private and (project_id or actor_type != "USER"):
        raise ContextError("PRIVATE_SCOPE", "private artifacts belong to one user and no project")
    owner_type = owner_type or ("USER" if private else "PROJECT")
    owner_id = owner_id or (actor_id if private else project_id)
    scope = f"user:{owner_id}:{classification}" if private else f"project:{project_id}:{classification}"
    digest = sha256(data)
    blob = db.scalar(select(ArtifactBlob).where(ArtifactBlob.dedupe_scope == scope, ArtifactBlob.sha256 == digest))
    if blob is None:
        storage_key = f"{digest[:2]}/{digest}-{os.urandom(6).hex()}"
        path = _blob_path(storage_key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)
        blob = ArtifactBlob(dedupe_scope=scope, sha256=digest, byte_size=len(data), storage_key=storage_key)
        db.add(blob)
        db.flush()
    artifact = ArtifactRegistry(project_id=None if private else project_id, task_id=task_id, owner_type=owner_type,
                                owner_id=owner_id, artifact_kind=kind, blob_id=blob.blob_id, sha256=digest,
                                byte_size=len(data), mime_type=mime_type, classification=classification,
                                visibility=visibility, source_revision=source_revision, source_ref=source_ref or {},
                                retention_class=retention_class, created_by_actor_type=actor_type,
                                created_by_actor_id=actor_id)
    db.add(artifact)
    db.flush()
    db.add(ArtifactAccessEvent(artifact_id=artifact.artifact_id, actor_type=actor_type, actor_id=actor_id, action="CREATE"))
    return artifact


def can_read_artifact(db: Session, artifact: ArtifactRegistry, user_id: str) -> bool:
    if artifact.lifecycle_state != "ACTIVE":
        return False
    if artifact.visibility == "PRIVATE":
        return artifact.owner_type == "USER" and artifact.owner_id == user_id
    return artifact.project_id is not None and active_membership(db, artifact.project_id, user_id) is not None


def read_artifact_bytes(db: Session, artifact_id: str, *, actor_type: str, actor_id: str, purpose: str,
                        authorized: bool = False) -> bytes:
    """Read and hash-verify. USER actors are ACL-checked here; system callers pass authorized=True."""
    artifact = db.get(ArtifactRegistry, artifact_id)
    if artifact is None or (actor_type == "USER" and not authorized and not can_read_artifact(db, artifact, actor_id)):
        raise ContextError("NOT_FOUND", "artifact not found")
    blob = db.get_one(ArtifactBlob, artifact.blob_id)
    if blob.payload_purged_at is not None:
        raise ContextError("UNAVAILABLE", "artifact payload purged")
    data = _blob_path(blob.storage_key).read_bytes()
    if sha256(data) != artifact.sha256:
        raise ContextError("INTEGRITY_FAILURE", "artifact bytes do not match their recorded hash")
    db.add(ArtifactAccessEvent(artifact_id=artifact_id, actor_type=actor_type, actor_id=actor_id, action="READ",
                               purpose=purpose[:64]))
    db.flush()
    return data


# ===================================================================== repository index
def _normalize(rel: Path) -> str:
    return rel.as_posix().lstrip("./")


def chunk_source(content: str, language: str | None) -> list[dict]:
    """Split at symbol/heading boundaries, then pack to <= CHUNK_TARGET tokens; never exceed CHUNK_MAX."""
    lines = content.splitlines()
    if not lines:
        return []
    pattern = SYMBOL_PATTERNS.get(language or "")
    units: list[tuple[int, int, str | None]] = []  # (start, end) 1-based inclusive, symbol
    start, symbol = 1, None
    for number, line in enumerate(lines, 1):
        match = pattern.match(line) if pattern else None
        boundary = match is not None or (pattern is None and not line.strip())
        if boundary and number > start:
            units.append((start, number - 1, symbol))
            start = number
        if match:
            symbol = match.group(1).strip()[:255]
    units.append((start, len(lines), symbol))

    def tokens(a: int, b: int) -> int:
        return estimate_tokens("\n".join(lines[a - 1:b]))

    pieces: list[tuple[int, int, str | None]] = []
    for a, b, sym in units:  # split oversized units by lines (a symbol split is unavoidable here)
        while tokens(a, b) > CHUNK_MAX:
            end = a
            while end < b and tokens(a, end + 1) <= CHUNK_TARGET:
                end += 1
            pieces.append((a, end, sym))
            a = end + 1
        if a <= b:
            pieces.append((a, b, sym))
    chunks: list[dict] = []
    for a, b, sym in pieces:  # merge small neighbours up to the target
        if chunks and chunks[-1]["tokens"] + tokens(a, b) <= CHUNK_TARGET:
            chunks[-1].update(end=b, tokens=tokens(chunks[-1]["start"], b))
            chunks[-1]["symbol"] = chunks[-1]["symbol"] or sym
        else:
            chunks.append({"start": a, "end": b, "symbol": sym, "tokens": tokens(a, b)})
    for chunk in chunks:
        chunk["text"] = "\n".join(lines[chunk["start"] - 1:chunk["end"]])
        chunk["hash"] = sha256(chunk["text"].encode())
    return [c for c in chunks if c["text"].strip()]


def _dependency_refs(content: str) -> list[str]:
    refs: set[str] = set()
    for line in content.splitlines()[:400]:
        for pattern in IMPORT_PATTERNS:
            match = pattern.search(line)
            if match:
                refs.add(match.group(1)[:160])
    return sorted(refs)[:100]


def _classify_file(path: Path, data: bytes) -> str | None:
    if len(data) > MAX_INDEXED_FILE_BYTES:
        return "TOO_LARGE"
    if b"\x00" in data[:8192]:
        return "BINARY"
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError:
        return "NOT_UTF8"
    if SECRET_PATTERN.search(content) or path.name.startswith(".env") or path.suffix in (".pem", ".key", ".p12"):
        return "SECRET_DETECTED"
    return None


def index_repository(db: Session, project_id: str, *, actor_type: str, actor_id: str,
                     commit_sha: str | None = None, root: Path | None = None) -> dict:
    """Incremental index: unchanged (path, sha) rows and their chunks are reused; changed files supersede
    only their own rows; deleted files are superseded. Returns a summary without file contents."""
    project = db.get(Project, project_id)
    if project is None:
        raise ContextError("NOT_FOUND", "project not found")
    root = (root or Path(project.repository_path)).resolve()
    if not root.is_dir():
        raise ContextError("REPOSITORY_UNAVAILABLE", "repository path is not a directory")
    current = {row.normalized_path: row for row in db.scalars(select(RepositoryIndexFile).where(
        RepositoryIndexFile.project_id == project_id, RepositoryIndexFile.index_version == INDEX_VERSION,
        RepositoryIndexFile.superseded_at.is_(None)))}
    seen: set[str] = set()
    summary: dict[str, Any] = {"indexed": 0, "reused": 0, "excluded": 0, "superseded": 0, "chunks_created": 0, "exclusions": {}}
    now = utcnow()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS and not (Path(dirpath) / d).is_symlink())
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.is_symlink() or not path.is_file():
                continue
            rel = _normalize(path.relative_to(root))
            seen.add(rel)
            data = path.read_bytes()
            digest = sha256(data)
            existing = current.get(rel)
            if existing is not None and existing.sha256 == digest:
                summary["reused"] += 1
                continue
            if existing is not None:
                existing.superseded_at = now
                summary["superseded"] += 1
                db.flush()
            reason = _classify_file(path, data)
            language = LANGUAGES.get(path.suffix.lower())
            if reason:
                db.add(RepositoryIndexFile(project_id=project_id, commit_sha=commit_sha, normalized_path=rel,
                                           sha256=digest, language=language, byte_size=len(data), status="EXCLUDED",
                                           exclusion_reason=reason, index_version=INDEX_VERSION))
                summary["excluded"] += 1
                summary["exclusions"][reason] = summary["exclusions"].get(reason, 0) + 1
                continue
            content = data.decode("utf-8")
            artifact = store_artifact(db, data=data, kind="SOURCE_FILE", mime_type="text/plain",
                                      classification="PROJECT_SHARED", actor_type=actor_type, actor_id=actor_id,
                                      project_id=project_id, source_revision=commit_sha, source_ref={"path": rel})
            chunks = chunk_source(content, language)
            record = RepositoryIndexFile(project_id=project_id, commit_sha=commit_sha, normalized_path=rel,
                                         sha256=digest, language=language, byte_size=len(data), status="INDEXED",
                                         content_artifact_id=artifact.artifact_id,
                                         symbols=sorted({c["symbol"] for c in chunks if c["symbol"]})[:200],
                                         dependency_refs=_dependency_refs(content), index_version=INDEX_VERSION)
            db.add(record)
            db.flush()
            code_index.record_file(db, record, content)
            for position, chunk in enumerate(chunks):
                db.add(ContextChunk(project_id=project_id, index_file_id=record.index_file_id, source_revision=digest,
                                    chunk_index=position, content_hash=chunk["hash"], token_estimate=chunk["tokens"],
                                    language=language, symbol_path=chunk["symbol"], start_line=chunk["start"],
                                    end_line=chunk["end"], search_text=chunk["text"], index_version=INDEX_VERSION))
            summary["indexed"] += 1
            summary["chunks_created"] += len(chunks)
    for rel, row in current.items():
        if rel not in seen:
            row.superseded_at = now
            summary["superseded"] += 1
    db.flush()
    if summary["indexed"] or summary["superseded"]:
        invalidate_cache(db, project_id, "SOURCE_CHANGED")
    return summary


# ===================================================================== memory v2
def _memory_status(entry: MemoryEntry) -> str:
    return {"REJECTED_CONFLICT": "CONFLICTING"}.get(entry.selection_status, entry.selection_status)


def create_memory(db: Session, *, actor_type: str, actor_id: str, content: str, memory_kind: str = "PROJECT_FACT",
                  project_id: str | None = None, subject_key: str | None = None, change_reason: str = "created",
                  source_refs: list | None = None, source_revision: str | None = None,
                  confidence: float | None = None, valid_from=None, valid_to=None) -> MemoryEntry:
    private = memory_kind == "PRIVATE_USER"
    if private and (project_id is not None or actor_type != "USER"):
        raise ContextError("PRIVATE_SCOPE", "private memory belongs to one user and is never attached to a project")
    if not private and project_id is None:
        raise ContextError("PROJECT_REQUIRED", "shared memory needs a project")
    if SECRET_PATTERN.search(content):
        raise ContextError("SECRET_DETECTED", "memory content looks like a secret; it is not stored")
    entry = MemoryEntry(project_id=project_id, content=content, selection_status="ACTIVE",
                        scope="PRIVATE" if private else "PROJECT", owner_user_id=actor_id if actor_type == "USER" else None,
                        memory_kind=memory_kind, subject_key=subject_key, valid_from=valid_from or utcnow())
    db.add(entry)
    db.flush()
    _append_version(db, entry, content, actor_type, actor_id, change_reason, source_refs, source_revision,
                    confidence, valid_from or entry.valid_from, valid_to, None)
    if subject_key and not private:
        rivals = db.scalars(select(MemoryEntry).where(
            MemoryEntry.project_id == project_id, MemoryEntry.subject_key == subject_key,
            MemoryEntry.memory_id != entry.memory_id, MemoryEntry.selection_status == "ACTIVE")).all()
        disagreeing = [r for r in rivals if sha256(r.content.encode()) != sha256(content.encode())]
        for rival in disagreeing + ([entry] if disagreeing else []):
            rival.selection_status = "CONFLICTING"
            rival.conflict_status = "CONFLICTING"
            rival.conflict_reason = f"subject '{subject_key}' has disagreeing entries"
        if disagreeing and project_id is not None:
            invalidate_cache(db, project_id, "MEMORY_CONFLICT", [r.memory_id for r in disagreeing])
    # A brand-new entry is in no cached packet yet; lookups see it through the source hash set.
    return entry


def _append_version(db, entry, content, actor_type, actor_id, reason, source_refs, source_revision, confidence,
                    valid_from, valid_to, supersedes) -> MemoryVersion:
    classification = "USER_PRIVATE" if entry.scope == "PRIVATE" else "PROJECT_SHARED"
    artifact = store_artifact(db, data=content.encode(), kind="MEMORY", mime_type="text/plain",
                              classification=classification, actor_type=actor_type, actor_id=actor_id,
                              project_id=entry.project_id)
    number = (db.scalar(select(func.max(MemoryVersion.version_no)).where(MemoryVersion.memory_id == entry.memory_id)) or 0) + 1
    version = MemoryVersion(memory_id=entry.memory_id, version_no=number, content_artifact_id=artifact.artifact_id,
                            content_hash=artifact.sha256, valid_from=valid_from, valid_to=valid_to,
                            source_refs=source_refs or [], source_revision=source_revision, confidence=confidence,
                            change_reason=reason, created_by_actor_type=actor_type, created_by_actor_id=actor_id,
                            supersedes_version_id=supersedes)
    db.add(version)
    db.flush()
    entry.current_version_id = version.memory_version_id
    entry.content = content
    return version


def revise_memory(db: Session, memory_id: str, *, expected_version_no: int, content: str, actor_type: str,
                  actor_id: str, change_reason: str, valid_to=None) -> MemoryVersion:
    entry = db.scalar(select(MemoryEntry).where(MemoryEntry.memory_id == memory_id).with_for_update())
    if entry is None:
        raise ContextError("NOT_FOUND", "memory not found")
    current = db.get(MemoryVersion, entry.current_version_id) if entry.current_version_id else None
    if current is None or current.version_no != expected_version_no:
        raise MemoryConflict("memory changed since it was read; rebase on the current version")
    if entry.selection_status in ("REVOKED", "SUPERSEDED"):
        raise ContextError("NOT_ACTIVE", "memory is no longer active")
    if SECRET_PATTERN.search(content):
        raise ContextError("SECRET_DETECTED", "memory content looks like a secret; it is not stored")
    version = _append_version(db, entry, content, actor_type, actor_id, change_reason, current.source_refs,
                              current.source_revision, current.confidence, utcnow(), valid_to, current.memory_version_id)
    if entry.project_id:
        invalidate_cache(db, entry.project_id, "MEMORY_CHANGED", [entry.memory_id])
    return version


def resolve_memory_conflict(db: Session, project_id: str, subject_key: str, winner_memory_id: str,
                            *, resolver_user_id: str, reason: str) -> None:
    entries = db.scalars(select(MemoryEntry).where(MemoryEntry.project_id == project_id,
                                                   MemoryEntry.subject_key == subject_key,
                                                   MemoryEntry.selection_status == "CONFLICTING").with_for_update()).all()
    if winner_memory_id not in {e.memory_id for e in entries}:
        raise ContextError("NOT_FOUND", "winner is not one of the conflicting entries")
    for entry in entries:
        if entry.memory_id == winner_memory_id:
            entry.selection_status, entry.conflict_status, entry.conflict_reason = "ACTIVE", "NONE", None
        else:
            entry.selection_status, entry.conflict_status = "SUPERSEDED", "CONFLICTING"  # history kept
            entry.superseded_by_memory_id = winner_memory_id
            entry.conflict_reason = f"resolved by {resolver_user_id}: {reason}"[:2000]
    invalidate_cache(db, project_id, "MEMORY_CONFLICT_RESOLVED", [e.memory_id for e in entries])


def memory_view(db: Session, entry: MemoryEntry) -> dict:
    version = db.get(MemoryVersion, entry.current_version_id) if entry.current_version_id else None
    return {"memory_id": entry.memory_id, "project_id": entry.project_id, "scope": entry.scope,
            "memory_kind": entry.memory_kind, "subject_key": entry.subject_key, "status": _memory_status(entry),
            "content": entry.content, "conflict_reason": entry.conflict_reason,
            "version_no": version.version_no if version else None,
            "content_hash": version.content_hash if version else None,
            "valid_from": version.valid_from.isoformat() if version else None,
            "valid_to": version.valid_to.isoformat() if version and version.valid_to else None}


# ===================================================================== retrieval / context packets
@dataclass
class PacketRequest:
    task_id: str
    actor_type: str
    actor_id: str
    stage: str
    query: str
    locality: str = "CENTRAL"
    model_context_window: int = 128_000
    explicit_paths: list[str] = field(default_factory=list)
    planner_justification: str | None = None
    token_budget: int | None = None
    prompt_template_version: str = "core-v1"
    model_key: str = "unspecified"
    task_state: dict = field(default_factory=dict)


@dataclass
class Candidate:
    section: str
    source_type: str
    source_id: str
    source_hash: str
    source_revision: str | None
    locator: str | None
    text: str
    tokens: int
    authority: str
    features: dict = field(default_factory=dict)
    score: float = 0.0


def packet_cap(req: PacketRequest) -> int:
    if req.locality == "LOCAL":
        cap, share = LOCAL_CAP, 0.15
    else:
        cap, share = (CENTRAL_COMPLEX_CAP if req.planner_justification else CENTRAL_CAP), 0.20
    if req.token_budget is not None:
        cap = min(cap, req.token_budget)
    return max(0, min(cap, int(req.model_context_window * share)))


def _acl_version(db: Session, project_id: str, req: PacketRequest) -> str:
    if req.actor_type == "USER":
        membership = active_membership(db, project_id, req.actor_id)
        if membership is None:
            raise ContextError("FORBIDDEN", "actor has no active membership in this project")
        basis = f"{project_id}:{req.actor_id}:{membership.role}:{membership.updated_at.isoformat()}"
    else:
        basis = f"{project_id}:{req.actor_type}:{req.actor_id}"
    return sha256(basis.encode())


def _approved_requirement(db: Session, task_id: str):
    return db.execute(select(RequirementVersion).join(Requirement).where(
        Requirement.task_id == task_id, RequirementVersion.approval_state == "APPROVED")
        .order_by(RequirementVersion.approved_at.desc(), RequirementVersion.version_no.desc()).limit(1)).scalar()


def _query_terms(query: str) -> list[str]:
    return [t for t in re.findall(r"[A-Za-z_][A-Za-z0-9_./-]{2,}", query.lower())][:32]


def _record_blocked(db: Session, task: Task, req: PacketRequest, acl_version: str, reason: str, cap: int,
                    requirement=None, snapshot=None) -> dict:
    run = RetrievalRun(project_id=task.project_id, task_id=task.task_id, actor_type=req.actor_type,
                       actor_id=req.actor_id, stage=req.stage, locality=req.locality,
                       requirement_version_id=requirement.requirement_version_id if requirement else None,
                       requirement_hash=requirement.requirement_hash if requirement else None,
                       snapshot_id=snapshot.project_snapshot_id if snapshot else None,
                       snapshot_hash=snapshot.snapshot_hash if snapshot else None, acl_version=acl_version,
                       retrieval_policy_version=RETRIEVAL_POLICY_VERSION, index_version=INDEX_VERSION,
                       query_hash=sha256(req.query.encode()), token_budget=cap, status="BLOCKED", blocked_reason=reason)
    db.add(run)
    db.flush()
    return {"status": "BLOCKED", "blocked_reason": reason, "retrieval_run_id": run.retrieval_run_id}


def build_context_packet(db: Session, req: PacketRequest) -> dict:
    started = utcnow()
    task = db.get(Task, req.task_id)
    if task is None:
        raise ContextError("NOT_FOUND", "task not found")
    project_id = task.project_id
    acl_version = _acl_version(db, project_id, req)  # raises before anything is read for an outsider
    cap = packet_cap(req)
    requirement = _approved_requirement(db, task.task_id)
    if requirement is None:
        return _record_blocked(db, task, req, acl_version, "REQUIREMENT_NOT_APPROVED", cap)
    from .snapshots import current_pre_snapshot

    snapshot = current_pre_snapshot(db, task.task_id)
    if snapshot is None:
        return _record_blocked(db, task, req, acl_version, "SNAPSHOT_NOT_APPROVED", cap, requirement)

    # ---------------------------------------------------------------- eligible-source set (pre-ranking)
    pinned = {i.get("path"): i.get("sha256") for i in (snapshot.manifest_json or {}).get("items", [])
              if isinstance(i, dict) and i.get("path")}
    files = {f.index_file_id: f for f in db.scalars(select(RepositoryIndexFile).where(
        RepositoryIndexFile.project_id == project_id, RepositoryIndexFile.superseded_at.is_(None),
        RepositoryIndexFile.index_version == INDEX_VERSION, RepositoryIndexFile.status == "INDEXED"))}
    chunks = db.scalars(select(ContextChunk).where(ContextChunk.index_file_id.in_(list(files) or [""]),
                                                   ContextChunk.index_version == INDEX_VERSION)).all()
    memories = db.scalars(select(MemoryEntry).where(MemoryEntry.project_id == project_id,
                                                    MemoryEntry.scope == "PROJECT")).all()  # PRIVATE never a candidate
    versions = {v.memory_version_id: v for v in db.scalars(select(MemoryVersion).where(
        MemoryVersion.memory_version_id.in_([m.current_version_id for m in memories if m.current_version_id] or [""])))}
    criteria = db.scalars(select(AcceptanceCriterion).where(
        AcceptanceCriterion.requirement_version_id == requirement.requirement_version_id)
        .order_by(AcceptanceCriterion.criterion_code)).all()

    eligible: list[Candidate] = []
    excluded: list[tuple[Candidate, str]] = []
    now = utcnow()
    req_text = f"Approved requirement v{requirement.version_no} ({requirement.requirement_hash[:12]}):\n{requirement.description}"
    eligible.append(Candidate("REQUIREMENT", "REQUIREMENT", requirement.requirement_version_id, requirement.requirement_hash,
                              str(requirement.version_no), None, req_text, estimate_tokens(req_text), "APPROVED_REQUIREMENT"))
    for criterion in criteria:
        body = f"{criterion.criterion_code} [{criterion.criticality}]: {criterion.description}"
        eligible.append(Candidate("REQUIREMENT", "ACCEPTANCE_CRITERION", criterion.criterion_id, sha256(body.encode()),
                                  requirement.requirement_version_id, criterion.criterion_code, body,
                                  estimate_tokens(body), "APPROVED_REQUIREMENT"))
    for memory in memories:
        version = versions.get(memory.current_version_id) if memory.current_version_id else None
        if version is None:  # legacy row without a version: no hash provenance, cannot be cited
            continue
        candidate = Candidate(MEMORY_SECTION.get(memory.memory_kind, "DECISION"), "MEMORY", memory.memory_id, version.content_hash, str(version.version_no),
                              memory.subject_key, memory.content, estimate_tokens(memory.content),
                              "DECISION" if memory.memory_kind == "DECISION" else "MEMORY")
        status = _memory_status(memory)
        if status == "CONFLICTING":
            excluded.append((candidate, "CONFLICTING"))
        elif status != "ACTIVE":
            excluded.append((candidate, f"MEMORY_{status}"))
        elif version.valid_to is not None and version.valid_to <= now:
            excluded.append((candidate, "STALE_EXPIRED"))
        else:
            eligible.append(candidate)
    for chunk in chunks:
        file = files[chunk.index_file_id]
        candidate = Candidate("SOURCE", "CHUNK", chunk.chunk_id, chunk.content_hash, file.sha256,
                              f"{file.normalized_path}:{chunk.start_line}-{chunk.end_line}", chunk.search_text,
                              chunk.token_estimate, "SOURCE")
        candidate.features["_path"] = file.normalized_path
        candidate.features["_symbol"] = (chunk.symbol_path or "").lower()
        candidate.features["_deps"] = file.dependency_refs
        expected = pinned.get(file.normalized_path)
        if pinned and expected is not None and expected != file.sha256:
            excluded.append((candidate, "STALE_SNAPSHOT_MISMATCH"))
        else:
            eligible.append(candidate)
    source_hash_set = sha256("|".join(sorted(f"{c.source_id}:{c.source_hash}" for c in eligible)).encode())

    # ---------------------------------------------------------------- cache (key binds every version input)
    cache_key = sha256(json.dumps([project_id, task.task_id, requirement.requirement_hash, snapshot.snapshot_hash,
                                   INDEX_VERSION, RETRIEVAL_POLICY_VERSION, acl_version, req.prompt_template_version,
                                   req.model_key, req.locality, req.stage, cap,
                                   sha256(" ".join(sorted(_query_terms(req.query) + req.explicit_paths)).encode())]).encode())
    cached = db.scalar(select(RetrievalCache).where(RetrievalCache.project_id == project_id,
                                                    RetrievalCache.cache_key_hash == cache_key,
                                                    RetrievalCache.policy_version == RETRIEVAL_POLICY_VERSION,
                                                    RetrievalCache.invalidated_at.is_(None)).with_for_update())
    if cached is not None:
        if cached.expires_at > now and cached.source_hash_set == source_hash_set:
            cached.hit_count += 1
            packet = db.get_one(ContextPacket, cached.context_packet_id)
            run = RetrievalRun(project_id=project_id, task_id=task.task_id, actor_type=req.actor_type,
                               actor_id=req.actor_id, stage=req.stage, locality=req.locality,
                               requirement_version_id=requirement.requirement_version_id,
                               requirement_hash=requirement.requirement_hash, snapshot_id=snapshot.project_snapshot_id,
                               snapshot_hash=snapshot.snapshot_hash, acl_version=acl_version,
                               retrieval_policy_version=RETRIEVAL_POLICY_VERSION, index_version=INDEX_VERSION,
                               query_hash=sha256(req.query.encode()), candidate_count=0,
                               selected_count=len(packet.manifest.get("items", [])), token_budget=cap,
                               estimated_tokens=packet.token_estimate, status="CACHE_HIT",
                               latency_ms=int((utcnow() - started).total_seconds() * 1000))
            db.add(run)
            db.flush()
            text_ = read_artifact_bytes(db, packet.content_artifact_id, actor_type="SYSTEM", actor_id=req.actor_id,
                                        purpose="context-packet-cache", authorized=True).decode()
            return {"status": "CACHE_HIT", "retrieval_run_id": run.retrieval_run_id,
                    "context_packet_id": packet.context_packet_id, "packet_hash": packet.packet_hash,
                    "token_estimate": packet.token_estimate, "token_budget": packet.token_budget,
                    "text": text_, "manifest": packet.manifest}
        cached.invalidated_at = now
        cached.invalidation_reason = "SOURCE_HASH_CHANGED" if cached.expires_at > now else "EXPIRED"
        db.flush()

    # ---------------------------------------------------------------- ranking v1 (eligible only)
    terms = _query_terms(req.query)
    explicit = {p.lstrip("./") for p in req.explicit_paths}
    lexical = _lexical_scores(db, [c.source_id for c in eligible if c.source_type == "CHUNK"], terms)
    matched_paths = {c.features["_path"] for c in eligible if c.source_type == "CHUNK"
                     and (c.features["_path"] in explicit or any(t in c.features["_path"].lower() for t in terms))}
    matched_modules = {Path(p).with_suffix("").as_posix().replace("/", ".") for p in matched_paths}
    usefulness = _usefulness(db, project_id, [c.source_hash for c in eligible])
    authority = {"APPROVED_REQUIREMENT": 1.0, "DECISION": 0.9, "MEMORY": 0.75, "SOURCE": 0.7}
    for c in eligible:
        if c.source_type == "CHUNK":
            path = c.features["_path"]
            exact = 1.0 if path in explicit or (c.features["_symbol"] and c.features["_symbol"] in terms) else (
                0.6 if any(t in path.lower() for t in terms) else 0.0)
            deps = c.features["_deps"] or []
            dependency = 1.0 if path in matched_paths else (
                0.5 if any(any(m.endswith(d.lstrip(".")) for m in matched_modules) for d in deps)
                or any(Path(path).parent == Path(m).parent for m in matched_paths) else 0.0)
            lex = lexical.get(c.source_id, 0.0)
        else:
            exact = 1.0 if c.locator and c.locator.lower() in terms else 0.0
            lex = min(1.0, sum(t in c.text.lower() for t in terms) / max(1, len(terms)))
            dependency = 0.0
        c.features.update(path_symbol=exact, lexical=lex, authority_freshness=authority[c.authority],
                          dependency=dependency, usefulness=usefulness.get(c.source_hash, 0.0))
        c.score = round(sum(RANK_WEIGHTS[k] * c.features[k] for k in RANK_WEIGHTS), 6)

    # ---------------------------------------------------------------- dedupe, budget, pack
    by_hash: dict[str, Candidate] = {}
    duplicates: list[tuple[Candidate, str]] = []
    for c in sorted(eligible, key=lambda c: (-authority[c.authority], -c.score, c.source_id)):
        if c.source_hash in by_hash:
            duplicates.append((c, "DUPLICATE_HASH"))
        else:
            by_hash[c.source_hash] = c
    ranked = sorted(by_hash.values(), key=lambda c: (-c.score, c.source_id))
    critical = [c for c in ranked if c.section == "REQUIREMENT"]
    critical_tokens = sum(c.tokens for c in critical)
    overhead = 64 + 8 * len(ranked)
    if critical_tokens + overhead > cap:
        return _record_blocked(db, task, req, acl_version, "CRITICAL_CONTEXT_EXCEEDS_BUDGET", cap, requirement, snapshot)
    state_text = json.dumps(req.task_state, sort_keys=True, default=str) if req.task_state else ""
    allowance = {s: int(cap * share) for s, share in SECTION_SHARE.items()}
    allowance["REQUIREMENT"] = max(allowance["REQUIREMENT"], critical_tokens)
    selected: list[Candidate] = list(critical)
    used = {s: 0 for s in SECTION_SHARE}
    used["REQUIREMENT"] = critical_tokens
    used["TASK_STATE"] = estimate_tokens(state_text)
    dropped: list[tuple[Candidate, str]] = []

    def total() -> int:
        return sum(used.values()) + 16 * len(selected) + 64

    for c in ranked:  # first pass: within section allowances
        if c.section == "REQUIREMENT":
            continue
        section = "DEPENDENCY" if c.source_type == "CHUNK" and c.features.get("dependency") == 0.5 and \
            c.features.get("path_symbol") == 0 else c.section
        c.section = section
        if c.score <= 0.2 * RANK_WEIGHTS["authority_freshness"] and c.source_type == "CHUNK":
            dropped.append((c, "IRRELEVANT"))
            continue
        if used[section] + c.tokens <= allowance[section] and total() + c.tokens + 16 <= cap:
            selected.append(c)
            used[section] += c.tokens
        else:
            dropped.append((c, "OVER_SECTION_BUDGET"))
    leftover = []  # reallocation: unused allowance from other sections, still under the hard cap
    for c, reason in dropped:
        if reason == "OVER_SECTION_BUDGET" and total() + c.tokens + 16 <= cap:
            selected.append(c)
            used[c.section] += c.tokens
        else:
            leftover.append((c, "TOKEN_BUDGET" if reason == "OVER_SECTION_BUDGET" else reason))
    dropped = leftover

    order = ["REQUIREMENT", "DECISION", "SOURCE", "DEPENDENCY", "TASK_STATE"]
    selected.sort(key=lambda c: (order.index(c.section), -c.score, c.source_id))

    def render(items: list[Candidate]) -> tuple[str, list[dict]]:
        lines = [f"# Context packet — task {task.task_id} — stage {req.stage}",
                 f"policy {RETRIEVAL_POLICY_VERSION}; index {INDEX_VERSION}; snapshot {snapshot.snapshot_hash[:12]}"]
        manifest: list[dict] = []
        current_section = None
        for position, c in enumerate(items, 1):
            if c.section != current_section:
                current_section = c.section
                lines.append(f"\n## {c.section}")
            ref = f"S{position}"
            lines.append(f"[{ref}] {c.source_type} {c.locator or c.source_id} rev={c.source_revision} "
                         f"sha={c.source_hash[:12]}")
            lines.append(c.text)
            manifest.append({"position": position, "citation_ref": ref, "section": c.section,
                             "source_type": c.source_type, "source_id": c.source_id,
                             "source_revision": c.source_revision, "source_hash": c.source_hash,
                             "locator": c.locator, "tokens": c.tokens, "score": c.score, "authority": c.authority})
        if state_text:
            lines.append("\n## TASK_STATE")
            lines.append(state_text)
        return "\n".join(lines), manifest

    body, manifest_items = render(selected)
    estimate = estimate_tokens(body)
    # The running total estimates per-item overhead (headers, citations); when the rendered packet is still over the
    # cap, drop the lowest-scoring non-critical items until it fits, instead of blocking the step.
    critical_ids = {id(c) for c in critical}
    while estimate > cap:
        optional = [c for c in selected if id(c) not in critical_ids]
        if not optional:
            return _record_blocked(db, task, req, acl_version, "PACKET_EXCEEDS_BUDGET", cap, requirement, snapshot)
        worst = min(optional, key=lambda c: (c.score, -c.tokens))
        selected.remove(worst)
        dropped.append((worst, "TOKEN_BUDGET"))
        body, manifest_items = render(selected)
        estimate = estimate_tokens(body)

    run = RetrievalRun(project_id=project_id, task_id=task.task_id, actor_type=req.actor_type, actor_id=req.actor_id,
                       stage=req.stage, locality=req.locality, requirement_version_id=requirement.requirement_version_id,
                       requirement_hash=requirement.requirement_hash, snapshot_id=snapshot.project_snapshot_id,
                       snapshot_hash=snapshot.snapshot_hash, acl_version=acl_version,
                       retrieval_policy_version=RETRIEVAL_POLICY_VERSION, index_version=INDEX_VERSION,
                       query_hash=sha256(req.query.encode()), candidate_count=len(eligible) + len(excluded),
                       selected_count=len(selected), token_budget=cap, estimated_tokens=estimate, status="BUILT",
                       latency_ms=int((utcnow() - started).total_seconds() * 1000))
    db.add(run)
    db.flush()
    ordinal = 0
    for c in selected:
        ordinal += 1
        db.add(_item(run, ordinal, c, True, "RANKED_WITHIN_BUDGET" if c.section != "REQUIREMENT" else "CRITICAL", None))
    for c, reason in excluded + duplicates + dropped:
        ordinal += 1
        db.add(_item(run, ordinal, c, False, None, reason))
    artifact = store_artifact(db, data=body.encode(), kind="CONTEXT_PACKET", mime_type="text/markdown",
                              classification="TASK_RESTRICTED", actor_type="SYSTEM", actor_id=req.actor_id,
                              project_id=project_id, task_id=task.task_id)
    manifest = {"items": manifest_items, "section_tokens": used, "section_allowance": allowance, "cap": cap,
                "excluded": {r: sum(1 for _, x in excluded + duplicates + dropped if x == r)
                             for r in {x for _, x in excluded + duplicates + dropped}},
                "rank_weights": RANK_WEIGHTS}
    packet = ContextPacket(project_id=project_id, task_id=task.task_id, retrieval_run_id=run.retrieval_run_id,
                           requirement_version_id=requirement.requirement_version_id,
                           requirement_hash=requirement.requirement_hash, snapshot_id=snapshot.project_snapshot_id,
                           snapshot_hash=snapshot.snapshot_hash, stage=req.stage, locality=req.locality,
                           retrieval_policy_version=RETRIEVAL_POLICY_VERSION,
                           prompt_template_version=req.prompt_template_version, acl_version=acl_version,
                           token_budget=cap, token_estimate=estimate, token_count_method=TOKEN_METHOD,
                           packet_hash=sha256(body.encode()), content_artifact_id=artifact.artifact_id,
                           manifest=manifest, planner_justification=req.planner_justification)
    db.add(packet)
    db.flush()
    for item in manifest_items:
        db.add(ContextPacketItem(context_packet_id=packet.context_packet_id, position=item["position"],
                                 section=item["section"], source_type=item["source_type"], source_id=item["source_id"],
                                 source_revision=item["source_revision"], source_hash=item["source_hash"],
                                 locator=item["locator"], included_tokens=item["tokens"],
                                 citation_ref=item["citation_ref"], authority=item["authority"]))
    db.add(RetrievalCache(project_id=project_id, cache_key_hash=cache_key, policy_version=RETRIEVAL_POLICY_VERSION,
                          context_packet_id=packet.context_packet_id, source_hash_set=source_hash_set,
                          token_count=estimate, expires_at=now + CACHE_TTL))
    db.flush()
    return {"status": "BUILT", "retrieval_run_id": run.retrieval_run_id, "context_packet_id": packet.context_packet_id,
            "packet_hash": packet.packet_hash, "token_estimate": estimate, "token_budget": cap, "text": body,
            "manifest": manifest}


def _item(run: RetrievalRun, ordinal: int, c: Candidate, included: bool, selection: str | None,
          exclusion: str | None) -> RetrievalItem:
    return RetrievalItem(retrieval_run_id=run.retrieval_run_id, ordinal=ordinal, source_type=c.source_type,
                         source_id=c.source_id, source_revision=c.source_revision, source_hash=c.source_hash,
                         locator=c.locator, scores={k: v for k, v in c.features.items() if not k.startswith("_")} | {
                             "total": c.score}, freshness_status="STALE" if exclusion and exclusion.startswith("STALE")
                         else "CURRENT", acl_decision="ALLOW", included=included, selection_reason=selection,
                         exclusion_reason=exclusion, token_estimate=c.tokens)


def _lexical_scores(db: Session, chunk_ids: list[str], terms: list[str]) -> dict[str, float]:
    if not chunk_ids or not terms:
        return {}
    words = [re.sub(r"[^a-z0-9_]", " ", t).split() for t in terms]
    flat = sorted({w for group in words for w in group if len(w) > 1})
    if not flat:
        return {}
    query = " | ".join(flat)
    rows = db.execute(text("SELECT chunk_id, ts_rank(search_vector, to_tsquery('simple', :q)) AS r FROM context_chunk "
                           "WHERE chunk_id = ANY(:ids) AND search_vector @@ to_tsquery('simple', :q)"),
                      {"q": query, "ids": chunk_ids}).all()
    top = max((r for _, r in rows), default=0.0) or 1.0
    return {chunk_id: float(r) / float(top) for chunk_id, r in rows}


def _usefulness(db: Session, project_id: str, hashes: list[str]) -> dict[str, float]:
    """Prior validated usefulness: how often a source hash was in packets of tasks that later completed."""
    if not hashes:
        return {}
    rows = db.execute(select(ContextPacketItem.source_hash, func.count()).join(
        ContextPacket, ContextPacket.context_packet_id == ContextPacketItem.context_packet_id).join(
        Task, Task.task_id == ContextPacket.task_id).where(
        ContextPacket.project_id == project_id, ContextPacketItem.source_hash.in_(hashes),
        Task.state.in_(("COMPLETED", "DELIVERED", "ACCEPTED"))).group_by(ContextPacketItem.source_hash)).all()
    return {h: min(1.0, n / 5) for h, n in rows}


def invalidate_cache(db: Session, project_id: str, reason: str, source_ids: list[str] | None = None) -> int:
    """Invalidate live cached packets. With ``source_ids``, only packets that include one of those sources are
    touched; other tasks keep their caches. Correctness does not depend on this: every lookup recomputes the
    eligible source hash set and refuses a cached packet whose sources changed (a new memory entry included)."""
    query = select(RetrievalCache).where(RetrievalCache.project_id == project_id,
                                         RetrievalCache.invalidated_at.is_(None))
    if source_ids is not None:
        if not source_ids:
            return 0
        query = query.where(RetrievalCache.context_packet_id.in_(
            select(ContextPacketItem.context_packet_id).where(ContextPacketItem.source_id.in_(source_ids))))
    rows = db.scalars(query.order_by(RetrievalCache.cache_id).with_for_update(skip_locked=True)).all()
    for row in rows:
        row.invalidated_at, row.invalidation_reason = utcnow(), reason[:64]
    db.flush()
    return len(rows)


def retrieval_metrics(db: Session, project_id: str) -> dict:
    """Child 03 §measures: hard invariants plus packet economics, recomputed from raw rows."""
    runs = db.scalars(select(RetrievalRun).where(RetrievalRun.project_id == project_id)).all()
    run_ids = [r.retrieval_run_id for r in runs] or [""]
    items = db.scalars(select(RetrievalItem).where(RetrievalItem.retrieval_run_id.in_(run_ids))).all()
    packets = db.scalars(select(ContextPacket).where(ContextPacket.project_id == project_id)).all()
    included = [i for i in items if i.included]
    tokens = sorted(p.token_estimate for p in packets)
    built = [r for r in runs if r.status != "BLOCKED"]
    return {
        "retrieval_runs": len(runs), "blocked_runs": sum(r.status == "BLOCKED" for r in runs),
        "cache_hit_rate": {"value": (sum(r.status == "CACHE_HIT" for r in built) / len(built)) if built else None,
                           "numerator": sum(r.status == "CACHE_HIT" for r in built), "denominator": len(built)},
        "unauthorized_included": sum(i.acl_decision != "ALLOW" for i in included),
        "stale_included": sum(i.freshness_status != "CURRENT" for i in included),
        "citation_coverage": {"value": (sum(bool(i.source_hash and i.source_revision) for i in included) / len(included))
                              if included else None, "denominator": len(included)},
        "packet_tokens": {"count": len(tokens), "p50": tokens[len(tokens) // 2] if tokens else None,
                          "max": tokens[-1] if tokens else None},
    }
