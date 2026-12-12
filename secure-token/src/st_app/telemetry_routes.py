"""Usage/KPI and routing read APIs (child 14 §14.2 'Usage and Pool routes', child 10 dashboard rules).

OWNER/ADMIN: project-wide detail. MEMBER: project aggregates plus detail for their own tasks only.
VIEWER: aggregates only. Prompts are never stored, so they can never be returned.
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .authz import Principal, require_project_role
from .database import get_db
from .metrics import usage_report
from .models import ModelCall, Task, TokenUsageSnapshot
from .telemetry_models import ModelRegistry, RouteDecision

router = APIRouter()
ALL_ROLES = ("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")


def _call_view(call: ModelCall, usage: TokenUsageSnapshot | None) -> dict:
    return {
        "model_call_id": call.model_call_id, "task_id": call.task_id, "execution_id": call.execution_id,
        "agent_run_id": call.agent_run_id, "stage": call.stage, "call_role": call.call_role,
        "provider": call.provider_id, "model": call.model_id, "model_version": call.model_version,
        "locality": call.execution_class, "status": call.status, "error_class": call.error_class,
        "attempt_no": call.attempt_no, "parent_call_id": call.parent_call_id,
        "route_decision_id": call.route_decision_id, "context_packet_id": call.context_packet_id,
        "prompt_template_version": call.prompt_template_version, "latency_ms": call.latency_ms,
        "started_at": call.started_at.isoformat(),
        "usage": None if usage is None else {
            "status": usage.usage_status, "provenance": usage.usage_provenance,
            "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
            "cached_input_tokens": usage.cached_input_tokens, "reasoning_tokens": usage.reasoning_tokens,
            "billable_tokens": usage.billable_tokens, "estimated_input_tokens": usage.estimated_input_tokens,
            "estimated_output_tokens": usage.estimated_output_tokens, "tokenizer_id": usage.tokenizer_id,
            "reconciliation_status": usage.reconciliation_status},
    }


@router.get("/api/v1/projects/{project_id}/usage")
def project_usage(project_id: str, since: datetime | None = None, until: datetime | None = None,
                  principal: Principal = Depends(require_project_role(*ALL_ROLES)), db: Session = Depends(get_db)):
    report = usage_report(db, project_id, since=since, until=until)
    report["viewer_role"] = principal.project_role
    if principal.project_role == "VIEWER":
        report.pop("breakdown")
        report["detail"] = "aggregate-only"
    elif principal.project_role == "MEMBER":
        own = set(db.scalars(select(Task.task_id).where(Task.project_id == project_id,
                                                        Task.user_id == principal.user_id)).all())
        report["breakdown"] = {"task": {k: v for k, v in report["breakdown"]["task"].items() if k in own},
                               "stage": report["breakdown"]["stage"], "model": report["breakdown"]["model"]}
        report["detail"] = "own-task detail; project aggregates"
    else:
        report["detail"] = "full"
    return report


@router.get("/api/v1/projects/{project_id}/model-calls")
def project_model_calls(project_id: str, stage: str | None = None, model: str | None = None,
                        locality: str | None = None, status: str | None = None, limit: int = 200,
                        principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "REVIEWER", "MEMBER")),
                        db: Session = Depends(get_db)):
    """The calls behind one Usage row or tile: a stage, a provider/model, a locality (LOCAL/CENTRAL) or
    ``status=failed`` (every call that did not succeed). Calls made outside a task (workspace chat) are included
    for OWNER/ADMIN. Members see only their own tasks' calls."""
    query = (select(ModelCall, TokenUsageSnapshot)
             .outerjoin(TokenUsageSnapshot, TokenUsageSnapshot.model_call_id == ModelCall.model_call_id)
             .outerjoin(Task, Task.task_id == ModelCall.task_id).where(ModelCall.project_id == project_id))
    if principal.project_role not in ("OWNER", "ADMIN"):
        query = query.where(Task.user_id == principal.user_id)
    if stage:
        query = query.where(ModelCall.stage == stage)
    if model:
        provider, _, model_id = model.partition("/")
        query = query.where(ModelCall.provider_id == provider, ModelCall.model_id == model_id)
    if locality:
        if locality.upper() not in ("LOCAL", "CENTRAL"):
            raise HTTPException(422, "locality must be LOCAL or CENTRAL")
        query = query.where(ModelCall.execution_class == locality.upper())
    if status:
        if status.lower() == "failed":
            query = query.where(ModelCall.status != "SUCCEEDED")
        else:
            query = query.where(ModelCall.status == status.upper())
    rows = db.execute(query.order_by(ModelCall.started_at.desc()).limit(max(1, min(limit, 500)))).all()
    return {"calls": [_call_view(call, usage) for call, usage in rows]}


