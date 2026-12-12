"""Token-efficiency KPIs recomputed from raw model_call/usage rows (child 03, 10, 14 §14.10).

Every metric carries formula, numerator, denominator and cohort so a dashboard cannot hide failed
executions or missing telemetry. Only REPORTED/ZERO usage enters certified actual-token subtotals;
calls with unknown usage stay in the call count and lower usage coverage. Local tokens never enter
central figures.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import (
    CriterionEvaluation,
    EvaluationRun,
    ModelCall,
    Task,
    TokenUsageSnapshot,
    WorkflowExecution,
)

KNOWN = ("REPORTED", "ZERO")
RETRY_STAGES = ("CORRECTION",)
EVALUATION_STAGES = ("EVALUATION", "DIAGNOSIS")
COVERAGE_CERTIFICATION = 0.98


def _ratio(numerator, denominator):
    return None if not denominator or numerator is None else numerator / denominator


def _metric(key, formula, numerator, denominator, *, unit="tokens"):
    return {"key": key, "formula": formula, "numerator": numerator, "denominator": denominator,
            "value": _ratio(numerator, denominator), "unit": unit}


def _percentile(values: list[int], q: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


def usage_report(db: Session, project_id: str, *, task_ids: set[str] | None = None,
                 since: datetime | None = None, until: datetime | None = None) -> dict:
    query = (select(ModelCall, TokenUsageSnapshot)
             .outerjoin(TokenUsageSnapshot, TokenUsageSnapshot.model_call_id == ModelCall.model_call_id)
             .where(ModelCall.project_id == project_id))
    if since is not None:
        query = query.where(ModelCall.started_at >= since)
    if until is not None:
        query = query.where(ModelCall.started_at < until)
    rows = [(c, u) for c, u in db.execute(query).all() if task_ids is None or c.task_id in task_ids]

    tasks_q = select(Task).where(Task.project_id == project_id)
    tasks = [t for t in db.scalars(tasks_q).all() if task_ids is None or t.task_id in task_ids]
    started = {e.task_id for e in db.scalars(select(WorkflowExecution).where(
        WorkflowExecution.task_id.in_([t.task_id for t in tasks]))).all()} if tasks else set()
    attempted = [t for t in tasks if t.task_id in started]
    accepted = [t for t in attempted if t.final_outcome == "PASS"]
    accepted_ids = {t.task_id for t in accepted}

    totals: dict[str, defaultdict[str, int]] = {"CENTRAL": defaultdict(int), "LOCAL": defaultdict(int)}
    by_stage: dict = defaultdict(lambda: defaultdict(int))
    by_model: dict = defaultdict(lambda: defaultdict(int))
    by_agent: dict = defaultdict(lambda: defaultdict(int))
    by_task: dict = defaultdict(lambda: defaultdict(int))
    status_counts: dict = defaultdict(int)
    latencies: list[int] = []
    for call, usage in rows:
        locality = call.execution_class
        bucket = totals[locality]
        bucket["calls"] += 1
        status_counts[call.status] += 1
        known = usage is not None and usage.usage_status in KNOWN
        if call.latency_ms is not None and call.status != "IN_PROGRESS":
            latencies.append(call.latency_ms)
        if call.attempt_no > 1:
            bucket["retry_calls"] += 1
        if call.status in ("FAILED", "TIMEOUT", "INVALID_RESPONSE"):
            bucket["failed_calls"] += 1
        if not known:
            bucket["unknown_usage_calls"] += 1
            if usage is not None and usage.estimated_input_tokens is not None:
                bucket["estimated_input_tokens"] += usage.estimated_input_tokens
            continue
        if usage is None:  # unreachable: known implies a usage row; keeps the type narrow
            continue
        input_tokens, output_tokens = usage.input_tokens or 0, usage.output_tokens or 0
        consumed = input_tokens + output_tokens
        bucket["reported_calls"] += 1
        bucket["input_tokens"] += input_tokens
        bucket["output_tokens"] += output_tokens
        bucket["cached_input_tokens"] += usage.cached_input_tokens or 0
        bucket["reasoning_tokens"] += usage.reasoning_tokens or 0
        bucket["total_tokens"] += consumed
        if locality == "CENTRAL":
            if call.attempt_no > 1 or call.stage in RETRY_STAGES:
                bucket["retry_waste_tokens"] += consumed
            if call.stage in EVALUATION_STAGES:
                bucket["evaluation_tokens"] += consumed
        for table, key in ((by_stage, call.stage), (by_model, f"{call.provider_id}/{call.model_id}"),
                           (by_agent, call.agent_run_id or "none"), (by_task, call.task_id or "none")):
            table[key][f"{locality.lower()}_tokens"] += consumed
            table[key]["calls"] += 1

    central, local = totals["CENTRAL"], totals["LOCAL"]
    all_calls = central["calls"] + local["calls"]
    reported_calls = central["reported_calls"] + local["reported_calls"]
    coverage = _ratio(reported_calls, all_calls)
    accepted_acs = 0
    if accepted_ids:
        runs = db.scalars(select(EvaluationRun).join(WorkflowExecution,
                          WorkflowExecution.execution_id == EvaluationRun.execution_id)
                          .where(WorkflowExecution.task_id.in_(accepted_ids))
                          .order_by(EvaluationRun.created_at)).all()
        latest = {}
        for run in runs:
            latest[db.get_one(WorkflowExecution, run.execution_id).task_id] = run.evaluation_run_id
        accepted_acs = sum(1 for _ in db.scalars(select(CriterionEvaluation).where(
            CriterionEvaluation.evaluation_run_id.in_(latest.values()),
            CriterionEvaluation.result_status == "PASS")).all())
    central_total = central["total_tokens"]
    return {
        "project_id": project_id,
        "cohort": {"since": since.isoformat() if since else None, "until": until.isoformat() if until else None,
                   "task_scope": "selected tasks" if task_ids is not None else "all project tasks",
                   "accepted_definition": "task.final_outcome = PASS (all mandatory/critical criteria passed)"},
        "central": dict(central), "local": dict(local),
        "call_status_counts": dict(status_counts),
        "usage_coverage": {"value": coverage, "reported_calls": reported_calls, "all_calls": all_calls,
                           "certification_threshold": COVERAGE_CERTIFICATION,
                           "certified": coverage is not None and coverage >= COVERAGE_CERTIFICATION},
        "tasks": {"attempted": len(attempted), "accepted": len(accepted), "accepted_acs": accepted_acs},
        "kpis": [
            _metric("central_tokens_per_accepted_task",
                    "sum(central input+output, all attempts incl. failed/retry/evaluation) / tasks finally accepted",
                    central_total, len(accepted)),
            _metric("central_tokens_per_attempted_task", "central tokens / tasks that started execution",
                    central_total, len(attempted)),
            _metric("central_tokens_per_accepted_ac", "central tokens / accepted acceptance criteria",
                    central_total, accepted_acs),
            _metric("retry_waste_ratio", "central tokens of retry/correction attempts / all central tokens",
                    central["retry_waste_tokens"], central_total, unit="ratio"),
            _metric("evaluation_overhead_ratio", "central evaluator/diagnosis tokens / all central tokens",
                    central["evaluation_tokens"], central_total, unit="ratio"),
            _metric("task_success_rate", "finally accepted tasks / tasks that started execution",
                    len(accepted), len(attempted), unit="ratio"),
        ],
        "latency_ms": {"p50": _percentile(latencies, 0.5), "p90": _percentile(latencies, 0.9), "samples": len(latencies)},
        "breakdown": {"stage": {k: dict(v) for k, v in by_stage.items()},
                      "model": {k: dict(v) for k, v in by_model.items()},
                      "agent_run": {k: dict(v) for k, v in by_agent.items()},
                      "task": {k: dict(v) for k, v in by_task.items()}},
        "notes": ["Estimated tokens are shown separately and never included in actual totals.",
                  "Calls without reported usage are counted but excluded from certified token subtotals."],
    }
