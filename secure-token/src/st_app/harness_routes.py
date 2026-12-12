"""Child 08/09/14 harness APIs. The API validates and enqueues; workers execute (never in the request).

Authorization: project membership is resolved by enforce_core_access from {task_id}; every plan /
plan task is re-checked to belong to that task, so IDs from another project return 404.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .agents import agent_metrics
from .authz import Principal, current_principal, require_project_role
from .database import get_db
from .harness import (
    HarnessError,
    TaskSpec,
    activate_plan,
    create_plan,
    create_successor,
    reconcile_recovery,
    request_cancel,
    task_view,
)
from .harness_models import (
    AgentHandoff,
    AgentRun,
    ExecutionPlan,
    MergeRecord,
    PlanTask,
    TaskEvent,
)

router = APIRouter()
READERS = ("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")
WRITERS = ("OWNER", "ADMIN", "MEMBER")


def _fail(error: HarnessError):
    extra = "; ".join(error.details.get("errors", [])) if error.details.get("errors") else ""
    raise HTTPException(error.status, f"{error.code}: {error}" + (f" [{extra}]" if extra else ""))


class TaskSpecIn(BaseModel):
    task_key: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    title: str = Field(min_length=1, max_length=255)
    task_type: str
    role: str
    objective: str = Field(min_length=1, max_length=4000)
    owner_type: str = "USER"
    owner_id: str | None = None
    depends_on: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    write_paths: list[str] = Field(default_factory=list, max_length=50)
    allowed_tools: list[str] = Field(default_factory=lambda: ["read_file", "list_directory", "search_code"])
    verification: dict | None = None
    priority: int = Field(default=0, ge=0, le=100)
    retry_cap: int = Field(default=2, ge=0, le=2)
    budget: dict | None = None


class PlanIn(BaseModel):
    tasks: list[TaskSpecIn] = Field(min_length=1, max_length=50)
    plan_budget: dict | None = None
    max_concurrency: int = Field(default=3, ge=1, le=3)


class Decision(BaseModel):
    decision: str = Field(pattern="^(RESUME|MANUAL|FAIL)$")
    reason: str = Field(min_length=1, max_length=500)


class Review(BaseModel):
    approve: bool
    notes: str = Field(min_length=1, max_length=2000)
    object_hash: str = Field(min_length=64, max_length=64)  # the exact change-set hash the reviewer saw
    expected_sequence: int = Field(ge=0)


class Successor(BaseModel):
    budget: dict = Field(default_factory=dict)


def _plan(db: Session, task_id: str, plan_id: str) -> ExecutionPlan:
    plan = db.get(ExecutionPlan, plan_id)
    if plan is None or plan.task_id != task_id:
        raise HTTPException(404, "NOT_FOUND")
    return plan


def _plan_task(db: Session, task_id: str, plan_task_id: str) -> PlanTask:
    row = db.get(PlanTask, plan_task_id)
    if row is None or db.get_one(ExecutionPlan, row.plan_id).task_id != task_id:
        raise HTTPException(404, "NOT_FOUND")
    return row


def _plan_view(db: Session, plan: ExecutionPlan) -> dict:
    rows = db.scalars(select(PlanTask).where(PlanTask.plan_id == plan.plan_id).order_by(PlanTask.created_at)).all()
    return {"plan_id": plan.plan_id, "status": plan.status, "requirement_hash": plan.requirement_hash,
            "snapshot_hash": plan.snapshot_hash, "max_concurrency": plan.max_concurrency,
            "budget": {"central": plan.central_token_budget, "local": plan.local_token_budget,
                       "model_calls": plan.model_call_budget, "tool_calls": plan.tool_call_budget,
                       "reserve_ratio": plan.reserve_ratio},
            "tasks": [task_view(db, r) for r in rows], "created_at": plan.created_at.isoformat()}


@router.post("/api/v1/tasks/{task_id}/plans", status_code=201)
def new_plan(task_id: str, body: PlanIn, principal: Principal = Depends(require_project_role(*WRITERS)),
             db: Session = Depends(get_db)):
    specs = [TaskSpec(**{**t.model_dump(), "owner_id": t.owner_id or principal.user_id,
                         "depends_on": tuple(t.depends_on), "acceptance_criteria": tuple(t.acceptance_criteria),
                         "write_paths": tuple(t.write_paths), "allowed_tools": tuple(t.allowed_tools)})
             for t in body.tasks]
    try:
        plan = create_plan(db, task_id, specs, created_by_user_id=principal.user_id, actor_role=principal.role,
                           plan_budget=body.plan_budget, max_concurrency=body.max_concurrency)
    except HarnessError as error:
        db.rollback()
        _fail(error)
    db.commit()
    return _plan_view(db, plan)


class AutoPlanIn(BaseModel):
    use_model: bool = False  # let the local model propose modules; gates still decide
    max_concurrency: int = Field(default=2, ge=1, le=8)


@router.post("/api/v1/tasks/{task_id}/plans/auto", status_code=201)
def new_auto_plan(task_id: str, body: AutoPlanIn, principal: Principal = Depends(require_project_role(*WRITERS)),
                  db: Session = Depends(get_db)):
    """DEBUG/BUILD plan from the approved requirement and accepted artifacts (planner.py)."""
    from .models import Task
    from .planner import auto_plan, model_proposer

    proposer = model_proposer(db.get_one(Task, task_id).project_id, task_id) if body.use_model else None
    try:
        result = auto_plan(db, task_id, user_id=principal.user_id, actor_role=principal.role, proposer=proposer,
                           max_concurrency=body.max_concurrency)
    except HarnessError as error:
        db.rollback()
        _fail(error)
    db.commit()
    return {**_plan_view(db, result.plan), "mode": result.mode, "source": result.source,
            "rejected_proposal": result.rejected_proposal}


@router.get("/api/v1/tasks/{task_id}/plans")
def list_plans(task_id: str, principal: Principal = Depends(require_project_role(*READERS)),
               db: Session = Depends(get_db)):
    plans = db.scalars(select(ExecutionPlan).where(ExecutionPlan.task_id == task_id)
                       .order_by(ExecutionPlan.created_at.desc())).all()
    return [_plan_view(db, p) for p in plans]


@router.post("/api/v1/tasks/{task_id}/plans/{plan_id}/activate")
def activate(task_id: str, plan_id: str, principal: Principal = Depends(require_project_role(*WRITERS)),
             db: Session = Depends(get_db)):
    plan = _plan(db, task_id, plan_id)
    if principal.project_role == "MEMBER" and plan.created_by_user_id != principal.user_id:
        raise HTTPException(403, "FORBIDDEN: only the plan creator or OWNER/ADMIN may activate")
    try:
        activate_plan(db, plan_id, actor_id=principal.user_id)
    except HarnessError as error:
        db.rollback()
        _fail(error)
    db.commit()
    return _plan_view(db, plan)


def _may_control(principal: Principal, row: PlanTask, plan: ExecutionPlan) -> None:
    if principal.project_role in ("OWNER", "ADMIN") or principal.user_id in (row.owner_id, plan.created_by_user_id):
        return
    raise HTTPException(403, "FORBIDDEN: only the task owner, plan creator or OWNER/ADMIN may do this")


@router.post("/api/v1/tasks/{task_id}/plan-tasks/{plan_task_id}/cancel")
def cancel(task_id: str, plan_task_id: str, principal: Principal = Depends(require_project_role(*WRITERS)),
           db: Session = Depends(get_db)):
    row = _plan_task(db, task_id, plan_task_id)
    _may_control(principal, row, db.get_one(ExecutionPlan, row.plan_id))
    try:
        request_cancel(db, row, actor_type="USER", actor_id=principal.user_id, reason="user cancel")
    except HarnessError as error:
        db.rollback()
        _fail(error)
    db.commit()
    return task_view(db, row)


@router.post("/api/v1/tasks/{task_id}/stop")
def stop_task(task_id: str, principal: Principal = Depends(require_project_role(*WRITERS)),
              db: Session = Depends(get_db)):
    """Stop button: stop every agent step still running or waiting on this task, and any model call this task's
    API requests are waiting on. Steps already finished are left as they are."""
    from .authz import task_in_scope
    from .cancellation import cancel_task_runs
    from .harness_models import TERMINAL_STATES

    task = task_in_scope(db, principal, task_id)
    if principal.project_role == "MEMBER" and task.user_id != principal.user_id:
        raise HTTPException(403, "FORBIDDEN: members can stop only their own tasks")
    stopped: list[str] = []
    rows = db.scalars(select(PlanTask).join(ExecutionPlan, ExecutionPlan.plan_id == PlanTask.plan_id)
                      .where(ExecutionPlan.task_id == task_id, PlanTask.state.notin_(TERMINAL_STATES))
                      .with_for_update(of=PlanTask)).all()
    for row in rows:
        if row.cancel_requested_at is not None:
            continue
        try:
            request_cancel(db, row, actor_type="USER", actor_id=principal.user_id, reason="stopped by the user")
            stopped.append(row.plan_task_id)
        except HarnessError:
            continue  # finished in the meantime
    db.commit()
    return {"task_id": task_id, "stopped_steps": stopped, "stopped_requests": cancel_task_runs(task_id)}


def stop_user_work(db: Session, user_id: str) -> list[str]:
    """Sign-out stops the user's work: every agent step still queued or running in a plan this user started
    (not plans a teammate started on the user's task). The flag is in the database, so workers in any process
    stop at their next check."""
    from .harness_models import TERMINAL_STATES

    stopped: list[str] = []
    rows = db.scalars(select(PlanTask).join(ExecutionPlan, ExecutionPlan.plan_id == PlanTask.plan_id)
                      .where(ExecutionPlan.created_by_user_id == user_id, PlanTask.state.notin_(TERMINAL_STATES),
                             PlanTask.cancel_requested_at.is_(None))
                      .with_for_update(of=PlanTask)).all()
    for row in rows:
        try:
            request_cancel(db, row, actor_type="USER", actor_id=user_id, reason="stopped: the user signed out")
            stopped.append(row.plan_task_id)
        except HarnessError:
            continue
    return stopped


@router.get("/api/v1/me/running-work")
def running_work(principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    """How many tasks have agent steps still running in plans the caller started (the sign-out warning)."""
    from .harness_models import TERMINAL_STATES

    task_ids = db.scalars(select(ExecutionPlan.task_id).join(PlanTask, PlanTask.plan_id == ExecutionPlan.plan_id)
                          .where(ExecutionPlan.created_by_user_id == principal.user_id,
                                 PlanTask.state.notin_(TERMINAL_STATES))
                          .distinct()).all()
    return {"running_tasks": len(task_ids)}


@router.post("/api/v1/runs/{run_id}/cancel")
def stop_run(run_id: str, principal: Principal = Depends(current_principal)):
    """Stop one in-flight API request (chat reply, spec analysis, re-evaluation) the caller started."""
    from .cancellation import cancel

    if len(run_id) > 64 or not cancel(run_id, principal.user_id):
        raise HTTPException(403, "FORBIDDEN: you can stop only your own runs")
    return {"run_id": run_id, "stopped": True}


@router.post("/api/v1/tasks/{task_id}/plan-tasks/{plan_task_id}/recover")
def recover(task_id: str, plan_task_id: str, body: Decision,
            principal: Principal = Depends(require_project_role("OWNER", "ADMIN")), db: Session = Depends(get_db)):
    row = _plan_task(db, task_id, plan_task_id)
    try:
        reconcile_recovery(db, row, actor_type="USER", actor_id=principal.user_id, decision=body.decision,
                           reason=body.reason)
    except HarnessError as error:
        db.rollback()
        _fail(error)
    db.commit()
    return task_view(db, row)


@router.post("/api/v1/tasks/{task_id}/plan-tasks/{plan_task_id}/review")
def review(task_id: str, plan_task_id: str, body: Review, principal: Principal = Depends(require_project_role(*WRITERS)),
           db: Session = Depends(get_db)):
    from .review import decide

    row = _plan_task(db, task_id, plan_task_id)
    try:
        decision = decide(db, task_id=task_id, object_type="PLAN_TASK", object_id=plan_task_id,
                          object_hash=body.object_hash, decision="ACCEPT" if body.approve else "REJECT",
                          expected_sequence=body.expected_sequence, actor_user_id=principal.user_id,
                          actor_role=principal.role, reason=body.notes)
    except HarnessError as error:
        db.rollback()
        _fail(error)
    db.commit()
    return {**decision.outcome, "decision_id": decision.decision_id, "task": task_view(db, row)}


@router.post("/api/v1/tasks/{task_id}/plan-tasks/{plan_task_id}/successor", status_code=201)
def successor(task_id: str, plan_task_id: str, body: Successor,
              principal: Principal = Depends(require_project_role(*WRITERS)), db: Session = Depends(get_db)):
    row = _plan_task(db, task_id, plan_task_id)
    try:
        created = create_successor(db, row, actor_id=principal.user_id, actor_role=principal.role,
                                   budget=body.budget)
    except HarnessError as error:
        db.rollback()
        _fail(error)
    db.commit()
    return task_view(db, created)


@router.get("/api/v1/tasks/{task_id}/plan-tasks/{plan_task_id}/events")
def events(task_id: str, plan_task_id: str, principal: Principal = Depends(require_project_role(*READERS)),
           db: Session = Depends(get_db)):
    _plan_task(db, task_id, plan_task_id)
    rows = db.scalars(select(TaskEvent).where(TaskEvent.plan_task_id == plan_task_id)
                      .order_by(TaskEvent.occurred_at)).all()
    return [{"event_type": e.event_type, "from": e.from_state, "to": e.to_state, "row_version": e.row_version,
             "attempt_no": e.attempt_no, "actor_type": e.actor_type, "actor_id": e.actor_id, "reason": e.reason,
             "evidence": e.evidence, "occurred_at": e.occurred_at.isoformat()} for e in rows]


@router.get("/api/v1/tasks/{task_id}/plans/{plan_id}/activity")
def plan_activity(task_id: str, plan_id: str, principal: Principal = Depends(require_project_role(*READERS)),
                  db: Session = Depends(get_db)):
    _plan(db, task_id, plan_id)
    runs = db.scalars(select(AgentRun).where(AgentRun.plan_id == plan_id).order_by(AgentRun.created_at)).all()
    handoffs = db.scalars(select(AgentHandoff).where(AgentHandoff.plan_id == plan_id)).all()
    merges = db.scalars(select(MergeRecord).where(MergeRecord.plan_id == plan_id).order_by(MergeRecord.sequence_no)).all()
    return {
        "agent_runs": [{"agent_run_id": r.agent_run_id, "agent_id": r.agent_id, "role": r.role, "status": r.status,
                        "attempt_no": r.attempt_no, "prior_agent_run_id": r.prior_agent_run_id,
                        "status_reason": r.status_reason} for r in runs],
        "handoffs": [{"handoff_id": x.handoff_id, "receiver_role": x.receiver_role, "status": x.status,
                      "hop_count": x.hop_count, "decision_reason": x.decision_reason, "payload_hash": x.payload_hash}
                     for x in handoffs],
        "merges": [{"sequence_no": m.sequence_no, "status": m.status, "files": [c["path"] for c in m.changed_files],
                    "conflicts": m.conflicts, "git": _merge_git(db, m.plan_task_id)} for m in merges],
    }


def _merge_git(db: Session, plan_task_id: str) -> dict | None:
    """Branch and commit the merged change landed on in the local clone (git_ops), when it was committed."""
    event = db.scalar(select(TaskEvent).where(TaskEvent.plan_task_id == plan_task_id, TaskEvent.to_state == "SUCCEEDED")
                      .order_by(TaskEvent.occurred_at.desc()))
    git = (event.evidence or {}).get("git") if event is not None else None
    return git if isinstance(git, dict) else None


@router.get("/api/v1/projects/{project_id}/agent-metrics")
def project_agent_metrics(project_id: str, principal: Principal = Depends(require_project_role(*READERS)),
                          db: Session = Depends(get_db)):
    return agent_metrics(db, project_id)


# ------------------------------------------------------------------ live agent feed
FEED_LIMIT = 300


def agent_feed(db: Session, task_id: str, after: str | None = None) -> dict:
    """Everything the agents did for one task, in order: state changes, each agent step (its summary, the tools it
    called on which targets, the result line), tool calls, verification and merges, joined with the model used and
    the provider-reported tokens. ``after`` is the cursor from the previous call (an ISO timestamp)."""
    from datetime import datetime

    from .models import ModelCall, TokenUsageSnapshot

    tasks = {t.plan_task_id: t for t in db.scalars(select(PlanTask).join(
        ExecutionPlan, ExecutionPlan.plan_id == PlanTask.plan_id).where(ExecutionPlan.task_id == task_id))}
    if not tasks:
        return {"items": [], "cursor": after, "active": False, "steps_total": 0, "steps_done": 0}
    stmt = select(TaskEvent).where(TaskEvent.plan_task_id.in_(tasks)).order_by(TaskEvent.occurred_at)
    if after:
        stmt = stmt.where(TaskEvent.occurred_at > datetime.fromisoformat(after))
    events_rows = db.scalars(stmt.limit(FEED_LIMIT)).all()
    call_ids = [e.evidence.get("model_call_id") for e in events_rows if (e.evidence or {}).get("model_call_id")]
    calls = {c.model_call_id: (c, u) for c, u in db.execute(
        select(ModelCall, TokenUsageSnapshot).outerjoin(
            TokenUsageSnapshot, TokenUsageSnapshot.model_call_id == ModelCall.model_call_id)
        .where(ModelCall.model_call_id.in_(call_ids)))} if call_ids else {}
    items = []
    for event in events_rows:
        row = tasks[event.plan_task_id]
        evidence = event.evidence or {}
        item: dict[str, Any] = {"at": event.occurred_at.isoformat(), "type": event.event_type,
                                "plan_task_id": row.plan_task_id,
                "step_title": row.title, "role": row.role, "from": event.from_state, "to": event.to_state,
                "reason": event.reason}
        if event.event_type == "AGENT_STEP":
            call, usage = calls.get(str(evidence.get("model_call_id")), (None, None))  # type: ignore[arg-type]
            item.update({"step": evidence.get("step"), "summary": evidence.get("summary") or event.reason,
                         "actions": evidence.get("actions") or [{"tool": o.get("tool"), "status": o.get("status")
                                                                 or o.get("refused"), "target": "", "result": ""}
                                                                for o in evidence.get("observations", [])],
                         "done": evidence.get("done"),
                         "model": call.model_id if call else None, "latency_ms": call.latency_ms if call else None,
                         "tokens": ({"input": usage.input_tokens, "output": usage.output_tokens}
                                    if usage is not None else None)})
        elif event.event_type == "TOOL_CALL":
            item.update({"tool": evidence.get("tool"), "status": evidence.get("status")})
        elif evidence:
            item["evidence"] = {k: v for k, v in evidence.items() if k in ("git", "passed", "exit_code", "files",
                                                                              "summary", "command")}
        items.append(item)
    done_states = {"SUCCEEDED", "FAILED", "CANCELLED", "SKIPPED"}
    active = any(t.state not in done_states and t.state != "PLANNED" for t in tasks.values())
    return {"items": items, "cursor": items[-1]["at"] if items else after, "active": active,
            "steps_total": len(tasks), "steps_done": sum(1 for t in tasks.values() if t.state in done_states),
            "steps": [{"plan_task_id": t.plan_task_id, "title": t.title, "role": t.role, "state": t.state}
                      for t in sorted(tasks.values(), key=lambda t: t.created_at)]}


@router.get("/api/v1/tasks/{task_id}/agent-feed")
def get_agent_feed(task_id: str, after: str | None = None,
                   principal: Principal = Depends(require_project_role(*READERS)), db: Session = Depends(get_db)):
    return agent_feed(db, task_id, after)


@router.get("/api/v1/tasks/{task_id}/agent-feed/stream")
async def stream_agent_feed(task_id: str, after: str | None = None,
                            principal: Principal = Depends(require_project_role(*READERS))):
    """Server-sent events: one ``feed`` event whenever new items exist, a comment heartbeat every 15 s.
    Stops once no plan task is active and nothing new arrived for a minute."""
    import asyncio
    import json as _json

    from fastapi.responses import StreamingResponse

    from .database import SessionLocal

    async def events():
        cursor, idle = after, 0
        while True:
            with SessionLocal() as db:
                feed = agent_feed(db, task_id, cursor)
            if feed["items"]:
                cursor, idle = feed["cursor"], 0
                yield f"event: feed\ndata: {_json.dumps(feed, default=str)}\n\n"
            else:
                idle += 1
                if idle % 15 == 0:
                    yield ": heartbeat\n\n"
                if not feed["active"] and idle >= 60:
                    yield "event: end\ndata: {}\n\n"
                    return
            await asyncio.sleep(1)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
