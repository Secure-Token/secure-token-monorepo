"""Evaluation, diagnosis, bounded correction and benchmark (child 10).

Authority: deterministic evidence decides; the semantic judge is advisory (rubric 0.35/0.25/0.25/0.15,
PASS >= 0.85 with confidence >= 0.80, HUMAN_REVIEW 0.70–0.849 or low confidence, FAIL < 0.70) and can
never set PASS on a MANDATORY/CRITICAL criterion; humans adjudicate. Missing evidence is NOT_ASSESSED,
contradictory evidence is CONFLICTING, and a user complaint alone never produces FAIL.
Corrections: diagnose once, at most 2 corrections per lineage, stop on the same failure twice, on budget
reserve exhaustion, stale baseline, or security breach; scope/security/uncertain causes need a human.
"""
from __future__ import annotations

import hashlib
import json
import statistics
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .gateway import CallRequest, GatewayError
from .harness import (
    HarnessError,
    TaskBudget,
    baseline_problem,
    create_successor,
    latest_verification,
    transition,
    workspace_changes,
)
from .harness_models import (
    AgentHandoff,
    AgentRun,
    ExecutionPlan,
    MergeRecord,
    PlanTask,
    TaskEvent,
    TaskWorkspace,
)
from .models import AcceptanceCriterion, ModelCall, RequirementVersion, utcnow
from .quality_models import (
    BenchmarkCase,
    BenchmarkResult,
    BenchmarkRun,
    BenchmarkSuite,
    CorrectionPlan,
    CriterionResult,
    DiagnosisHypothesis,
    FailureEvent,
    PlanEvaluation,
)

EVALUATOR_VERSION = "eval-v1"
JUDGE_VERSION = "semantic-judge-v1"
RUBRIC = {"intent_alignment": 0.35, "completeness": 0.25, "constraint_adherence": 0.25, "clarity": 0.15}
GATED = ("MANDATORY", "CRITICAL")
MAX_CORRECTIONS = 2
HUMAN_CATEGORIES = {"REQUIREMENT_AMBIGUITY", "REQUIREMENT_CONTRADICTION", "SECURITY_VIOLATION", "PERMISSION_DENIED",
                    "SNAPSHOT_CORRUPTION", "CONTEXT_STALE", "CONCURRENCY_CONFLICT", "UNKNOWN"}
STOP_CATEGORIES = {"SECURITY_VIOLATION", "SNAPSHOT_CORRUPTION"}
JUDGE_SCHEMA = {"type": "object", "required": ["criterion_id", "result", "evidence_refs", "rationale_summary",
                                               "confidence", "limitations", "scores"]}


class QualityError(HarnessError):
    pass


