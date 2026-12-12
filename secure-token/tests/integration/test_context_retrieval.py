"""Child 03 acceptance: blob store, incremental index, memory v2, ACL-first retrieval, packets, cache."""
from __future__ import annotations

import hashlib
from datetime import timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from src.st_app.context_models import (
    ArtifactAccessEvent,
    ArtifactBlob,
    ArtifactRegistry,
    ContextChunk,
    RepositoryIndexFile,
    RetrievalCache,
    RetrievalItem,
)
from src.st_app.context_service import (
    CHUNK_MAX,
    ContextError,
    MemoryConflict,
    PacketRequest,
    build_context_packet,
    chunk_source,
    create_memory,
    index_repository,
    invalidate_cache,
    read_artifact_bytes,
    resolve_memory_conflict,
    retrieval_metrics,
    revise_memory,
    store_artifact,
)
from src.st_app.database import SessionLocal
from src.st_app.main import app
from src.st_app.models import (
    AcceptanceCriterion,
    MemoryEntry,
    Project,
    ProjectSnapshot,
    Requirement,
    RequirementVersion,
    Task,
    utcnow,
)
from tests.support import provision_user, user_client

AUTH = '''"""Authentication helpers."""


def verify_password(candidate, stored):
    return candidate == stored


class SessionStore:
    def get(self, key):
        return key
'''
BILLING = '''from auth import verify_password


def charge(amount):
    return amount * 2
'''


def make_repo(root):
    (root / "src").mkdir()
    (root / "src" / "auth.py").write_text(AUTH)
    (root / "src" / "billing.py").write_text(BILLING)
    (root / "README.md").write_text("# Demo\n\nA demo repository.\n\n## Usage\n\nRun it.\n")
    (root / "settings.py").write_text("API_KEY = 'sk-live-should-never-be-indexed'\n")
    (root / "logo.bin").write_bytes(b"\x00\x01binary")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "dep.js").write_text("module.exports = 1\n")


