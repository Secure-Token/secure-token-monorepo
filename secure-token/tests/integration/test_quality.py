# ruff: noqa: F811  (the shared ctx fixture is imported, so test parameters shadow it by design)
"""Child 10 acceptance: evaluation matrix gates, advisory semantic judge, diagnosis, bounded correction, benchmark."""
from __future__ import annotations

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from src.st_app import harness as h
from src.st_app.database import SessionLocal
from src.st_app.models import AcceptanceCriterion, Requirement, RequirementVersion
from src.st_app.quality import (
    QualityError,
    approve_correction,
    benchmark_report,
    evaluate_plan_task,
    freeze_suite,
    propose_correction,
    quality_report,
    record_benchmark_run,
    score_judgement,
)
from src.st_app.quality_models import (
    CorrectionPlan,
    CriterionResult,
    DiagnosisHypothesis,
    FailureEvent,
)
from tests.integration.test_context_retrieval import ctx  # noqa: F401
from tests.integration.test_harness import impl, make_plan, run_to_running


def add_criterion(ctx, code, criticality):
    with SessionLocal() as db:
        version_id = db.scalar(select(RequirementVersion.requirement_version_id).join(Requirement)
                               .where(Requirement.task_id == ctx["task_id"]))
        db.add(AcceptanceCriterion(requirement_version_id=version_id, criterion_code=code,
                                   description=f"{code} behaviour", criticality=criticality))
        db.flush()
        from src.st_app import artifacts as art
        from src.st_app.artifact_models import GeneratedArtifact

        art.refresh_staleness(db, ctx["task_id"])  # the contract changed: AC-referencing artifacts are regenerated
        for stale in db.scalars(select(GeneratedArtifact).where(GeneratedArtifact.task_id == ctx["task_id"],
                                                                GeneratedArtifact.status == "STALE")).all():
            fresh = art.regenerate(db, stale, user_id=ctx["owner"], reason=f"{code} added")
            art.accept_artifact(db, fresh, user_id=ctx["owner"], role="OWNER", content_hash=fresh.content_hash)
        db.commit()


def to_review(db, ctx, exit_code=0):
    task = run_to_running(db, project_id=ctx["project_id"])
    task.allowed_tools = [*task.allowed_tools, "run_tests"]
    h.submit_for_verification(db, task, worker_id="w1", summary="done")
    h.record_verification(db, task, worker_id="w1", passed=exit_code == 0,
                          evidence={"command": "pytest", "exit_code": exit_code, "operation_id": "op-1"})
    return task


def test_deterministic_pass_and_missing_evidence_is_never_pass(ctx):
    add_criterion(ctx, "AC-2", "NORMAL")
    make_plan(ctx, [h.TaskSpec(task_key="a", title="a", task_type="IMPLEMENTATION", role="IMPLEMENTER",
                                             objective="x", owner_id=ctx["owner"], write_paths=("src/auth.py",),
                                             allowed_tools=("read_file", "apply_patch"), acceptance_criteria=("AC-1", "AC-2"),
                                             verification={"command": "pytest", "criteria": ["AC-1"]})])
    with SessionLocal() as db:
        task = to_review(db, ctx)
        evaluation = evaluate_plan_task(db, task, actor_type="SYSTEM", actor_id="evaluator")
        db.commit()
        results = {r.criterion_code: r for r in db.scalars(select(CriterionResult).where(
            CriterionResult.evaluation_id == evaluation.evaluation_id))}
    assert results["AC-1"].status == "PASS" and results["AC-1"].evidence_refs == ["tool_operation:op-1"]
    assert results["AC-2"].status == "NOT_ASSESSED"
    assert evaluation.overall_status == "REVIEW" and "AC-2:NOT_ASSESSED:noncritical" in evaluation.gate_reasons
    with SessionLocal() as db, pytest.raises(DBAPIError, match="append-only"):
        db.execute(text("UPDATE criterion_result SET status = 'PASS' WHERE evaluation_id = :e"),
                   {"e": evaluation.evaluation_id})


def test_pass_without_evidence_is_rejected_by_the_database(ctx):
    make_plan(ctx, [impl("a", ctx["owner"], "src/auth.py")])
    with SessionLocal() as db:
        task = to_review(db, ctx)
        evaluation = evaluate_plan_task(db, task, actor_type="SYSTEM", actor_id="evaluator")
        criterion_id = db.scalar(select(AcceptanceCriterion.criterion_id).where(AcceptanceCriterion.criterion_code == "AC-1",
                                 AcceptanceCriterion.requirement_version_id == evaluation.requirement_version_id))
        db.add(CriterionResult(evaluation_id=evaluation.evaluation_id, criterion_id=criterion_id, criterion_code="X",
                               criticality="NORMAL", verification_family="SEMANTIC", evidence_refs=[], status="PASS",
                               evaluator_type="SEMANTIC", evaluator_version="v"))
        with pytest.raises(Exception, match="ck_criterion_pass_needs_evidence|uq_criterion_result"):
            db.flush()