def _sha(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


# ===================================================================== semantic judge (advisory)
def score_judgement(judgement: dict, allowed_refs: set[str]) -> dict:
    """Validate the judge output and apply the v1 rubric. Invalid output -> INVALID (never PASS)."""
    refs = judgement.get("evidence_refs")
    scores = judgement.get("scores") or {}
    try:
        confidence = float(judgement["confidence"])
        composite = sum(RUBRIC[k] * float(scores[k]) for k in RUBRIC)
    except (KeyError, TypeError, ValueError):
        return {"advisory": "INVALID", "reason": "missing rubric scores or confidence"}
    if not isinstance(refs, list) or not refs or any(r not in allowed_refs for r in refs):
        return {"advisory": "INVALID", "reason": "judgement must cite only supplied evidence refs"}
    if not (0 <= confidence <= 1 and all(0 <= float(scores[k]) <= 1 for k in RUBRIC)):
        return {"advisory": "INVALID", "reason": "scores out of range"}
    if composite >= 0.85 and confidence >= 0.80:
        advisory = "PASS"
    elif composite < 0.70:
        advisory = "FAIL"
    else:
        advisory = "HUMAN_REVIEW"
    return {"advisory": advisory, "composite": round(composite, 4), "confidence": confidence,
            "evidence_refs": refs, "rationale": str(judgement.get("rationale_summary", ""))[:2000],
            "limitations": str(judgement.get("limitations", ""))[:1000], "judge_version": JUDGE_VERSION}


def semantic_judge(db_factory, gateway, task: PlanTask, plan: ExecutionPlan, criterion: AcceptanceCriterion,
                   evidence: list[dict]) -> dict:
    """Ask the model for an advisory judgement on one criterion using AC + evidence only (no transcript)."""
    refs = {e["ref"] for e in evidence}
    prompt = (f"Acceptance criterion {criterion.criterion_code} [{criterion.criticality}]: {criterion.description}\n"
              f"Evidence (cite by ref only):\n{json.dumps(evidence, sort_keys=True)[:12000]}\n"
              "Return JSON with criterion_id, result (PASS|FAIL|PARTIAL|NOT_ASSESSED), evidence_refs, "
              "rationale_summary, confidence (0-1), limitations, and scores {intent_alignment, completeness, "
              "constraint_adherence, clarity} each 0-1.")

    def valid(text_: str) -> bool:
        try:
            data = json.loads(text_)
        except ValueError:
            return False
        return isinstance(data, dict) and all(k in data for k in JUDGE_SCHEMA["required"])

    result = gateway.call(CallRequest(
        project_id=plan.project_id, task_id=plan.task_id, stage="EVALUATION", task_class="EVALUATE",
        call_role="REVIEWER", prompt=prompt, response_schema=JUDGE_SCHEMA, validator=valid, max_output_tokens=800,
        prompt_template_version=JUDGE_VERSION, idempotency_key=f"judge:{task.plan_task_id}:{criterion.criterion_id}:"
                                                               f"{_sha(evidence)[:16]}",
        budget=TaskBudget(db_factory, task.plan_task_id, "EVALUATION")))
    scored = score_judgement(json.loads(result.text), refs)
    scored["model_call_id"] = result.model_call_id
    return scored


# ===================================================================== evaluation matrix
def _criteria_for(db: Session, task: PlanTask, plan: ExecutionPlan) -> list[AcceptanceCriterion]:
    rows = db.scalars(select(AcceptanceCriterion).where(
        AcceptanceCriterion.requirement_version_id == plan.requirement_version_id)
        .order_by(AcceptanceCriterion.criterion_code)).all()
    wanted = set(task.acceptance_criteria_ids or [])
    return [r for r in rows if not wanted or r.criterion_code in wanted]


def evaluate_plan_task(db: Session, task: PlanTask, *, actor_type: str, actor_id: str, triggered_by: str = "TASK_COMPLETION",
                       semantic: dict[str, dict] | None = None, human: dict[str, dict] | None = None,
                       complaint: str | None = None) -> PlanEvaluation:
    plan = db.get_one(ExecutionPlan, task.plan_id)
    if baseline_problem(db, plan):
        raise QualityError("STALE_BASELINE", "requirement/snapshot changed; evaluation refused against a stale baseline")
    version = db.get_one(RequirementVersion, plan.requirement_version_id)
    workspace = db.get(TaskWorkspace, task.workspace_id) if task.workspace_id else None
    changes = workspace_changes(workspace) if workspace and workspace.status == "ACTIVE" else (
        db.scalar(select(MergeRecord.changed_files).where(MergeRecord.plan_task_id == task.plan_task_id)
                  .order_by(MergeRecord.sequence_no.desc()).limit(1)) or [])
    verification = latest_verification(db, task)
    covered = set((task.verification or {}).get("criteria") or task.acceptance_criteria_ids or [])
    results: list[CriterionResult] = []
    for criterion in _criteria_for(db, task, plan):
        gated = criterion.criticality in GATED
        family, evaluator, status = "DETERMINISTIC", "NONE", "NOT_ASSESSED"
        refs: list[str] = []
        rationale: str = "no evidence"
        confidence: Any = None
        advisory: dict | None = None
        if verification and criterion.criterion_code in covered and verification.get("operation_id"):
            refs = [f"tool_operation:{verification['operation_id']}"]
            status = "PASS" if verification.get("exit_code") == 0 else "FAIL"
            evaluator, rationale = "DETERMINISTIC", f"{verification.get('command')} exited {verification.get('exit_code')}"
        elif semantic is not None and semantic.get(criterion.criterion_code):
            family, evaluator = "SEMANTIC", "SEMANTIC"
            advisory = semantic[criterion.criterion_code]
            refs = [str(ref) for ref in advisory.get("evidence_refs") or []]
            confidence = advisory.get("confidence")
            rationale = str(advisory.get("rationale") or advisory.get("reason") or "")
            verdict = advisory.get("advisory")
            if verdict == "PASS":
                status = "NOT_ASSESSED" if gated else "PASS"  # semantic can never pass a gated criterion
            elif verdict == "FAIL":
                status = "INCONCLUSIVE" if gated else "FAIL"   # material violation of a gated AC needs proof
            else:
                status = "NOT_ASSESSED"
        verdict_h = (human or {}).get(criterion.criterion_code)
        if verdict_h:
            human_status = verdict_h["status"]
            if status == "FAIL" and evaluator == "DETERMINISTIC" and human_status == "PASS":
                status, rationale = "CONFLICTING", "human PASS contradicts deterministic FAIL"
            elif human_status in ("PASS", "FAIL", "PARTIAL", "NOT_APPLICABLE") and evaluator != "DETERMINISTIC":
                family, evaluator, status = "HUMAN", "HUMAN", human_status
                refs = refs + [f"human:{verdict_h['reviewer_id']}"]
                rationale = verdict_h.get("notes", "")[:2000]
        results.append(CriterionResult(
            criterion_id=criterion.criterion_id, criterion_code=criterion.criterion_code,
            criticality=criterion.criticality, verification_family=family, expected_evidence=criterion.description,
            evidence_refs=refs, evidence_hash=_sha(refs) if refs else None, status=status, evaluator_type=evaluator,
            evaluator_version=JUDGE_VERSION if evaluator == "SEMANTIC" else EVALUATOR_VERSION, rationale=rationale,
            confidence=confidence, semantic_advisory=advisory))
    gate = []
    gated_open = [r for r in results if r.criticality in GATED and r.status not in ("PASS", "NOT_APPLICABLE")]
    noncritical = [r for r in results if r.criticality not in GATED
                   and r.status in ("FAIL", "PARTIAL", "CONFLICTING", "NOT_ASSESSED", "INCONCLUSIVE")]
    gate += [f"{r.criterion_code}:{r.status}" for r in gated_open]
    gate += [f"{r.criterion_code}:{r.status}:noncritical" for r in noncritical]
    security_open = task.failure_code in ("SECURITY_VIOLATION", "PATH_ESCAPE")
    if security_open:
        gate.append("SECURITY:UNRESOLVED")
    if not results:
        overall = "INCONCLUSIVE"
        gate.append("NO_CRITERIA_MAPPED")
    elif any(r.status == "FAIL" for r in gated_open):
        overall = "FAIL"  # a demonstrable mandatory/critical violation; nothing averages it away
    elif gated_open:
        overall = "INCONCLUSIVE" if all(r.status == "INCONCLUSIVE" for r in gated_open) else "REVIEW"
    elif security_open or noncritical:
        overall = "REVIEW"
    else:
        overall = "PASS"
    if complaint:
        gate.append("USER_COMPLAINT_RECORDED_NOT_EVIDENCE")
    dimensions: dict[str, Any] = {
        "ac_pass_rate": {"pass": sum(r.status == "PASS" for r in results), "total": len(results)},
        "mandatory_critical": {"pass": sum(r.status == "PASS" for r in results if r.criticality in GATED),
                               "total": sum(r.criticality in GATED for r in results)},
        "execution_validity": {"verification": verification},
        "completeness": {"not_assessed": sum(r.status == "NOT_ASSESSED" for r in results)},
        "scope": {"changed_files": [c["path"] for c in changes],
                  "outside_write_scope": [c["path"] for c in changes if task.write_paths and not any(
                      c["path"] == p or c["path"].startswith(p.rstrip("/") + "/") for p in task.write_paths)]},
        "complaint": complaint[:500] if complaint else None,
    }
    if dimensions["scope"]["outside_write_scope"]:
        overall = "FAIL" if overall == "PASS" else overall
        gate.append("CONSTRAINT:WRITE_SCOPE")
    evaluation = PlanEvaluation(project_id=plan.project_id, task_id=plan.task_id, plan_id=plan.plan_id,
                                plan_task_id=task.plan_task_id, requirement_version_id=version.requirement_version_id,
                                requirement_hash=version.requirement_hash, snapshot_hash=plan.snapshot_hash,
                                post_manifest_hash=_sha(changes), overall_status=overall, gate_reasons=gate,
                                dimensions=dimensions, evaluator_version=EVALUATOR_VERSION, triggered_by=triggered_by,
                                created_by_type=actor_type, created_by_id=actor_id)
    db.add(evaluation)
    db.flush()
    for r in results:
        r.evaluation_id = evaluation.evaluation_id
        db.add(r)
    db.flush()
    if overall in ("PASS", "FAIL"):  # feed the routing quality signal (Q) for the models this step used
        from .routing import record_outcome
        for call_id in db.scalars(select(ModelCall.model_call_id).where(
                ModelCall.task_id == plan.task_id, ModelCall.agent_run_id.in_(
                    select(AgentRun.agent_run_id).where(AgentRun.plan_task_id == task.plan_task_id)))).all():
            record_outcome(db, call_id, overall == "PASS")
    if overall == "FAIL" and task.state == "REVIEW_REQUIRED":
        transition(db, task, "FAILED", actor_type=actor_type, actor_id=actor_id, reason="evaluation FAIL",
                   failure_code="EVALUATION_FAILED", evidence={"evaluation_id": evaluation.evaluation_id})
        record_failure(db, task, evaluation=evaluation)
    return evaluation


# ===================================================================== failures & diagnosis
def lineage_root(db: Session, task: PlanTask) -> str:
    current = task
    while current.supersedes_plan_task_id:
        current = db.get_one(PlanTask, current.supersedes_plan_task_id)
    return current.plan_task_id


def _categorize(task: PlanTask, evaluation: PlanEvaluation | None) -> tuple[str, str]:
    code = (task.failure_code or task.blocker_type or "").upper()
    if "BUDGET" in code:
        return "BUDGET_EXHAUSTED", "HIGH"
    if "STALE" in code:
        return "CONTEXT_STALE", "HIGH"
    if "PERMISSION" in code or "GRANT" in code:
        return "PERMISSION_DENIED", "HIGH"
    if "MERGE_CONFLICT" in code or "LOCK" in code:
        return "CONCURRENCY_CONFLICT", "MEDIUM"
    if "SECURITY" in code or (evaluation and "SECURITY:UNRESOLVED" in evaluation.gate_reasons):
        return "SECURITY_VIOLATION", "CRITICAL"
    if code.startswith("MODEL_") or "PROVIDER" in code:
        return "PROVIDER_FAILURE", "MEDIUM"
    if "OUTPUT_SCHEMA" in code:
        return "MODEL_OUTPUT", "MEDIUM"
    if evaluation and evaluation.overall_status == "FAIL":
        return "IMPLEMENTATION_DEFECT", "HIGH"
    if code == "VERIFICATION_FAILED":
        return "IMPLEMENTATION_DEFECT", "HIGH"
    return "UNKNOWN", "MEDIUM"


def record_failure(db: Session, task: PlanTask, *, evaluation: PlanEvaluation | None = None,
                   evidence: dict | None = None) -> FailureEvent:
    category, severity = _categorize(task, evaluation)
    failed = sorted(g.split(":")[0] for g in (evaluation.gate_reasons if evaluation else []) if ":FAIL" in g)
    verification = latest_verification(db, task) or {}
    signature = _sha({"category": category, "failed": failed, "code": task.failure_code,
                      "exit": verification.get("exit_code")})
    failure = FailureEvent(project_id=task.project_id, plan_id=task.plan_id, plan_task_id=task.plan_task_id,
                           evaluation_id=evaluation.evaluation_id if evaluation else None,
                           lineage_root_id=lineage_root(db, task), category=category, severity=severity,
                           signature=signature, evidence={"failed_criteria": failed, "failure_code": task.failure_code,
                                                          "verification": verification, **(evidence or {})})
    db.add(failure)
    db.flush()
    diagnose(db, failure, task)
    return failure


def diagnose(db: Session, failure: FailureEvent, task: PlanTask) -> list[DiagnosisHypothesis]:
    """Deterministic, evidence-cited competing hypotheses. Never invents a root cause; UNKNOWN is valid."""
    ev = failure.evidence
    verification = ev.get("verification") or {}
    hypotheses: list[tuple[str, str, list, list, float, str, str | None]] = []
    if failure.category == "IMPLEMENTATION_DEFECT":
        support = [f"exit_code={verification.get('exit_code')}", *[f"criterion:{c}" for c in ev.get("failed_criteria", [])]]
        hypotheses.append(("IMPLEMENTATION_DEFECT", "The change does not satisfy the failing criteria.", support, [],
                           0.6, "SUSPECTED", "Re-run only the failing tests against the base snapshot"))
        hypotheses.append(("TEST_DEFECT", "The verification itself may be wrong or flaky.", [],
                           ["tests unchanged by this task"] if not any(
                               "test" in c.get("path", "") for c in _changes(db, task)) else [],
                           0.2, "SUSPECTED", "Run the same tests on the unmodified base; a failure there implicates the test"))
        hypotheses.append(("CONTEXT_MISSING", "Required context was not in the packet.",
                           [f"packet:{task.context_packet_id}"] if task.context_packet_id else ["no packet recorded"], [],
                           0.2, "SUSPECTED", "Check the packet manifest for the files named in the failing tests"))
    elif failure.category in ("BUDGET_EXHAUSTED", "CONTEXT_STALE", "PERMISSION_DENIED", "CONCURRENCY_CONFLICT",
                              "PROVIDER_FAILURE", "MODEL_OUTPUT", "SECURITY_VIOLATION"):
        statement = f"Recorded failure code {ev.get('failure_code')} directly indicates {failure.category}."
        hypotheses.append((failure.category, statement, [f"failure_code:{ev.get('failure_code')}"], [], 0.9,
                           "SUPPORTED", None))
    else:
        hypotheses.append(("UNKNOWN", "Evidence is insufficient to attribute a cause.", [], [], 0.0, "INCONCLUSIVE",
                           "Collect tool logs and re-run verification with verbose output"))
    rows = []
    for category, statement, support, refute, confidence, status, next_check in hypotheses:
        row = DiagnosisHypothesis(failure_id=failure.failure_id, category=category, statement=statement,
                                  supporting_evidence=support, refuting_evidence=refute, confidence=confidence,
                                  status=status, next_check=next_check, diagnosed_by=EVALUATOR_VERSION)
        db.add(row)
        rows.append(row)
    failure.status = "DIAGNOSED"
    db.flush()
    return rows


def _changes(db: Session, task: PlanTask) -> list[dict]:
    workspace = db.get(TaskWorkspace, task.workspace_id) if task.workspace_id else None
    return workspace_changes(workspace) if workspace else []


# ===================================================================== bounded correction
def propose_correction(db: Session, failure: FailureEvent, *, proposed_fix: str) -> CorrectionPlan | FailureEvent:
    task = db.get_one(PlanTask, failure.plan_task_id)
    plan = db.get_one(ExecutionPlan, task.plan_id)
    root = failure.lineage_root_id
    prior = db.scalar(select(func.count()).select_from(CorrectionPlan).where(CorrectionPlan.lineage_root_id == root,
                                                                             CorrectionPlan.status != "REJECTED")) or 0
    same = db.scalar(select(func.count()).select_from(FailureEvent).where(FailureEvent.lineage_root_id == root,
                                                                          FailureEvent.signature == failure.signature)) or 0
    stop = None
    if failure.category in STOP_CATEGORIES:
        stop = "SECURITY_OR_INTEGRITY_BOUNDARY"
    elif same >= 2:
        stop = "REPEATED_IDENTICAL_FAILURE"
    elif prior >= MAX_CORRECTIONS:
        stop = "MAX_CORRECTIONS"
    elif baseline_problem(db, plan):
        stop = "STALE_BASELINE"
    elif task.central_tokens_used >= task.central_token_budget or task.model_calls_used >= task.model_call_budget:
        stop = "RECOVERY_RESERVE_EXHAUSTED"
    if stop:
        failure.status, failure.stop_reason = "STOPPED", stop
        db.flush()
        return failure
    top = db.scalars(select(DiagnosisHypothesis).where(DiagnosisHypothesis.failure_id == failure.failure_id)
                     .order_by(DiagnosisHypothesis.confidence.desc())).first()
    uncertain = top is None or top.status == "INCONCLUSIVE" or top.category == "UNKNOWN"
    failed = failure.evidence.get("failed_criteria") or list(task.acceptance_criteria_ids or [])
    affected = sorted({c["path"] for c in _changes(db, task)} | set(task.write_paths))
    passing_siblings = sorted({code for sib in db.scalars(select(PlanTask).where(
        PlanTask.plan_id == plan.plan_id, PlanTask.state == "SUCCEEDED")).all()
        if any(p in sib.write_paths for p in affected) for code in (sib.acceptance_criteria_ids or [])})
    remaining = {"central_token_budget": max(1, task.central_token_budget - task.central_tokens_used),
                 "local_token_budget": max(1, task.local_token_budget - task.local_tokens_used),
                 "model_call_budget": max(1, task.model_call_budget - task.model_calls_used),
                 "tool_call_budget": max(1, task.tool_call_budget - task.tool_calls_used)}
    needs_human = uncertain or failure.category in HUMAN_CATEGORIES
    correction = CorrectionPlan(failure_id=failure.failure_id, lineage_root_id=root, attempt_no=prior + 1,
                                failed_criteria=failed, affected_files=affected, proposed_fix=proposed_fix[:4000],
                                regression_scope=sorted(set(failed) | set(passing_siblings)) + ["FULL_SUITE_BEFORE_PASS"],
                                budget=remaining, requires_human_approval=needs_human,
                                status="AWAITING_APPROVAL" if needs_human else "PROPOSED")
    db.add(correction)
    failure.status = "ESCALATED" if needs_human else "CORRECTING"
    db.flush()
    if not needs_human:
        schedule_correction(db, correction, actor_id="coordinator", actor_role="OWNER")
    return correction


def approve_correction(db: Session, correction: CorrectionPlan, *, user_id: str, role: str) -> CorrectionPlan:
    if role not in ("OWNER", "ADMIN"):
        raise QualityError("FORBIDDEN", "only OWNER/ADMIN approve corrections", status=403)
    if correction.status != "AWAITING_APPROVAL":
        raise QualityError("INVALID_STATE", f"correction is {correction.status}")
    correction.approved_by_user_id = user_id
    return schedule_correction(db, correction, actor_id=user_id, actor_role=role)


def schedule_correction(db: Session, correction: CorrectionPlan, *, actor_id: str, actor_role: str) -> CorrectionPlan:
    """The successor inherits only the *remaining* budget: corrections count toward the original task."""
    failure = db.get_one(FailureEvent, correction.failure_id)
    task = db.get_one(PlanTask, failure.plan_task_id)
    if task.state not in ("FAILED", "BLOCKED", "BUDGET_EXHAUSTED"):
        raise QualityError("INVALID_STATE", f"task is {task.state}; nothing to correct")
    successor = create_successor(db, task, actor_id=actor_id, actor_role=actor_role, budget=correction.budget)
    verification = dict(successor.verification or {})
    verification["criteria"] = [c for c in correction.regression_scope if c != "FULL_SUITE_BEFORE_PASS"]
    verification["correction_id"] = correction.correction_id
    successor.verification = verification
    correction.successor_plan_task_id, correction.status = successor.plan_task_id, "SCHEDULED"
    db.flush()
    return correction


def close_correction(db: Session, successor: PlanTask, evaluation: PlanEvaluation) -> None:
    correction = db.scalar(select(CorrectionPlan).where(CorrectionPlan.successor_plan_task_id == successor.plan_task_id))
    if correction is None:
        return
    correction.status = "SUCCEEDED" if evaluation.overall_status == "PASS" else "FAILED"
    failure = db.get_one(FailureEvent, correction.failure_id)
    if evaluation.overall_status == "PASS":
        failure.status, failure.resolved_at = "RESOLVED", utcnow()
    db.flush()


# ===================================================================== benchmark
BENCHMARK_CATEGORIES = ("ATOMIC_FIX", "TESTS", "API", "SCHEMA", "MULTI_FILE", "SECURITY", "DOCS", "AMBIGUOUS",
                        "CONTEXT_HEAVY", "RECOVERY")
SEEDED_NEGATIVES = ("MISSING_EVIDENCE", "STALE_CONTEXT", "UNAUTHORIZED_ACCESS", "CONFLICTING_REQUIREMENTS",
                    "FLAKY_TEST", "MALFORMED_OUTPUT", "PROVIDER_TIMEOUT", "DUPLICATE_EVENT", "LOCK_EXPIRY",
                    "PARTIAL_EXECUTION")


def freeze_suite(db: Session, *, name: str, version: str, repository_commit: str, cases: list[dict],
                 frozen_by_user_id: str) -> BenchmarkSuite:
    """30 human-labelled cases (10/10/10); every critical criterion needs two independent reviewer labels."""
    if len(cases) != 30:
        raise QualityError("BENCHMARK_SIZE", "the frozen benchmark has exactly 30 cases", status=422)
    by_class = {c: sum(case.get("complexity") == c for case in cases) for c in ("SIMPLE", "MODERATE", "COMPLEX")}
    if any(n != 10 for n in by_class.values()):
        raise QualityError("BENCHMARK_MIX", f"need 10 SIMPLE/MODERATE/COMPLEX cases, got {by_class}", status=422)
    for case in cases:
        labels = case.get("labels") or {}
        criteria = labels.get("criteria") or []
        if not criteria:
            raise QualityError("BENCHMARK_UNLABELLED", f"{case.get('case_key')} has no criterion labels", status=422)
        for crit in criteria:
            reviewers = {r for r in crit.get("labelled_by", [])}
            if crit.get("criticality") in GATED and len(reviewers) < 2:
                raise QualityError("BENCHMARK_LABELS", f"{case['case_key']}/{crit.get('id')}: critical labels need "
                                                       "two independent reviewers", status=422)
            if crit.get("expected") not in ("PASS", "FAIL", "PARTIAL", "NOT_ASSESSED", "CONFLICTING"):
                raise QualityError("BENCHMARK_LABELS", f"{case['case_key']}: invalid expected label", status=422)
    dataset_hash = _sha(sorted(cases, key=lambda c: c["case_key"]))
    suite = BenchmarkSuite(name=name, version=version, dataset_hash=dataset_hash, repository_commit=repository_commit,
                           case_count=30, frozen_by_user_id=frozen_by_user_id)
    db.add(suite)
    db.flush()
    for case in cases:
        db.add(BenchmarkCase(suite_id=suite.suite_id, case_key=case["case_key"], complexity=case["complexity"],
                             category=case.get("category", "ATOMIC_FIX"), requirement_hash=case["requirement_hash"],
                             labels=case["labels"], case_hash=_sha(case)))
    db.flush()
    return suite


def record_benchmark_run(db: Session, suite_id: str, *, strategy: str, repetition: int, configuration: dict,
                         results: list[dict]) -> BenchmarkRun:
    suite = db.get(BenchmarkSuite, suite_id)
    if suite is None:
        raise QualityError("NOT_FOUND", "suite not found", status=404)
    config = {**configuration, "repository_commit": suite.repository_commit}
    run = BenchmarkRun(suite_id=suite_id, strategy=strategy, repetition=repetition, configuration=config,
                       configuration_hash=_sha(config))
    db.add(run)
    db.flush()
    cases = {c.case_key: c for c in db.scalars(select(BenchmarkCase).where(BenchmarkCase.suite_id == suite_id))}
    if {r["case_key"] for r in results} != set(cases):
        raise QualityError("BENCHMARK_INCOMPLETE", "every frozen case must be reported in each run", status=422)
    for r in results:
        db.add(BenchmarkResult(run_id=run.run_id, case_id=cases[r["case_key"]].case_id,
                               central_tokens=r.get("central_tokens"), local_tokens=r.get("local_tokens"),
                               usage_coverage=r["usage_coverage"], accepted=r["accepted"],
                               mandatory_pass_rate=r["mandatory_pass_rate"],
                               critical_constraint_misses=r["critical_constraint_misses"], latency_ms=r["latency_ms"],
                               criterion_labels=r.get("criterion_labels", {})))
    db.flush()
    return run


def _strategy_stats(rows: list[tuple[BenchmarkResult, BenchmarkCase]]) -> dict:
    known = [r.central_tokens for r, _ in rows if r.central_tokens is not None]
    accepted = sum(r.accepted for r, _ in rows)
    per_class = {}
    for cls in ("SIMPLE", "MODERATE", "COMPLEX"):
        sub = [r for r, c in rows if c.complexity == cls]
        tokens = [r.central_tokens for r in sub if r.central_tokens is not None]
        per_class[cls] = {"cases": len(sub), "accepted": sum(r.accepted for r in sub),
                          "central_tokens_mean": statistics.fmean(tokens) if tokens else None}
    latencies = sorted(r.latency_ms for r, _ in rows)
    return {
        "results": len(rows), "accepted": accepted,
        "success_rate": accepted / len(rows) if rows else None,
        "central_tokens_total": sum(known) if known else None,
        "unknown_usage_results": len(rows) - len(known),
        "central_tokens_per_accepted_task": (sum(known) / accepted) if known and accepted else None,
        "central_tokens_mean": statistics.fmean(known) if known else None,
        "central_tokens_median": statistics.median(known) if known else None,
        "central_tokens_p90": sorted(known)[min(len(known) - 1, round(0.9 * (len(known) - 1)))] if known else None,
        "latency_p90_ms": latencies[min(len(latencies) - 1, round(0.9 * (len(latencies) - 1)))] if latencies else None,
        "mandatory_pass_rate": statistics.fmean(float(r.mandatory_pass_rate) for r, _ in rows) if rows else None,
        "critical_constraint_misses": sum(r.critical_constraint_misses for r, _ in rows),
        "usage_coverage": statistics.fmean(float(r.usage_coverage) for r, _ in rows) if rows else None,
        "repetitions": len({r.run_id for r, _ in rows}), "per_class": per_class,
    }


def benchmark_report(db: Session, suite_id: str) -> dict:
    suite = db.get_one(BenchmarkSuite, suite_id)
    rows = db.execute(select(BenchmarkResult, BenchmarkCase, BenchmarkRun)
                      .join(BenchmarkCase, BenchmarkCase.case_id == BenchmarkResult.case_id)
                      .join(BenchmarkRun, BenchmarkRun.run_id == BenchmarkResult.run_id)
                      .where(BenchmarkRun.suite_id == suite_id)).all()
    stats = {s: _strategy_stats([(r, c) for r, c, run in rows if run.strategy == s]) for s in ("BASELINE", "OPTIMIZED")}
    base, opt = stats["BASELINE"], stats["OPTIMIZED"]
    reduction = None
    if base["central_tokens_per_accepted_task"] and opt["central_tokens_per_accepted_task"] is not None:
        reduction = (base["central_tokens_per_accepted_task"] - opt["central_tokens_per_accepted_task"]) \
            / base["central_tokens_per_accepted_task"] * 100
    checks = {
        "three_repetitions_each": base["repetitions"] >= 3 and opt["repetitions"] >= 3,
        "token_reduction_at_least_30pct": reduction is not None and reduction >= 30,
        "zero_critical_constraint_misses": opt["results"] > 0 and opt["critical_constraint_misses"] == 0,
        "no_mandatory_regression": opt["mandatory_pass_rate"] is not None and base["mandatory_pass_rate"] is not None
        and opt["mandatory_pass_rate"] >= base["mandatory_pass_rate"],
        "success_rate_within_2pp": opt["success_rate"] is not None and base["success_rate"] is not None
        and opt["success_rate"] >= base["success_rate"] - 0.02,
        "usage_coverage_98pct": (opt["usage_coverage"] or 0) >= 0.98 and (base["usage_coverage"] or 0) >= 0.98,
    }
    return {"suite": {"suite_id": suite.suite_id, "name": suite.name, "version": suite.version,
                      "dataset_hash": suite.dataset_hash, "repository_commit": suite.repository_commit},
            "baseline": base, "optimized": opt, "token_reduction_pct": reduction, "acceptance": checks,
            "accepted": all(checks.values()),
            "limitations": "Results are reported per run set; no extrapolation beyond the frozen 30 cases."}


# ===================================================================== quality KPIs
def quality_report(db: Session, project_id: str) -> dict:
    """Child 10 KPI catalogue items that come from harness outcomes (token KPIs live in metrics.usage_report)."""
    tasks = db.scalars(select(PlanTask).where(PlanTask.project_id == project_id)).all()
    started = [t for t in tasks if t.attempt_no > 0]
    roots = {lineage_root(db, t) for t in started}
    succeeded = [t for t in tasks if t.state == "SUCCEEDED"]
    first_pass = [t for t in succeeded if t.supersedes_plan_task_id is None and t.attempt_no == 1]
    evaluations = db.scalars(select(PlanEvaluation).where(PlanEvaluation.project_id == project_id)).all()
    results = db.scalars(select(CriterionResult).where(CriterionResult.evaluation_id.in_(
        [e.evaluation_id for e in evaluations] or [""]))).all()
    gated = [r for r in results if r.criticality in GATED]
    recovery_events = db.scalars(select(TaskEvent).join(PlanTask, PlanTask.plan_task_id == TaskEvent.plan_task_id).where(
        PlanTask.project_id == project_id, TaskEvent.to_state == "RECOVERY_REQUIRED")).all()
    recovered = {e.plan_task_id for e in recovery_events}
    recovered_ok = sum(1 for t in tasks if t.plan_task_id in recovered and t.state == "SUCCEEDED")
    handoffs = db.scalars(select(AgentHandoff).where(AgentHandoff.project_id == project_id)).all()
    merges = db.scalars(select(MergeRecord).join(ExecutionPlan, ExecutionPlan.plan_id == MergeRecord.plan_id)
                        .where(ExecutionPlan.project_id == project_id)).all()
    disagreements = [r for r in results if r.evaluator_type == "HUMAN" and r.semantic_advisory
                     and r.semantic_advisory.get("advisory") in ("PASS", "FAIL")
                     and r.semantic_advisory.get("advisory") != r.status]

    def metric(key, formula, num, den):
        return {"key": key, "formula": formula, "numerator": num, "denominator": den,
                "value": (num / den) if den else None}

    return {
        "task_success_rate": metric("task_success_rate", "succeeded plan-task lineages / started lineages",
                                    len({lineage_root(db, t) for t in succeeded}), len(roots)),
        "first_pass_acceptance": metric("first_pass_acceptance", "accepted without correction / started lineages",
                                        len(first_pass), len(roots)),
        "mandatory_critical_pass_rate": metric("mandatory_critical_pass_rate", "gated criteria PASS / gated criteria",
                                               sum(r.status == "PASS" for r in gated), len(gated)),
        "recovery_success": metric("recovery_success", "recovered tasks reaching SUCCEEDED / tasks needing recovery",
                                   recovered_ok, len(recovered)),
        "handoff_rejection_rate": metric("handoff_rejection_rate", "rejected or stale handoffs / all handoffs",
                                         sum(h.status in ("REJECTED", "HANDOFF_STALE") for h in handoffs), len(handoffs)),
        "file_conflict_rate": metric("file_conflict_rate", "conflicting merges / merge attempts",
                                     sum(m.status == "CONFLICT" for m in merges), len(merges)),
        "evaluator_disagreements": len(disagreements),
        "false_pass_on_critical": len([r for r in disagreements if r.criticality in GATED
                                       and (r.semantic_advisory or {}).get("advisory") == "PASS"
                                       and r.status == "FAIL"]),
        "evaluations": {s: sum(e.overall_status == s for e in evaluations) for s in ("PASS", "FAIL", "REVIEW",
                                                                                    "INCONCLUSIVE")},
        "failures_by_category": dict(db.execute(select(FailureEvent.category, func.count()).where(
            FailureEvent.project_id == project_id).group_by(FailureEvent.category)).all()),
    }


__all__ = ["GatewayError", "QualityError", "approve_correction", "benchmark_report", "close_correction", "diagnose",
           "evaluate_plan_task", "freeze_suite", "propose_correction", "quality_report", "record_benchmark_run",
           "record_failure", "schedule_correction", "score_judgement", "semantic_judge"]
