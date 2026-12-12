"""Child 10/14 APIs: evaluations, failures + diagnosis, corrections, quality KPIs, benchmark suites."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .authz import Principal, current_principal, require_project_role
from .database import get_db
from .harness import HarnessError
from .harness_models import ExecutionPlan, PlanTask
from .quality import (
    approve_correction,
    benchmark_report,
    evaluate_plan_task,
    freeze_suite,
    quality_report,
    record_benchmark_run,
)
from .quality_models import (
    BenchmarkSuite,
    CorrectionPlan,
    CriterionResult,
    DiagnosisHypothesis,
    FailureEvent,
    PlanEvaluation,
)

router = APIRouter()
READERS = ("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")
# Evaluation is internal: it measures whether the agents met the acceptance criteria and drives the retry policy.
# Owners and admins read it to investigate a task (for example before filing an insurance claim); others do not.
INTERNAL = ("OWNER", "ADMIN")


def _fail(error: HarnessError):
    raise HTTPException(error.status, f"{error.code}: {error}")


class HumanVerdict(BaseModel):
    status: str = Field(pattern="^(PASS|FAIL|PARTIAL|NOT_APPLICABLE)$")
    notes: str = Field(default="", max_length=2000)


class EvaluateIn(BaseModel):
    human: dict[str, HumanVerdict] = Field(default_factory=dict)
    complaint: str | None = Field(default=None, max_length=2000)


class SuiteIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=32)
    repository_commit: str = Field(min_length=7, max_length=64)
    cases: list[dict] = Field(min_length=30, max_length=30)


class RunIn(BaseModel):
    strategy: str = Field(pattern="^(BASELINE|OPTIMIZED)$")
    repetition: int = Field(ge=1, le=3)
    configuration: dict = Field(default_factory=dict)
    results: list[dict] = Field(min_length=30, max_length=30)


def _evaluation_view(db: Session, e: PlanEvaluation) -> dict:
    rows = db.scalars(select(CriterionResult).where(CriterionResult.evaluation_id == e.evaluation_id)
                      .order_by(CriterionResult.criterion_code)).all()
    return {"evaluation_id": e.evaluation_id, "plan_task_id": e.plan_task_id, "overall_status": e.overall_status,
            "gate_reasons": e.gate_reasons, "dimensions": e.dimensions, "evaluator_version": e.evaluator_version,
            "triggered_by": e.triggered_by, "requirement_hash": e.requirement_hash, "snapshot_hash": e.snapshot_hash,
            "post_manifest_hash": e.post_manifest_hash, "created_at": e.created_at.isoformat(),
            "criteria": [{"code": r.criterion_code, "criticality": r.criticality, "family": r.verification_family,
                          "status": r.status, "evaluator": r.evaluator_type, "evidence_refs": r.evidence_refs,
                          "rationale": r.rationale, "confidence": float(r.confidence) if r.confidence is not None else None,
                          "semantic_advisory": r.semantic_advisory} for r in rows]}


def _plan_task(db: Session, task_id: str, plan_task_id: str) -> PlanTask:
    row = db.get(PlanTask, plan_task_id)
    if row is None or db.get_one(ExecutionPlan, row.plan_id).task_id != task_id:
        raise HTTPException(404, "NOT_FOUND")
    return row


@router.post("/api/v1/tasks/{task_id}/plan-tasks/{plan_task_id}/evaluations", status_code=201)
def evaluate(task_id: str, plan_task_id: str, body: EvaluateIn,
             principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "REVIEWER", "MEMBER")),
             db: Session = Depends(get_db)):
    row = _plan_task(db, task_id, plan_task_id)
    if principal.user_id == row.owner_id and body.human:
        raise HTTPException(403, "SELF_REVIEW_FORBIDDEN: the task owner cannot adjudicate their own criteria")
    try:
        evaluation = evaluate_plan_task(
            db, row, actor_type="USER", actor_id=principal.user_id,
            triggered_by="USER_COMPLAINT" if body.complaint else "MANUAL", complaint=body.complaint,
            human={k: {**v.model_dump(), "reviewer_id": principal.user_id} for k, v in body.human.items()})
    except HarnessError as error:
        db.rollback()
        _fail(error)
    db.commit()
    return _evaluation_view(db, evaluation)


@router.get("/api/v1/tasks/{task_id}/evaluations")
def list_evaluations(task_id: str, principal: Principal = Depends(require_project_role(*INTERNAL)),
                     db: Session = Depends(get_db)):
    rows = db.scalars(select(PlanEvaluation).where(PlanEvaluation.task_id == task_id)
                      .order_by(PlanEvaluation.created_at.desc())).all()
    return [_evaluation_view(db, e) for e in rows]


@router.get("/api/v1/tasks/{task_id}/failures")
def list_failures(task_id: str, principal: Principal = Depends(require_project_role(*INTERNAL)),
                  db: Session = Depends(get_db)):
    plans = select(ExecutionPlan.plan_id).where(ExecutionPlan.task_id == task_id)
    failures = db.scalars(select(FailureEvent).where(FailureEvent.plan_id.in_(plans))
                          .order_by(FailureEvent.created_at)).all()
    out = []
    for f in failures:
        hyps = db.scalars(select(DiagnosisHypothesis).where(DiagnosisHypothesis.failure_id == f.failure_id)).all()
        corrections = db.scalars(select(CorrectionPlan).where(CorrectionPlan.failure_id == f.failure_id)).all()
        out.append({"failure_id": f.failure_id, "plan_task_id": f.plan_task_id, "category": f.category,
                    "severity": f.severity, "status": f.status, "stop_reason": f.stop_reason, "evidence": f.evidence,
                    "hypotheses": [{"category": h.category, "statement": h.statement, "status": h.status,
                                    "confidence": float(h.confidence), "supporting": h.supporting_evidence,
                                    "refuting": h.refuting_evidence, "next_check": h.next_check} for h in hyps],
                    "corrections": [{"correction_id": c.correction_id, "attempt_no": c.attempt_no, "status": c.status,
                                     "requires_human_approval": c.requires_human_approval,
                                     "failed_criteria": c.failed_criteria, "regression_scope": c.regression_scope,
                                     "successor_plan_task_id": c.successor_plan_task_id} for c in corrections]})
    return out


@router.post("/api/v1/tasks/{task_id}/corrections/{correction_id}/approve")
def approve(task_id: str, correction_id: str, principal: Principal = Depends(require_project_role("OWNER", "ADMIN")),
            db: Session = Depends(get_db)):
    correction = db.get(CorrectionPlan, correction_id)
    failure = db.get(FailureEvent, correction.failure_id) if correction else None
    if correction is None or failure is None or db.get_one(ExecutionPlan, failure.plan_id).task_id != task_id:
        raise HTTPException(404, "NOT_FOUND")
    try:
        approve_correction(db, correction, user_id=principal.user_id, role=principal.role)
    except HarnessError as error:
        db.rollback()
        _fail(error)
    db.commit()
    return {"correction_id": correction_id, "status": correction.status,
            "successor_plan_task_id": correction.successor_plan_task_id}


@router.get("/api/v1/projects/{project_id}/quality")
def project_quality(project_id: str, principal: Principal = Depends(require_project_role(*INTERNAL)),
                    db: Session = Depends(get_db)):
    return quality_report(db, project_id)


# Benchmark suites are platform-level evaluation assets (no project data); any signed-in user may read reports,
# freezing and recording runs is restricted to project OWNER/ADMIN of at least one project.
def _require_admin_somewhere(db: Session, principal: Principal) -> None:
    from .identity_models import ProjectMembership
    if db.scalar(select(ProjectMembership).where(ProjectMembership.user_id == principal.user_id,
                                                 ProjectMembership.membership_status == "ACTIVE",
                                                 ProjectMembership.role.in_(("OWNER", "ADMIN"))).limit(1)) is None:
        raise HTTPException(403, "FORBIDDEN: benchmark administration requires an OWNER/ADMIN role")


@router.post("/api/v1/benchmarks", status_code=201)
def create_suite(body: SuiteIn, principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    _require_admin_somewhere(db, principal)
    try:
        suite = freeze_suite(db, name=body.name, version=body.version, repository_commit=body.repository_commit,
                             cases=body.cases, frozen_by_user_id=principal.user_id)
    except HarnessError as error:
        db.rollback()
        _fail(error)
    db.commit()
    return {"suite_id": suite.suite_id, "dataset_hash": suite.dataset_hash}


@router.post("/api/v1/benchmarks/{suite_id}/runs", status_code=201)
def add_run(suite_id: str, body: RunIn, principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    _require_admin_somewhere(db, principal)
    try:
        run = record_benchmark_run(db, suite_id, strategy=body.strategy, repetition=body.repetition,
                                   configuration=body.configuration, results=body.results)
    except HarnessError as error:
        db.rollback()
        _fail(error)
    db.commit()
    return {"run_id": run.run_id}


@router.get("/api/v1/benchmarks")
def list_suites(principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    return [{"suite_id": s.suite_id, "name": s.name, "version": s.version, "dataset_hash": s.dataset_hash,
             "frozen_at": s.frozen_at.isoformat()} for s in db.scalars(select(BenchmarkSuite)).all()]


@router.get("/api/v1/benchmarks/{suite_id}/report")
def suite_report(suite_id: str, principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    if db.get(BenchmarkSuite, suite_id) is None:
        raise HTTPException(404, "NOT_FOUND")
    return benchmark_report(db, suite_id)