def test_semantic_judge_is_advisory_and_cannot_pass_a_mandatory_criterion(ctx):
    refs = {"diff:1", "test:2"}
    good = {"evidence_refs": ["diff:1"], "confidence": 0.9, "rationale_summary": "ok", "limitations": "none",
            "scores": {"intent_alignment": 0.9, "completeness": 0.9, "constraint_adherence": 0.9, "clarity": 0.9}}
    assert score_judgement(good, refs)["advisory"] == "PASS"
    assert score_judgement({**good, "confidence": 0.5}, refs)["advisory"] == "HUMAN_REVIEW"
    low = {**good, "scores": dict.fromkeys(good["scores"], 0.5)}
    assert score_judgement(low, refs)["advisory"] == "FAIL"
    assert score_judgement({**good, "evidence_refs": ["invented:9"]}, refs)["advisory"] == "INVALID"
    assert score_judgement({**good, "evidence_refs": []}, refs)["advisory"] == "INVALID"
    make_plan(ctx, [h.TaskSpec(task_key="a", title="a", task_type="DOCS", role="DOC_GENERATOR", objective="x",
                               owner_id=ctx["owner"], acceptance_criteria=("AC-1",))])
    with SessionLocal() as db:
        task = run_to_running(db, project_id=ctx["project_id"])
        h.submit_for_verification(db, task, worker_id="w1", summary="docs")
        h.record_verification(db, task, worker_id="w1", passed=True, evidence={"method": "NONE_REQUIRED"})
        task_id = task.plan_task_id
        advisory = score_judgement(good, refs)
        evaluation = evaluate_plan_task(db, task, actor_type="SYSTEM", actor_id="evaluator", semantic={"AC-1": advisory},
                                        complaint="I don't like it")
        assert evaluation.overall_status == "REVIEW"  # semantic PASS on MANDATORY stays NOT_ASSESSED
        assert "AC-1:NOT_ASSESSED" in evaluation.gate_reasons
        assert "USER_COMPLAINT_RECORDED_NOT_EVIDENCE" in evaluation.gate_reasons
        db.commit()
    with SessionLocal() as db:
        task = db.get(h.PlanTask, task_id)
        human = evaluate_plan_task(db, task, actor_type="USER", actor_id=ctx["owner"], semantic={"AC-1": advisory},
                                   human={"AC-1": {"status": "PASS", "reviewer_id": ctx["owner"], "notes": "checked"}})
        assert human.overall_status == "PASS"
        db.commit()


def test_fail_diagnoses_then_bounded_correction_stops_on_repeated_identical_failure(ctx):
    make_plan(ctx, [impl("a", ctx["owner"], "src/auth.py")])
    verdict = {"AC-1": {"status": "FAIL", "reviewer_id": "rev", "notes": "still timing-unsafe"}}
    with SessionLocal() as db:
        task = run_to_running(db, project_id=ctx["project_id"])
        h.submit_for_verification(db, task, worker_id="w1", summary="x")
        h.record_verification(db, task, worker_id="w1", passed=True, evidence={"method": "NONE_REQUIRED"})
        evaluation = evaluate_plan_task(db, task, actor_type="USER", actor_id="rev", human=verdict)
        assert evaluation.overall_status == "FAIL" and task.state == "FAILED"
        failure = db.scalar(select(FailureEvent).where(FailureEvent.plan_task_id == task.plan_task_id))
        hypotheses = db.scalars(select(DiagnosisHypothesis).where(DiagnosisHypothesis.failure_id == failure.failure_id)).all()
        assert failure.category == "IMPLEMENTATION_DEFECT" and len(hypotheses) == 3  # competing hypotheses kept
        correction = propose_correction(db, failure, proposed_fix="use hmac.compare_digest")
        assert isinstance(correction, CorrectionPlan) and correction.status == "SCHEDULED"
        assert "FULL_SUITE_BEFORE_PASS" in correction.regression_scope
        successor = db.get(h.PlanTask, correction.successor_plan_task_id)
        assert successor.central_token_budget == task.central_token_budget - task.central_tokens_used  # remaining only
        db.commit()

        # the correction fails the same way -> identical signature twice -> STOPPED, no third attempt
        successor = run_to_running(db, project_id=ctx["project_id"])
        h.submit_for_verification(db, successor, worker_id="w1", summary="x")
        h.record_verification(db, successor, worker_id="w1", passed=True, evidence={"method": "NONE_REQUIRED"})
        evaluate_plan_task(db, successor, actor_type="USER", actor_id="rev", human=verdict)
        second = db.scalar(select(FailureEvent).where(FailureEvent.plan_task_id == successor.plan_task_id))
        stopped = propose_correction(db, second, proposed_fix="try again")
        assert isinstance(stopped, FailureEvent) and stopped.stop_reason == "REPEATED_IDENTICAL_FAILURE"
        db.commit()
        report = quality_report(db, ctx["project_id"])
    assert report["failures_by_category"]["IMPLEMENTATION_DEFECT"] == 2
    assert report["evaluations"]["FAIL"] == 2 and report["first_pass_acceptance"]["numerator"] == 0