def snapshot_items(root):
    items = []
    for path in sorted(p for p in root.rglob("*") if p.is_file() and "node_modules" not in p.parts):
        items.append({"path": path.relative_to(root).as_posix(),
                      "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "classification": "CURRENT"})
    return items


def accept_selected_artifacts(db, task_id: str, user_id: str) -> list[str]:
    """Run the child-07 flow (deterministic selection, accept manifest, generate, accept) so the harness gate passes."""
    from src.st_app import artifacts as art
    from src.st_app.artifact_models import ArtifactDecisionItem

    manifest = art.propose_manifest(db, task_id, user_id=user_id)
    art.accept_manifest(db, manifest.manifest_id, user_id=user_id, role="OWNER",
                        manifest_hash=art.manifest_view(db, manifest)["manifest_hash"])
    selected = []
    for item in db.scalars(select(ArtifactDecisionItem).where(ArtifactDecisionItem.manifest_id == manifest.manifest_id,
                                                              ArtifactDecisionItem.decision == "GENERATE")).all():
        artifact = art.generate_artifact(db, item, user_id=user_id)
        art.accept_artifact(db, artifact, user_id=user_id, role="OWNER", content_hash=artifact.content_hash)
        selected.append(item.artifact_type)
    db.commit()
    return sorted(selected)


@pytest.fixture
def ctx(tmp_path):
    make_repo(tmp_path)
    owner_id, _ = provision_user("Context owner")
    with SessionLocal() as db:
        from src.st_app.identity import add_owner_membership
        project = Project(owner_user_id=owner_id, name="ctx", repository_path=str(tmp_path), is_authorized=True)
        db.add(project)
        db.flush()
        add_owner_membership(db, project, owner_id)
        task = Task(project_id=project.project_id, user_id=owner_id, raw_request="fix auth", state="CREATED")
        db.add(task)
        db.flush()
        requirement = Requirement(task_id=task.task_id, stable_identifier="REQ-1", title="Fix password check")
        db.add(requirement)
        db.flush()
        version = RequirementVersion(requirement_id=requirement.requirement_id, version_no=1, readiness_state="R2",
                                     approval_state="APPROVED", description="verify_password must be constant time",
                                     requirement_hash="a" * 64, approved_at=utcnow(), approved_by_user_id=owner_id)
        db.add(version)
        db.flush()
        db.add(AcceptanceCriterion(requirement_version_id=version.requirement_version_id, criterion_code="AC-1",
                                   description="uses hmac.compare_digest", criticality="MANDATORY"))
        manifest = {"items": snapshot_items(tmp_path),
                    "requirement_document": {"requirement_version_id": version.requirement_version_id}}
        from src.st_app.snapshots import manifest_hash
        db.add(ProjectSnapshot(task_id=task.task_id, snapshot_kind="PRE", snapshot_hash="b" * 64,
                               manifest_json=manifest, status="APPROVED", manifest_hash=manifest_hash(manifest),
                               approved_by_user_id=owner_id, approved_at=utcnow()))
        db.commit()
        accept_selected_artifacts(db, task.task_id, owner_id)
        yield {"root": tmp_path, "owner": owner_id, "project_id": project.project_id, "task_id": task.task_id}


def request(ctx, **overrides):
    base = {"task_id": ctx["task_id"], "actor_type": "USER", "actor_id": ctx["owner"], "stage": "IMPLEMENTATION",
            "query": "verify_password auth"}
    base.update(overrides)
    return PacketRequest(**base)


def index(ctx, commit="c1"):
    with SessionLocal() as db:
        summary = index_repository(db, ctx["project_id"], actor_type="USER", actor_id=ctx["owner"], commit_sha=commit)
        db.commit()
        return summary


# ------------------------------------------------------------------ blob store
def test_blobs_are_hash_verified_and_deduplicated_only_within_scope(ctx, tmp_path):
    other_owner, _ = provision_user("Other owner")
    with SessionLocal() as db:
        a = store_artifact(db, data=b"same", kind="NOTE", mime_type="text/plain", classification="PROJECT_SHARED",
                           actor_type="USER", actor_id=ctx["owner"], project_id=ctx["project_id"])
        b = store_artifact(db, data=b"same", kind="NOTE", mime_type="text/plain", classification="PROJECT_SHARED",
                           actor_type="USER", actor_id=ctx["owner"], project_id=ctx["project_id"])
        p = store_artifact(db, data=b"same", kind="NOTE", mime_type="text/plain", classification="USER_PRIVATE",
                           actor_type="USER", actor_id=ctx["owner"])
        assert a.blob_id == b.blob_id and p.blob_id != a.blob_id  # no cross-scope dedup
        assert p.project_id is None and p.visibility == "PRIVATE"
        with pytest.raises(ContextError):
            store_artifact(db, data=b"x", kind="NOTE", mime_type="text/plain", classification="SECRET",
                           actor_type="USER", actor_id=ctx["owner"], project_id=ctx["project_id"])
        assert read_artifact_bytes(db, a.artifact_id, actor_type="USER", actor_id=ctx["owner"], purpose="t") == b"same"
        with pytest.raises(ContextError, match="artifact not found"):  # other user's private artifact
            read_artifact_bytes(db, p.artifact_id, actor_type="USER", actor_id=other_owner, purpose="t")
        assert db.scalar(select(ArtifactAccessEvent).where(ArtifactAccessEvent.artifact_id == a.artifact_id,
                                                           ArtifactAccessEvent.action == "READ"))
        # tamper with bytes on disk: the read refuses
        from src.st_app.context_service import _blob_path
        blob = db.get(ArtifactBlob, a.blob_id)
        _blob_path(blob.storage_key).write_bytes(b"evil")
        with pytest.raises(ContextError, match="hash"):
            read_artifact_bytes(db, a.artifact_id, actor_type="USER", actor_id=ctx["owner"], purpose="t")
        db.rollback()


def test_private_artifact_with_project_is_rejected_by_the_database(ctx):
    with SessionLocal() as db:
        blob = ArtifactBlob(dedupe_scope="x", sha256="0" * 64, byte_size=0, storage_key="00/" + "0" * 64 + "-" + "0" * 12)
        db.add(blob)
        db.flush()
        db.add(ArtifactRegistry(project_id=ctx["project_id"], owner_type="USER", owner_id=ctx["owner"],
                                artifact_kind="NOTE", blob_id=blob.blob_id, sha256="0" * 64, byte_size=0,
                                mime_type="text/plain", classification="USER_PRIVATE", visibility="PRIVATE",
                                created_by_actor_type="USER", created_by_actor_id=ctx["owner"]))
        with pytest.raises(IntegrityError):
            db.flush()


# ------------------------------------------------------------------ indexing
def test_index_excludes_secrets_binaries_and_ignored_dirs_and_is_incremental(ctx):
    first = index(ctx)
    assert first["indexed"] == 3 and first["exclusions"] == {"SECRET_DETECTED": 1, "BINARY": 1}
    with SessionLocal() as db:
        rows = {r.normalized_path: r for r in db.scalars(select(RepositoryIndexFile).where(
            RepositoryIndexFile.project_id == ctx["project_id"], RepositoryIndexFile.superseded_at.is_(None)))}
        assert "node_modules/dep.js" not in rows
        assert rows["settings.py"].status == "EXCLUDED" and rows["settings.py"].content_artifact_id is None
        assert not db.scalars(select(ContextChunk).where(ContextChunk.index_file_id == rows["settings.py"].index_file_id)).all()
        assert "verify_password" in rows["src/auth.py"].symbols and "auth" in rows["src/billing.py"].dependency_refs
        auth_chunks = {c.chunk_id for c in db.scalars(select(ContextChunk).where(
            ContextChunk.index_file_id == rows["src/auth.py"].index_file_id))}
    assert index(ctx, "c2") == {"indexed": 0, "reused": 5, "excluded": 0, "superseded": 0, "chunks_created": 0,
                                "exclusions": {}}
    (ctx["root"] / "src" / "billing.py").write_text(BILLING + "\n\ndef refund(x):\n    return -x\n")
    (ctx["root"] / "README.md").unlink()
    third = index(ctx, "c3")
    assert (third["indexed"], third["reused"], third["superseded"]) == (1, 3, 2)
    with SessionLocal() as db:
        still = {c.chunk_id for c in db.scalars(select(ContextChunk).join(RepositoryIndexFile).where(
            RepositoryIndexFile.normalized_path == "src/auth.py", RepositoryIndexFile.superseded_at.is_(None),
            RepositoryIndexFile.project_id == ctx["project_id"]))}
    assert still == auth_chunks  # unchanged file's chunks were not touched


def test_chunker_respects_symbol_boundaries_and_hard_max():
    chunks = chunk_source(AUTH, "python")
    assert {c["symbol"] for c in chunks} >= {"verify_password"}
    big = "\n".join(f"x_{i} = '{'y' * 60}'" for i in range(800))
    assert all(c["tokens"] <= CHUNK_MAX for c in chunk_source(big, "python"))
    assert chunk_source("", "python") == []


# ------------------------------------------------------------------ memory v2
def test_memory_versions_are_immutable_and_revisions_use_optimistic_concurrency(ctx):
    with SessionLocal() as db:
        entry = create_memory(db, actor_type="USER", actor_id=ctx["owner"], project_id=ctx["project_id"],
                              content="Use Postgres 16", subject_key="db.engine")
        revise_memory(db, entry.memory_id, expected_version_no=1, content="Use Postgres 17", actor_type="USER",
                      actor_id=ctx["owner"], change_reason="upgrade")
        with pytest.raises(MemoryConflict):
            revise_memory(db, entry.memory_id, expected_version_no=1, content="stale write", actor_type="USER",
                          actor_id=ctx["owner"], change_reason="late")
        db.commit()
        memory_id = entry.memory_id
    with SessionLocal() as db, pytest.raises(DBAPIError, match="append-only"):
        db.execute(text("UPDATE memory_version SET change_reason = 'x' WHERE memory_id = :m"), {"m": memory_id})
    with SessionLocal() as db, pytest.raises(ContextError, match="secret"):
        create_memory(db, actor_type="USER", actor_id=ctx["owner"], project_id=ctx["project_id"],
                      content="password: hunter2")


def test_disagreeing_memories_conflict_until_resolved(ctx):
    with SessionLocal() as db:
        old = create_memory(db, actor_type="USER", actor_id=ctx["owner"], project_id=ctx["project_id"],
                            content="Deploy on Fridays", subject_key="deploy.day", memory_kind="DECISION")
        new = create_memory(db, actor_type="USER", actor_id=ctx["owner"], project_id=ctx["project_id"],
                            content="Never deploy on Fridays", subject_key="deploy.day", memory_kind="DECISION")
        assert old.selection_status == new.selection_status == "CONFLICTING"  # newest is not authoritative
        db.commit()
        result = build_context_packet(db, request(ctx, query="deploy day"))
        assert not any(i["source_type"] == "MEMORY" for i in result["manifest"]["items"])
        assert result["manifest"]["excluded"].get("CONFLICTING") == 2
        resolve_memory_conflict(db, ctx["project_id"], "deploy.day", new.memory_id, resolver_user_id=ctx["owner"],
                                reason="policy")
        db.commit()
        result = build_context_packet(db, request(ctx, query="deploy day"))
        memories = [i for i in result["manifest"]["items"] if i["source_type"] == "MEMORY"]
        assert [m["source_id"] for m in memories] == [new.memory_id] and result["status"] == "BUILT"
        assert db.get(MemoryEntry, old.memory_id).selection_status == "SUPERSEDED"


def test_private_memory_has_no_project_and_never_enters_a_packet(ctx):
    with SessionLocal() as db:
        private = create_memory(db, actor_type="USER", actor_id=ctx["owner"], memory_kind="PRIVATE_USER",
                                content="my verify_password auth notes")
        assert private.project_id is None and private.scope == "PRIVATE"
        with pytest.raises(ContextError):
            create_memory(db, actor_type="USER", actor_id=ctx["owner"], memory_kind="PRIVATE_USER",
                          project_id=ctx["project_id"], content="x")
        db.commit()
        index(ctx)
        result = build_context_packet(db, request(ctx))
        assert private.memory_id not in {i["source_id"] for i in result["manifest"]["items"]}
        assert "my verify_password auth notes" not in result["text"]


# ------------------------------------------------------------------ retrieval / packets
def test_packet_is_bound_cited_ranked_and_within_budget(ctx):
    index(ctx)
    with SessionLocal() as db:
        result = build_context_packet(db, request(ctx, explicit_paths=["src/auth.py"]))
        db.commit()
    items = result["manifest"]["items"]
    assert result["status"] == "BUILT" and result["token_estimate"] <= result["token_budget"] == 8000
    assert items[0]["source_type"] == "REQUIREMENT" and items[1]["source_type"] == "ACCEPTANCE_CRITERION"
    sources = [i for i in items if i["source_type"] == "CHUNK"]
    assert sources[0]["locator"].startswith("src/auth.py")
    assert all(i["source_hash"] and i["source_revision"] for i in items)
    assert "sk-live" not in result["text"] and "node_modules" not in result["text"]
    assert "[S1]" in result["text"]


def test_local_and_complex_caps_and_context_window_ceiling(ctx):
    index(ctx)
    with SessionLocal() as db:
        local = build_context_packet(db, request(ctx, locality="LOCAL", model_context_window=8192))
        assert local["token_budget"] == min(4000, int(8192 * 0.15))
        complex_ = build_context_packet(db, request(ctx, planner_justification="touches 4 modules", query="charge"))
        assert complex_["token_budget"] == 12000
        db.commit()


def test_critical_context_is_never_dropped_to_fit(ctx):
    with SessionLocal() as db:
        result = build_context_packet(db, request(ctx, model_context_window=200))  # cap: 20% of 200
        db.commit()
    assert result["status"] == "BLOCKED" and result["blocked_reason"] == "CRITICAL_CONTEXT_EXCEEDS_BUDGET"


def test_stale_source_is_excluded_before_ranking(ctx):
    (ctx["root"] / "src" / "auth.py").write_text(AUTH + "\n# changed after the snapshot\n")
    index(ctx)
    with SessionLocal() as db:
        result = build_context_packet(db, request(ctx, explicit_paths=["src/auth.py"]))
        db.commit()
        assert not any((i["locator"] or "").startswith("src/auth.py") for i in result["manifest"]["items"])
        stale = db.scalars(select(RetrievalItem).where(RetrievalItem.retrieval_run_id == result["retrieval_run_id"],
                                                       RetrievalItem.exclusion_reason == "STALE_SNAPSHOT_MISMATCH")).all()
        assert stale and all(not i.included for i in stale)
        metrics = retrieval_metrics(db, ctx["project_id"])
    assert metrics["stale_included"] == 0 and metrics["unauthorized_included"] == 0


def test_unapproved_requirement_or_outsider_is_refused(ctx):
    outsider, _ = provision_user("Outsider")
    with SessionLocal() as db:
        with pytest.raises(ContextError) as exc:
            build_context_packet(db, request(ctx, actor_id=outsider))
        assert exc.value.code == "FORBIDDEN"
        db.execute(text("UPDATE requirement_version SET approval_state = 'PENDING' WHERE requirement_id IN "
                        "(SELECT requirement_id FROM requirement WHERE task_id = :t)"), {"t": ctx["task_id"]})
        result = build_context_packet(db, request(ctx))
        assert result["blocked_reason"] == "REQUIREMENT_NOT_APPROVED"
        db.rollback()


def test_cache_hits_then_invalidates_on_source_change(ctx):
    index(ctx)
    with SessionLocal() as db:
        first = build_context_packet(db, request(ctx))
        db.commit()
        second = build_context_packet(db, request(ctx))
        db.commit()
    assert second["status"] == "CACHE_HIT" and second["context_packet_id"] == first["context_packet_id"]
    with SessionLocal() as db:
        create_memory(db, actor_type="USER", actor_id=ctx["owner"], project_id=ctx["project_id"],
                      content="auth uses argon2", subject_key="auth.hash")
        db.commit()
        third = build_context_packet(db, request(ctx))
        db.commit()
        metrics = retrieval_metrics(db, ctx["project_id"])
    assert third["status"] == "BUILT" and third["context_packet_id"] != first["context_packet_id"]
    assert metrics["cache_hit_rate"]["numerator"] == 1 and metrics["cache_hit_rate"]["denominator"] == 3


def test_expired_memory_is_stale(ctx):
    with SessionLocal() as db:
        create_memory(db, actor_type="USER", actor_id=ctx["owner"], project_id=ctx["project_id"],
                      content="temporary auth freeze", subject_key="auth.freeze",
                      valid_from=utcnow() - timedelta(days=2), valid_to=utcnow() - timedelta(days=1))
        db.commit()
        result = build_context_packet(db, request(ctx, query="auth freeze"))
        db.commit()
    assert result["manifest"]["excluded"].get("STALE_EXPIRED") == 1


# ------------------------------------------------------------------ API
def test_api_memory_scopes_and_packet_visibility(ctx, tmp_path):
    from tests.integration.test_identity_rbac import (
        enroll_totp_and_reauth,
        invite_and_join,
        new_project,
    )
    owner = user_client(app, "API ctx owner")
    project_id = new_project(owner, tmp_path, "api-ctx")
    enroll_totp_and_reauth(owner)
    member = invite_and_join(owner, project_id, "MEMBER", "Ctx member")
    viewer = invite_and_join(owner, project_id, "VIEWER", "Ctx viewer")

    created = owner.post(f"/api/v1/projects/{project_id}/memories",
                         json={"content": "We use FastAPI", "memory_kind": "DECISION", "subject_key": "stack"})
    assert created.status_code == 201 and created.json()["version_no"] == 1
    assert member.post(f"/api/v1/projects/{project_id}/memories",
                       json={"content": "x", "memory_kind": "DECISION"}).status_code == 403
    assert viewer.post(f"/api/v1/projects/{project_id}/memories", json={"content": "x"}).status_code == 403
    assert member.post(f"/api/v1/projects/{project_id}/memories",
                       json={"content": "x", "memory_kind": "PRIVATE_USER"}).status_code == 422
    memory_id = created.json()["memory_id"]
    assert owner.post(f"/api/v1/memories/{memory_id}/revisions",
                      json={"expected_version_no": 9, "content": "y", "change_reason": "z"}).status_code == 409
    assert owner.post(f"/api/v1/memories/{memory_id}/revisions",
                      json={"expected_version_no": 1, "content": "We use FastAPI 1.x",
                            "change_reason": "pin"}).json()["version_no"] == 2

    mine = member.post("/api/v1/me/memories", json={"content": "personal note"}).json()
    assert mine["project_id"] is None and mine["scope"] == "PRIVATE"
    assert [m["memory_id"] for m in member.get("/api/v1/me/memories").json()] == [mine["memory_id"]]
    assert owner.get("/api/v1/me/memories").json() == []
    assert owner.post(f"/api/v1/me/memories/{mine['memory_id']}/revisions",
                      json={"expected_version_no": 1, "content": "hijack", "change_reason": "x"}).status_code == 404
    assert owner.post(f"/api/v1/memories/{mine['memory_id']}/revisions",
                      json={"expected_version_no": 1, "content": "hijack", "change_reason": "x"}).status_code == 404
    assert all(m["scope"] == "PROJECT" for m in viewer.get(f"/api/v1/projects/{project_id}/memories").json())
    outsider = user_client(app, "Ctx outsider")
    assert outsider.get(f"/api/v1/projects/{project_id}/memories").status_code == 404
    assert outsider.get(f"/api/v1/projects/{project_id}/retrieval-metrics").status_code == 404


def test_memory_revision_invalidates_only_packets_that_contain_it(ctx):
    """Scoped invalidation: a memory change leaves other cached packets live (no project-wide wipe)."""
    index(ctx)
    with SessionLocal() as db:
        without = build_context_packet(db, request(ctx))
        db.commit()
        entry = create_memory(db, actor_type="USER", actor_id=ctx["owner"], project_id=ctx["project_id"],
                              content="billing rounds half-even", subject_key="billing.rounding")
        db.commit()
        # the new entry is eligible, so the old packet is refused by its source hash set, not by a wipe
        with_memory = build_context_packet(db, request(ctx, query="billing rounding charge"))
        db.commit()
        assert with_memory["status"] == "BUILT"
        ids = {i["source_id"] for i in with_memory["manifest"]["items"]}
        assert entry.memory_id in ids
        old_row = db.scalar(select(RetrievalCache).where(
            RetrievalCache.context_packet_id == without["context_packet_id"]))
        assert old_row is not None and old_row.invalidated_at is None
        revise_memory(db, entry.memory_id, expected_version_no=1, content="billing rounds half-up",
                      actor_type="USER", actor_id=ctx["owner"], change_reason="corrected")
        db.commit()
        rows = {r.context_packet_id: r for r in db.scalars(select(RetrievalCache).where(
            RetrievalCache.project_id == ctx["project_id"])).all()}
        assert rows[with_memory["context_packet_id"]].invalidated_at is not None
        assert rows[with_memory["context_packet_id"]].invalidation_reason == "MEMORY_CHANGED"
        assert rows[without["context_packet_id"]].invalidated_at is None


def test_invalidate_cache_with_empty_source_list_is_a_no_op(ctx):
    index(ctx)
    with SessionLocal() as db:
        build_context_packet(db, request(ctx))
        db.commit()
        assert invalidate_cache(db, ctx["project_id"], "TEST", []) == 0
        assert invalidate_cache(db, ctx["project_id"], "TEST", ["not-in-any-packet"]) == 0
        assert invalidate_cache(db, ctx["project_id"], "TEST") == 1
        db.rollback()