def _task_reader(principal: Principal, task: Task) -> None:
    if principal.project_role in ("OWNER", "ADMIN") or task.user_id == principal.user_id:
        return
    raise HTTPException(403, "FORBIDDEN: task usage is visible to the task owner and project OWNER/ADMIN")


@router.get("/api/v1/tasks/{task_id}/usage")
def task_usage(task_id: str, principal: Principal = Depends(require_project_role(*ALL_ROLES)),
               db: Session = Depends(get_db)):
    task = db.get_one(Task, task_id)
    _task_reader(principal, task)
    report = usage_report(db, task.project_id, task_ids={task_id})
    rows = db.execute(select(ModelCall, TokenUsageSnapshot)
                      .outerjoin(TokenUsageSnapshot, TokenUsageSnapshot.model_call_id == ModelCall.model_call_id)
                      .where(ModelCall.task_id == task_id).order_by(ModelCall.started_at)).all()
    report["calls"] = [_call_view(call, usage) for call, usage in rows]
    return report


@router.get("/api/v1/tasks/{task_id}/route-decisions")
def task_route_decisions(task_id: str, principal: Principal = Depends(require_project_role(*ALL_ROLES)),
                         db: Session = Depends(get_db)):
    task = db.get_one(Task, task_id)  # route guard already resolved task_id to a project the caller belongs to
    _task_reader(principal, task)
    rows = db.scalars(select(RouteDecision).where(RouteDecision.task_id == task_id)
                      .order_by(RouteDecision.created_at)).all()
    models = {m.model_registry_id: m for m in db.scalars(select(ModelRegistry)).all()}
    return [{
        "route_decision_id": d.route_decision_id, "stage": d.stage, "task_class": d.task_class,
        "risk_class": d.risk_class, "data_class": d.data_class, "status": d.decision_status,
        "reason_code": d.reason_code, "rationale": d.rationale, "policy_version": d.routing_policy_version,
        "selected": None if d.selected_model_registry_id is None else {
            "model_key": models[d.selected_model_registry_id].model_key,
            "version": models[d.selected_model_registry_id].immutable_model_version,
            "locality": models[d.selected_model_registry_id].locality},
        "rejected": d.rejected_candidates, "fallback_from": d.fallback_from_decision_id,
        "decision_hash": d.decision_hash, "created_at": d.created_at.isoformat(),
    } for d in rows]


@router.get("/api/v1/model-registry")
def model_registry(db: Session = Depends(get_db)):
    """Authenticated read of the routing catalogue (no credentials are stored in it)."""
    return [{"model_key": m.model_key, "provider": m.provider, "version": m.immutable_model_version,
             "locality": m.locality, "context_window": m.context_window, "max_output_tokens": m.max_output_tokens,
             "capabilities": m.capabilities, "data_classes": m.data_class_allowlist,
             "structured_output": m.structured_output, "tool_call_support": m.tool_call_support,
             "availability": m.availability_state, "enabled": m.enabled,
             "benchmarked_task_classes": sorted(k for k, v in (m.benchmark_profile or {}).items()
                                                if v.get("quality_gate_passed"))}
            for m in db.scalars(select(ModelRegistry).order_by(ModelRegistry.model_key)).all()]


@router.get("/api/v1/projects/{project_id}/model-status")
def model_status(project_id: str, principal: Principal = Depends(require_project_role(*ALL_ROLES)),
                 db: Session = Depends(get_db)):
    """Settings -> Models: which providers have a key, and which model each kind of work would use now, with the
    last result each of those models had in this project. No keys or secrets are returned."""
    from sqlalchemy import func

    from . import core_llm, model_quota
    from .telemetry_models import TASK_CLASSES

    providers = [{"provider": name, "configured": p.configured(), "model": p.model_key()}
                 for name, p in core_llm.CENTRAL_PROVIDERS.items()]
    last: dict[str, str] = {}
    latest = (select(ModelCall.model_id, func.max(ModelCall.started_at).label("at"))
              .where(ModelCall.project_id == project_id).group_by(ModelCall.model_id).subquery())
    for model_id, status in db.execute(select(ModelCall.model_id, ModelCall.status).join(
            latest, (latest.c.model_id == ModelCall.model_id) & (latest.c.at == ModelCall.started_at))).all():
        last[model_id] = status
    work = []
    for task_class in TASK_CLASSES:
        chain = core_llm.model_chain(task_class)[:3]
        work.append({"task_class": task_class, "models": [
            {"model": key, "cooling_seconds": round(model_quota.cooling(key)),
             "last_status": last.get(key) or last.get(key.split("/", 1)[-1])} for key in chain]})
    return {"local_model": core_llm.local_model_key(), "providers": providers, "work": work}
