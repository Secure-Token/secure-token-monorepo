# ruff: noqa: F811  (the shared ctx fixture is imported, so test parameters shadow it by design)
"""Auto planner: deterministic DEBUG/BUILD templates; a model proposal is an input that gates can reject."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from src.st_app import planner
from src.st_app.database import SessionLocal
from src.st_app.harness import HarnessError
from src.st_app.harness_models import PlanTask
from tests.integration.test_context_retrieval import ctx  # noqa: F401


def version(description="", **spec):
    return SimpleNamespace(description=description, formal_spec_json=spec)


def snapshot(*paths):
    return SimpleNamespace(manifest_json={"items": [{"path": p} for p in paths]})


@pytest.mark.parametrize(("desc", "spec", "expected"), [
    ("The failing test shows an off-by-one in pagination", {}, "DEBUG"),
    ("Fix the crash when the cart is empty", {}, "DEBUG"),
    ("Build a CLI todo app with add/list/done", {}, "BUILD"),
    ("Fix typo", {"task_category": "FEATURE"}, "BUILD"),  # explicit category wins over keywords
    ("Add export", {"task_category": "BUGFIX"}, "DEBUG"),
])
def test_classification_is_deterministic(desc, spec, expected):
    assert planner.classify(version(desc, **spec), {}) == expected


def test_localize_ranks_source_files_by_request_wording_and_finds_tests():
    snap = snapshot("src/pagination.py", "src/cart.py", "tests/test_pagination.py", "README.md")
    sources, tests = planner.localize(version("off-by-one in pagination page count"), snap)
    assert sources[0] == "src/pagination.py" and "README.md" not in sources
    assert tests == ["tests/test_pagination.py"]
    explicit, _ = planner.localize(version("x", write_paths=["src/cart.py", "../etc/passwd", "a/*"]), snap)
    assert explicit == ["src/cart.py"]  # traversal and wildcards never become write scope


def _rows(plan_id):
    with SessionLocal() as db:
        return {r.task_key: r for r in db.scalars(select(PlanTask).where(PlanTask.plan_id == plan_id)).all()}


def test_build_template_is_a_validated_research_design_impl_tests_verify_dag(ctx):
    with SessionLocal() as db:
        result = planner.auto_plan(db, ctx["task_id"], user_id=ctx["owner"], actor_role="OWNER")
        plan_id = result.plan.plan_id
        db.commit()
    assert (result.mode, result.source, result.rejected_proposal) == ("BUILD", "TEMPLATE", [])
    rows = _rows(plan_id)
    assert set(rows) == {"research", "design", "impl-core", "tests", "review", "verify"}
    assert rows["research"].write_paths == [] and rows["design"].write_paths == []
    assert rows["impl-core"].verification["command"] and rows["verify"].task_type == "TEST"
    assert rows["verify"].acceptance_criteria_ids  # bound to the approved criteria


def test_valid_model_proposal_shapes_modules_but_bad_paths_fall_back(ctx):
    good = {"modules": [{"name": "Auth Core", "write_paths": ["src/auth.py"], "objective": "harden"},
                        {"name": "billing", "write_paths": ["src/billing.py"]}]}
    with SessionLocal() as db:
        result = planner.auto_plan(db, ctx["task_id"], user_id=ctx["owner"], actor_role="OWNER",
                                   proposer=lambda context: good)
        plan_id = result.plan.plan_id
        db.commit()
    assert result.source == "MODEL_PROPOSAL"
    assert {"impl-auth-core", "impl-billing"} <= set(_rows(plan_id))

    evil = {"modules": [{"name": "x", "write_paths": ["../../etc", "/abs"]}]}
    with SessionLocal() as db:
        result = planner.auto_plan(db, ctx["task_id"], user_id=ctx["owner"], actor_role="OWNER",
                                   proposer=lambda context: evil)
        db.commit()
    assert result.source == "TEMPLATE" and any(r.startswith("PROPOSAL_PATH_REJECTED") for r in result.rejected_proposal)

    def broken(context):
        raise ValueError("model returned prose")
    with SessionLocal() as db:
        result = planner.auto_plan(db, ctx["task_id"], user_id=ctx["owner"], actor_role="OWNER", proposer=broken)
        db.commit()
    assert result.source == "TEMPLATE" and result.rejected_proposal == ["PROPOSAL_FAILED:ValueError"]


def test_overlapping_proposal_is_rejected_by_the_dag_gate_not_trusted(ctx):
    overlap = {"modules": [{"name": "a", "write_paths": ["src"]}, {"name": "b", "write_paths": ["src/auth.py"]}]}
    with SessionLocal() as db:
        result = planner.auto_plan(db, ctx["task_id"], user_id=ctx["owner"], actor_role="OWNER",
                                   proposer=lambda context: overlap)
        db.commit()
    assert result.source == "TEMPLATE"
    assert any("OVERLAPPING_WRITE_PATHS" in r for r in result.rejected_proposal)


def test_auto_plan_requires_the_same_gates_as_manual_plans(ctx):
    with SessionLocal() as db:
        from sqlalchemy import text
        db.execute(text("UPDATE project_snapshot SET status = 'STALE'"))
        with pytest.raises(HarnessError) as error:
            planner.auto_plan(db, ctx["task_id"], user_id=ctx["owner"], actor_role="OWNER")
        assert error.value.code == "SNAPSHOT_NOT_APPROVED"
        db.rollback()