def test_uncertain_cause_requires_owner_approval(ctx):
    make_plan(ctx, [impl("a", ctx["owner"], "src/auth.py")])
    with SessionLocal() as db:
        task = run_to_running(db, project_id=ctx["project_id"])
        h.transition(db, task, "FAILED", actor_type="WORKER", actor_id="w1", failure_code="WEIRD")
        from src.st_app.quality import record_failure
        failure = record_failure(db, task)
        assert failure.category == "UNKNOWN"
        correction = propose_correction(db, failure, proposed_fix="investigate")
        assert correction.status == "AWAITING_APPROVAL" and correction.requires_human_approval
        with pytest.raises(QualityError):
            approve_correction(db, correction, user_id=ctx["owner"], role="MEMBER")
        approve_correction(db, correction, user_id=ctx["owner"], role="OWNER")
        assert correction.status == "SCHEDULED"
        db.commit()


def _cases(labelled=True):
    cases = []
    for i in range(30):
        complexity = ("SIMPLE", "MODERATE", "COMPLEX")[i // 10]
        crit = {"id": "AC-1", "criticality": "CRITICAL", "expected": "PASS",
                "labelled_by": ["reviewer-a", "reviewer-b"] if labelled else ["reviewer-a"]}
        cases.append({"case_key": f"case-{i:02d}", "complexity": complexity, "category": "ATOMIC_FIX",
                      "requirement_hash": f"{i:064d}", "labels": {"criteria": [crit]}})
    return cases


def test_benchmark_freeze_rules_and_acceptance_report(ctx):
    with SessionLocal() as db:
        with pytest.raises(QualityError, match="exactly 30"):
            freeze_suite(db, name="b", version="1", repository_commit="abc", cases=_cases()[:10],
                         frozen_by_user_id=ctx["owner"])
        with pytest.raises(QualityError, match="two independent reviewers"):
            freeze_suite(db, name="b", version="1", repository_commit="abc", cases=_cases(labelled=False),
                         frozen_by_user_id=ctx["owner"])
        suite = freeze_suite(db, name=f"bench-{ctx['task_id'][:8]}", version="1", repository_commit="abc",
                             cases=_cases(), frozen_by_user_id=ctx["owner"])
        for repetition in (1, 2, 3):
            for strategy, tokens in (("BASELINE", 1000), ("OPTIMIZED", 600)):
                record_benchmark_run(db, suite.suite_id, strategy=strategy, repetition=repetition,
                                     configuration={"retrieval": strategy.lower()}, results=[
                                         {"case_key": c["case_key"], "central_tokens": tokens, "usage_coverage": 1.0,
                                          "accepted": True, "mandatory_pass_rate": 1.0, "critical_constraint_misses": 0,
                                          "latency_ms": 100} for c in _cases()])
        report = benchmark_report(db, suite.suite_id)
        db.rollback()
    assert round(report["token_reduction_pct"]) == 40 and report["accepted"]
    assert report["baseline"]["repetitions"] == 3 and report["optimized"]["per_class"]["COMPLEX"]["cases"] == 30


def test_benchmark_rejects_quality_drop_even_when_tokens_fall(ctx):
    with SessionLocal() as db:
        suite = freeze_suite(db, name=f"bench2-{ctx['task_id'][:8]}", version="1", repository_commit="abc",
                             cases=_cases(), frozen_by_user_id=ctx["owner"])
        for repetition in (1, 2, 3):
            for strategy, tokens, misses in (("BASELINE", 1000, 0), ("OPTIMIZED", 100, 1)):
                record_benchmark_run(db, suite.suite_id, strategy=strategy, repetition=repetition, configuration={},
                                     results=[{"case_key": c["case_key"], "central_tokens": None if i == 0 else tokens,
                                               "usage_coverage": 0.9 if i == 0 else 1.0, "accepted": True,
                                               "mandatory_pass_rate": 1.0, "critical_constraint_misses": misses if i == 1 else 0,
                                               "latency_ms": 50} for i, c in enumerate(_cases())])
        report = benchmark_report(db, suite.suite_id)
        db.rollback()
    assert not report["accepted"] and not report["acceptance"]["zero_critical_constraint_misses"]
    assert report["optimized"]["unknown_usage_results"] == 3  # NULL usage stays unknown, never zero
