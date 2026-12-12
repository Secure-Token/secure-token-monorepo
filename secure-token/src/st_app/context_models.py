"""Versioned data, memory and token-efficient retrieval (child 03, child 13 §13.5 / §13.X).

- Large immutable bytes live in the content-addressed blob store; PostgreSQL holds metadata, hashes,
  ACL scope and lineage. Dedup is scoped to (project or user) + classification, never across projects.
- Repository index rows bind to commit + path + sha256; chunks are locators into the file blob plus
  the bounded chunk text used for PostgreSQL full-text search.
- Memory: ``memory_entry`` is the logical object (scope, kind, subject, status); ``memory_version``
  holds immutable content revisions. PRIVATE memory has no project and can never enter project retrieval.
- Retrieval runs, items, packets and packet items are append-only evidence of what a model saw.
"""
from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import utcnow, uuid_string

CLASSIFICATIONS = ("PROJECT_SHARED", "USER_PRIVATE", "TASK_RESTRICTED", "AGENT_RESTRICTED", "SIMULATION")
MEMORY_KINDS = ("PROJECT_FACT", "DECISION", "PROCEDURAL", "SEMANTIC", "EPISODIC", "SUMMARY", "PRIVATE_USER",
                "REPOSITORY_INDEX")


class ArtifactBlob(Base):
    __tablename__ = "artifact_blob"
    blob_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    dedupe_scope: Mapped[str] = mapped_column(String(96), nullable=False)  # project:<id>:<class> | user:<id>:<class>
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    storage_key: Mapped[str] = mapped_column(String(160), nullable=False)  # opaque; never a client-visible path
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    payload_purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("dedupe_scope", "sha256", name="uq_artifact_blob_scope_hash"),)


class ArtifactRegistry(Base):
    __tablename__ = "artifact_registry"
    artifact_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("project.project_id"))
    task_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("task.task_id"))
    owner_type: Mapped[str] = mapped_column(String(16), nullable=False)
    owner_id: Mapped[str] = mapped_column(String(36), nullable=False)
    artifact_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    blob_id: Mapped[str] = mapped_column(String(36), ForeignKey("artifact_blob.blob_id"), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    mime_type: Mapped[str] = mapped_column(String(96), nullable=False)
    classification: Mapped[str] = mapped_column(String(20), nullable=False)
    visibility: Mapped[str] = mapped_column(String(8), nullable=False)
    source_revision: Mapped[str | None] = mapped_column(String(96))
    source_ref: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    retention_class: Mapped[str] = mapped_column(String(24), nullable=False, default="PROJECT_LIFETIME")
    retention_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lifecycle_state: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE")
    created_by_actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    created_by_actor_id: Mapped[str] = mapped_column(String(36), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (
        CheckConstraint("classification IN ('PROJECT_SHARED','USER_PRIVATE','TASK_RESTRICTED','AGENT_RESTRICTED','SIMULATION')",
                        name="ck_artifact_classification"),  # SECRET is never stored as an artifact
        CheckConstraint("visibility IN ('PROJECT','PRIVATE','TASK')", name="ck_artifact_visibility"),
        CheckConstraint("lifecycle_state IN ('ACTIVE','HOLD','EXPIRED','DELETED','UNAVAILABLE')", name="ck_artifact_lifecycle"),
        CheckConstraint("(visibility = 'PRIVATE') = (classification = 'USER_PRIVATE')", name="ck_artifact_private_class"),
        CheckConstraint("visibility <> 'PRIVATE' OR (project_id IS NULL AND owner_type = 'USER')",
                        name="ck_artifact_private_has_no_project"),
        CheckConstraint("visibility = 'PRIVATE' OR project_id IS NOT NULL", name="ck_artifact_shared_has_project"),
        Index("ix_artifact_project_hash", "project_id", "sha256"),
    )


class ArtifactAccessEvent(Base):
    """Who created/read/exported each scoped artifact (append-only provenance)."""
    __tablename__ = "artifact_access_event"
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    artifact_id: Mapped[str] = mapped_column(String(36), ForeignKey("artifact_registry.artifact_id"), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(36), nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    purpose: Mapped[str | None] = mapped_column(String(64))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (CheckConstraint("action IN ('CREATE','READ','EXPORT','PURGE')", name="ck_artifact_access_action"),)


class RepositoryIndexFile(Base):
    __tablename__ = "repository_index_file"
    index_file_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    commit_sha: Mapped[str | None] = mapped_column(String(64))
    normalized_path: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    language: Mapped[str | None] = mapped_column(String(24))
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False)
    exclusion_reason: Mapped[str | None] = mapped_column(String(48))
    content_artifact_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("artifact_registry.artifact_id"))
    symbols: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    dependency_refs: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    index_version: Mapped[str] = mapped_column(String(16), nullable=False)
    indexed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint("status IN ('INDEXED','EXCLUDED')", name="ck_index_file_status"),
        CheckConstraint("(status = 'EXCLUDED') = (exclusion_reason IS NOT NULL)", name="ck_index_file_exclusion"),
        CheckConstraint("status = 'INDEXED' OR content_artifact_id IS NULL", name="ck_index_file_no_excluded_bytes"),
        Index("uq_index_file_current", "project_id", "normalized_path", "index_version", unique=True,
              postgresql_where="superseded_at IS NULL"),
        Index("ix_index_file_project_sha", "project_id", "sha256"),
    )


