# ruff: noqa: F811  (the shared ctx fixture is imported, so test parameters shadow it by design)
"""Child 07 acceptance: deterministic selection, NO_ARTIFACT, mandatory contracts, binding, scoped staleness,
immutable history and the harness handoff gate."""
from __future__ import annotations

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from src.st_app import artifacts as art
from src.st_app.artifact_models import ArtifactDecisionManifest, GeneratedArtifact
from src.st_app.database import SessionLocal
from src.st_app.harness import HarnessError
from src.st_app.models import (
    AcceptanceCriterion,
    Requirement,
    RequirementVersion,
    utcnow,
)
from tests.integration.test_context_retrieval import ctx  # noqa: F401
from tests.integration.test_harness import impl, make_plan

BASE = {"task_category": "CHANGE", "modules": 1, "actors": 0, "acceptance_criteria": 1, "dependencies": 0,
        "security_boundary": False, "schema_change": False, "interface_change": False, "user_facing": False,
        "multi_step": False, "new_subsystem": False, "operator_setup": False, "multi_agent": False,
        "new_feature": False}


def generated(features):
    return {i["artifact_type"] for i in art.select_artifacts(features) if i["decision"] == "GENERATE"}


def test_selection_is_deterministic_and_matrix_driven():
    atomic = art.select_artifacts(BASE)
    assert atomic == art.select_artifacts(dict(BASE))
    assert generated(BASE) == {"TEST_PLAN"}
    assert any(i["artifact_type"] == "NO_ARTIFACT" and i["reason_code"] == "CONTRACT_SUFFICIENT" for i in atomic)
    assert all(i["rationale"] for i in atomic)  # every decision, including SKIP, carries its rationale
    schema = generated({**BASE, "schema_change": True, "interface_change": True})
    assert {"DATA_CONTRACT", "API_CONTRACT", "IMPLEMENTATION_PLAN", "TEST_PLAN"} <= schema
    feature = generated({**BASE, "new_feature": True, "user_facing": True, "actors": 2, "modules": 3})
    assert {"PRD", "UX_JOURNEY", "IMPLEMENTATION_PLAN", "TEST_PLAN"} <= feature and "ADR" not in feature
    assert generated({**BASE, "task_category": "DOCS"}) == {"DOCUMENT_BRIEF"}
    security = [i for i in art.select_artifacts({**BASE, "security_boundary": True}) if i["decision"] == "GENERATE"]
    assert {i["artifact_type"]: i["mandatory"] for i in security} == {"SECURITY_DECISION": True, "TEST_PLAN": True}


def test_fixture_flow_binds_artifacts_and_mandatory_cannot_be_skipped(ctx):
    with SessionLocal() as db:
        artifacts = db.scalars(select(GeneratedArtifact).where(GeneratedArtifact.task_id == ctx["task_id"])).all()
        # "verify_password must be constant time": the password keyword marks an auth boundary
        assert {a.artifact_type for a in artifacts} == {"SECURITY_DECISION", "TEST_PLAN"}
        for a in artifacts:
            assert a.status == "ACCEPTED" and a.requirement_hash == "a" * 64 and a.snapshot_hash == "b" * 64
            assert "AC-1" in a.source_refs and "## " in a.content_markdown
        test_plan = next(a for a in artifacts if a.artifact_type == "TEST_PLAN")
        assert "**AC-1** (MANDATORY)" in test_plan.content_markdown
        security = next(a for a in artifacts if a.artifact_type == "SECURITY_DECISION")
        assert "UNRESOLVED" in security.content_markdown and "Permission matrix" in security.unresolved
        manifest = db.scalar(select(ArtifactDecisionManifest).where(ArtifactDecisionManifest.task_id == ctx["task_id"]))
        with pytest.raises(HarnessError) as exc:  # accepted manifests are frozen
            art.waive_artifact(db, manifest.manifest_id, "TEST_PLAN", user_id=ctx["owner"], role="OWNER", reason="x")
        assert exc.value.code == "INVALID_STATE"
        with pytest.raises(DBAPIError, match="immutable"):
            db.execute(text("UPDATE generated_artifact SET content_markdown = 'x' WHERE artifact_id = :i"),
                       {"i": test_plan.artifact_id})
        db.rollback()


def _successor(db, ctx, *, ac_text: str, description: str = "verify_password must be constant time"):
    requirement_id = db.scalar(select(Requirement.requirement_id).where(Requirement.task_id == ctx["task_id"]))
    v2 = RequirementVersion(requirement_id=requirement_id, version_no=2, readiness_state="R2", approval_state="APPROVED",
                            description=description, requirement_hash="c" * 64, approved_at=utcnow(),
                            approved_by_user_id=ctx["owner"])
    db.add(v2)
    db.flush()
    db.add(AcceptanceCriterion(requirement_version_id=v2.requirement_version_id, criterion_code="AC-1",
                               description=ac_text, criticality="MANDATORY"))
    db.flush()
    return v2


def test_ac_change_stales_only_dependent_artifacts_and_regeneration_keeps_history(ctx):
    with SessionLocal() as db:
        _successor(db, ctx, ac_text="uses hmac.compare_digest and rejects empty passwords")
        assert art.refresh_staleness(db, ctx["task_id"]) == ["SECURITY_DECISION", "TEST_PLAN"]
        assert art.handoff_problems(db, ctx["task_id"], art.current_requirement(db, ctx["task_id"])
                                    .requirement_version_id) == ["ARTIFACT_MANIFEST_NOT_ACCEPTED"]
        manifest = art.propose_manifest(db, ctx["task_id"], user_id=ctx["owner"])
        art.accept_manifest(db, manifest.manifest_id, user_id=ctx["owner"], role="OWNER",
                            manifest_hash=art.manifest_view(db, manifest)["manifest_hash"])
        old = db.scalar(select(GeneratedArtifact).where(GeneratedArtifact.task_id == ctx["task_id"],
                                                        GeneratedArtifact.artifact_type == "TEST_PLAN"))
        new = art.regenerate(db, old, user_id=ctx["owner"], reason="AC-1 changed")
        assert new.version_no == 2 and new.supersedes_artifact_id == old.artifact_id and old.status == "SUPERSEDED"
        assert "rejects empty passwords" in new.content_markdown and new.requirement_hash == "c" * 64
        db.commit()


def test_harness_handoff_requires_accepted_current_artifacts(ctx):
    with SessionLocal() as db:
        db.execute(text("UPDATE generated_artifact SET status = 'STALE' WHERE task_id = :t AND artifact_type = "
                        "'TEST_PLAN'"), {"t": ctx["task_id"]})
        db.commit()
    with pytest.raises(HarnessError) as exc:
        make_plan(ctx, [impl("auth", ctx["owner"], "src/auth.py")])
    assert exc.value.code == "ARTIFACTS_NOT_ACCEPTED" and "TEST_PLAN_NOT_ACCEPTED" in str(exc.value)