class ContextChunk(Base):
    __tablename__ = "context_chunk"
    chunk_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    index_file_id: Mapped[str] = mapped_column(String(36), ForeignKey("repository_index_file.index_file_id"), nullable=False)
    source_revision: Mapped[str] = mapped_column(String(64), nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    token_estimate: Mapped[int] = mapped_column(Integer, nullable=False)
    language: Mapped[str | None] = mapped_column(String(24))
    symbol_path: Mapped[str | None] = mapped_column(String(255))
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    search_text: Mapped[str] = mapped_column(Text, nullable=False)
    search_vector = mapped_column(TSVECTOR, Computed("to_tsvector('simple', search_text)", persisted=True))
    index_version: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (
        UniqueConstraint("index_file_id", "chunk_index", "index_version", name="uq_context_chunk_position"),
        CheckConstraint("token_estimate BETWEEN 0 AND 1000", name="ck_context_chunk_max_tokens"),
        CheckConstraint("end_line >= start_line", name="ck_context_chunk_lines"),
        Index("ix_context_chunk_search", "search_vector", postgresql_using="gin"),
        Index("ix_context_chunk_project_symbol", "project_id", "symbol_path"),
    )


class MemoryVersion(Base):
    __tablename__ = "memory_version"
    memory_version_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    memory_id: Mapped[str] = mapped_column(String(36), ForeignKey("memory_entry.memory_id"), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    content_artifact_id: Mapped[str] = mapped_column(String(36), ForeignKey("artifact_registry.artifact_id"), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    source_refs: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    source_revision: Mapped[str | None] = mapped_column(String(96))
    confidence: Mapped[float | None] = mapped_column(Numeric(4, 3))
    change_reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_by_actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    created_by_actor_id: Mapped[str] = mapped_column(String(36), nullable=False)
    supersedes_version_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("memory_version.memory_version_id"))
    __table_args__ = (
        UniqueConstraint("memory_id", "version_no", name="uq_memory_version_no"),
        CheckConstraint("valid_to IS NULL OR valid_to > valid_from", name="ck_memory_version_validity"),
        CheckConstraint("confidence IS NULL OR confidence BETWEEN 0 AND 1", name="ck_memory_version_confidence"),
    )


class RetrievalRun(Base):
    __tablename__ = "retrieval_run"
    retrieval_run_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    execution_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("workflow_execution.execution_id"))
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(36), nullable=False)
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    locality: Mapped[str] = mapped_column(String(8), nullable=False)
    requirement_version_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("requirement_version.requirement_version_id"))
    requirement_hash: Mapped[str | None] = mapped_column(String(64))
    snapshot_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("project_snapshot.project_snapshot_id"))
    snapshot_hash: Mapped[str | None] = mapped_column(String(64))
    acl_version: Mapped[str] = mapped_column(String(64), nullable=False)
    retrieval_policy_version: Mapped[str] = mapped_column(String(32), nullable=False)
    index_version: Mapped[str] = mapped_column(String(16), nullable=False)
    query_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    candidate_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    selected_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    token_budget: Mapped[int] = mapped_column(Integer, nullable=False)
    estimated_tokens: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(12), nullable=False)
    blocked_reason: Mapped[str | None] = mapped_column(String(64))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (
        CheckConstraint("status IN ('BUILT','CACHE_HIT','BLOCKED')", name="ck_retrieval_run_status"),
        CheckConstraint("(status = 'BLOCKED') = (blocked_reason IS NOT NULL)", name="ck_retrieval_run_blocked_reason"),
        Index("ix_retrieval_run_task", "task_id", "created_at"),
    )


class RetrievalItem(Base):
    __tablename__ = "retrieval_item"
    retrieval_item_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    retrieval_run_id: Mapped[str] = mapped_column(String(36), ForeignKey("retrieval_run.retrieval_run_id"), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    source_type: Mapped[str] = mapped_column(String(20), nullable=False)
    source_id: Mapped[str] = mapped_column(String(64), nullable=False)
    source_revision: Mapped[str | None] = mapped_column(String(96))
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    locator: Mapped[str | None] = mapped_column(Text)
    scores: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    freshness_status: Mapped[str] = mapped_column(String(12), nullable=False)
    acl_decision: Mapped[str] = mapped_column(String(8), nullable=False)
    included: Mapped[bool] = mapped_column(Boolean, nullable=False)
    selection_reason: Mapped[str | None] = mapped_column(String(64))
    exclusion_reason: Mapped[str | None] = mapped_column(String(64))
    token_estimate: Mapped[int] = mapped_column(Integer, nullable=False)
    __table_args__ = (
        UniqueConstraint("retrieval_run_id", "ordinal", name="uq_retrieval_item_ordinal"),
        CheckConstraint("acl_decision IN ('ALLOW','DENY')", name="ck_retrieval_item_acl"),
        CheckConstraint("NOT included OR acl_decision = 'ALLOW'", name="ck_retrieval_item_never_denied_included"),
        CheckConstraint("included = (exclusion_reason IS NULL)", name="ck_retrieval_item_exclusion_reason"),
    )


class ContextPacket(Base):
    __tablename__ = "context_packet"
    context_packet_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("task.task_id"), nullable=False)
    execution_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("workflow_execution.execution_id"))
    retrieval_run_id: Mapped[str] = mapped_column(String(36), ForeignKey("retrieval_run.retrieval_run_id"), nullable=False)
    requirement_version_id: Mapped[str] = mapped_column(String(36), ForeignKey("requirement_version.requirement_version_id"),
                                                        nullable=False)
    requirement_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_id: Mapped[str] = mapped_column(String(36), ForeignKey("project_snapshot.project_snapshot_id"), nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    locality: Mapped[str] = mapped_column(String(8), nullable=False)
    retrieval_policy_version: Mapped[str] = mapped_column(String(32), nullable=False)
    prompt_template_version: Mapped[str] = mapped_column(String(64), nullable=False)
    acl_version: Mapped[str] = mapped_column(String(64), nullable=False)
    token_budget: Mapped[int] = mapped_column(Integer, nullable=False)
    token_estimate: Mapped[int] = mapped_column(Integer, nullable=False)
    serialized_token_count: Mapped[int | None] = mapped_column(Integer)
    token_count_method: Mapped[str] = mapped_column(String(32), nullable=False)
    packet_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    content_artifact_id: Mapped[str] = mapped_column(String(36), ForeignKey("artifact_registry.artifact_id"), nullable=False)
    manifest: Mapped[dict] = mapped_column(JSON, nullable=False)
    planner_justification: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (
        CheckConstraint("token_estimate <= token_budget", name="ck_context_packet_within_budget"),
        CheckConstraint("token_budget <= 8000 OR (token_budget <= 12000 AND planner_justification IS NOT NULL)",
                        name="ck_context_packet_cap"),
        Index("ix_context_packet_task", "task_id", "created_at"),
    )


class ContextPacketItem(Base):
    __tablename__ = "context_packet_item"
    context_packet_id: Mapped[str] = mapped_column(String(36), ForeignKey("context_packet.context_packet_id"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    section: Mapped[str] = mapped_column(String(16), nullable=False)
    source_type: Mapped[str] = mapped_column(String(20), nullable=False)
    source_id: Mapped[str] = mapped_column(String(64), nullable=False)
    source_revision: Mapped[str | None] = mapped_column(String(96))
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    locator: Mapped[str | None] = mapped_column(Text)
    included_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    citation_ref: Mapped[str] = mapped_column(String(16), nullable=False)
    authority: Mapped[str] = mapped_column(String(24), nullable=False)


class RetrievalCache(Base):
    __tablename__ = "retrieval_cache"
    cache_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    cache_key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(32), nullable=False)
    context_packet_id: Mapped[str] = mapped_column(String(36), ForeignKey("context_packet.context_packet_id"), nullable=False)
    source_hash_set: Mapped[str] = mapped_column(String(64), nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)
    hit_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    invalidated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    invalidation_reason: Mapped[str | None] = mapped_column(String(64))
    __table_args__ = (
        Index("uq_retrieval_cache_live", "project_id", "cache_key_hash", "policy_version", unique=True,
              postgresql_where="invalidated_at IS NULL"),
    )


class CodeSymbol(Base):
    """A definition found by the code index (Python via ``ast``; other languages by pattern)."""
    __tablename__ = "code_symbol"
    symbol_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    index_file_id: Mapped[str] = mapped_column(String(36), ForeignKey("repository_index_file.index_file_id"),
                                               nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    qualname: Mapped[str] = mapped_column(String(512), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    __table_args__ = (
        CheckConstraint("kind IN ('CLASS','FUNCTION','METHOD','VARIABLE','TYPE','HEADING')", name="ck_code_symbol_kind"),
        Index("ix_code_symbol_project_name", "project_id", "name"),
        Index("ix_code_symbol_file", "index_file_id"),
    )


class CodeReference(Base):
    """A use of a name (call, attribute or import) inside an indexed file: the reference graph."""
    __tablename__ = "code_reference"
    reference_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    index_file_id: Mapped[str] = mapped_column(String(36), ForeignKey("repository_index_file.index_file_id"),
                                               nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    kind: Mapped[str] = mapped_column(String(12), nullable=False)
    line: Mapped[int] = mapped_column(Integer, nullable=False)
    __table_args__ = (
        CheckConstraint("kind IN ('CALL','IMPORT','ATTRIBUTE','NAME')", name="ck_code_reference_kind"),
        Index("ix_code_reference_project_name", "project_id", "name"),
        Index("ix_code_reference_file", "index_file_id"),
    )


class ResearchRun(Base):
    """Audit record of one research pass: the planned queries, the sources kept and how they were used."""
    __tablename__ = "research_run"
    research_run_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uuid_string)
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("project.project_id"), nullable=False)
    task_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("task.task_id"))
    purpose: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    queries: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    sources: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    __table_args__ = (
        CheckConstraint("status IN ('AVAILABLE','PARTIAL','NOT_CONFIGURED','SKIPPED','FAILED')",
                        name="ck_research_run_status"),
        Index("ix_research_run_task", "task_id", "created_at"),
    )
