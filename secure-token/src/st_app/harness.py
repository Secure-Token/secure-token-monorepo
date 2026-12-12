"""Durable task harness (child 08) — PostgreSQL queue, transition service, leases, budgets, locks, merge.

Rules implemented here:
- Plans start only from an APPROVED requirement version and a PRE snapshot; the hashes are pinned and
  re-checked before every claim and stage (mismatch -> BLOCKED/STALE_BASELINE, never auto-refresh).
- The DAG is validated (cycles, dangling refs, duplicate keys, owners, overlapping write sets, tool
  allowlist, child budgets <= parent minus the 20% evaluation reserve).
- State changes go through ``transition`` only: allowed from/to matrix, optimistic row_version, terminal
  states never reopen, every change appends a task_event in the same transaction.
- Workers claim with FOR UPDATE SKIP LOCKED + a 60s lease (10s heartbeats); expired leases go to
  RECOVERY_REQUIRED, never straight back to READY.
- Budgets are reserved before each model/tool call and settled after; failed calls count; unknown usage
  keeps the whole reservation. Exhaustion -> BUDGET_EXHAUSTED and a human decision.
- One writer per path via leased resource locks with fencing tokens; merge is serialized per plan,
  compares base hashes and stops on conflict (no last-write-wins).
"""
from __future__ import annotations

import hashlib
import os
import shutil
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path, PurePosixPath
from typing import cast

from sqlalchemy import func, select, text, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from .gateway import BudgetExceeded
from .harness_models import (
    AGENT_ROLES,
    TASK_TYPES,
    TERMINAL_STATES,
    ExecutionPlan,
    MergeRecord,
    PlanTask,
    PlanTaskDependency,
    ResourceLock,
    TaskEvent,
    TaskWorkspace,
    fence_sequence,
)
from .identity import active_membership
from .models import (
    AcceptanceCriterion,
    Project,
    ProjectSnapshot,
    Requirement,
    RequirementVersion,
    Task,
    utcnow,
)
from .tools import KNOWLEDGE_TOOL_NAMES, TOOL_REGISTRY

LEASE = timedelta(seconds=60)
HEARTBEAT_SECONDS = 10
LOCK_LEASE = timedelta(minutes=10)
# local: room for a full agent loop (~5k-token steps) on an on-machine model; central (paid) stays tighter
DEFAULT_TASK_BUDGET = {"central_token_budget": 30_000, "local_token_budget": 40_000, "model_call_budget": 20,
                       "tool_call_budget": 100, "wall_clock_seconds": 1800}
RESERVE_RATIO = 0.20
RESERVE_STAGES = ("EVALUATION", "DIAGNOSIS", "CORRECTION")
READ_TOOLS = {n for n, t in TOOL_REGISTRY.items() if t["allowed_operation"] == "READ"}
from .tool_names import MUTATING_TOOLS, mutated_paths

EXEC_TOOLS = {"run_command", "run_tests"}
ACTIVE_STATES = ("CLAIMED", "RUNNING", "VERIFYING")
WORKSPACE_IGNORE = {".git", "node_modules", ".venv", "venv", "__pycache__", ".st_blobs", ".st_workspaces",
                    ".pytest_cache", ".mypy_cache", ".ruff_cache", "dist", "build"}

# from -> allowed to
TRANSITIONS: dict[str, set[str]] = {
    "PLANNED": {"READY", "WAITING_DEPENDENCY", "BLOCKED", "CANCELLED", "SKIPPED", "SUPERSEDED"},
    "WAITING_DEPENDENCY": {"READY", "BLOCKED", "CANCELLED", "SKIPPED", "SUPERSEDED"},
    "READY": {"CLAIMED", "WAITING_DEPENDENCY", "BLOCKED", "CANCELLED", "SKIPPED", "SUPERSEDED"},
    "CLAIMED": {"RUNNING", "READY", "RECOVERY_REQUIRED", "BLOCKED", "CANCELLED"},
    "RUNNING": {"WAITING_INPUT", "RETRY_WAIT", "VERIFYING", "RECOVERY_REQUIRED", "BLOCKED", "FAILED", "CANCELLED",
                "BUDGET_EXHAUSTED"},
    "WAITING_INPUT": {"READY", "BLOCKED", "CANCELLED"},
    "RETRY_WAIT": {"READY", "FAILED", "CANCELLED"},
    "RECOVERY_REQUIRED": {"READY", "FAILED", "BLOCKED", "CANCELLED"},
    "VERIFYING": {"REVIEW_REQUIRED", "RETRY_WAIT", "FAILED", "RECOVERY_REQUIRED", "BLOCKED", "CANCELLED",
                  "BUDGET_EXHAUSTED"},
    "REVIEW_REQUIRED": {"SUCCEEDED", "RETRY_WAIT", "FAILED", "BLOCKED", "CANCELLED"},
    "BLOCKED": {"READY", "CANCELLED", "SUPERSEDED", "FAILED"},
    "BUDGET_EXHAUSTED": {"SUPERSEDED", "CANCELLED", "FAILED"},
}
for _terminal in TERMINAL_STATES:
    TRANSITIONS[_terminal] = set()


class HarnessError(Exception):
    def __init__(self, code: str, message: str, *, status: int = 409, details: dict | None = None):
        super().__init__(message)
        self.code, self.status, self.details = code, status, details or {}


class Cancelled(HarnessError):
    def __init__(self):
        super().__init__("CANCELLED", "cancellation requested; stopping at checkpoint")


class LeaseLost(HarnessError):
    def __init__(self, message="lease lost or expired"):
        super().__init__("LEASE_LOST", message)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


# ===================================================================== transitions
def transition(db: Session, task: PlanTask, to_state: str, *, actor_type: str, actor_id: str,
               expected_row_version: int | None = None, reason: str | None = None, evidence: dict | None = None,
               blocker_type: str | None = None, blocker_next_actor: str | None = None,
               failure_code: str | None = None, event_type: str = "TRANSITION") -> PlanTask:
    """The only writer of plan_task.state. Compare-and-swap on row_version; appends one task_event."""
    current = task.state
    if to_state not in TRANSITIONS.get(current, set()):
        raise HarnessError("INVALID_TRANSITION", f"{current} -> {to_state} is not allowed")
    if to_state == "BLOCKED" and not (blocker_type and blocker_next_actor):
        raise HarnessError("BLOCKER_REQUIRED", "BLOCKED requires a blocker type and the responsible next actor")
    if to_state == "SUCCEEDED" and not (evidence and evidence.get("verification") and evidence.get("review")):
        raise HarnessError("EVIDENCE_REQUIRED", "SUCCEEDED requires verification evidence and a review decision")
    version = task.row_version if expected_row_version is None else expected_row_version
    values = {"state": to_state, "row_version": version + 1}
    if to_state == "BLOCKED":
        values.update(blocker_type=blocker_type, blocker_next_actor=blocker_next_actor)
    elif current == "BLOCKED":
        values.update(blocker_type=None, blocker_next_actor=None)
    if failure_code:
        values["failure_code"] = failure_code
    if to_state == "RUNNING" and task.started_at is None:
        values["started_at"] = utcnow()
    if to_state in TERMINAL_STATES:
        values["completed_at"] = utcnow()
    if to_state not in ACTIVE_STATES:
        values.update(lease_owner=None, lease_expires_at=None)
    result = db.execute(update(PlanTask).where(PlanTask.plan_task_id == task.plan_task_id,
                                               PlanTask.row_version == version, PlanTask.state == current)
                        .values(**values).execution_options(synchronize_session=False))
    if _rowcount(result) != 1:
        db.expire(task)
        raise HarnessError("CONFLICT", "task changed concurrently; reload and retry",
                           details={"state": task.state, "row_version": task.row_version})
    db.add(TaskEvent(plan_task_id=task.plan_task_id, plan_id=task.plan_id, event_type=event_type, from_state=current,
                     to_state=to_state, row_version=version + 1, attempt_no=task.attempt_no, actor_type=actor_type,
                     actor_id=actor_id, reason=(reason or "")[:255] or None, evidence=evidence or {}))
    db.flush()
    db.refresh(task)
    if to_state == "SUCCEEDED":
        _release_dependents(db, task, actor_id)
    elif to_state in ("FAILED", "CANCELLED", "SKIPPED"):
        _block_descendants(db, task, actor_id)
    if to_state in ("FAILED", "BUDGET_EXHAUSTED"):
        from .outbox import emit

        plan = db.get(ExecutionPlan, task.plan_id)
        emit(db, "task.failed", project_id=task.project_id,
             payload={"plan_task_id": task.plan_task_id, "task_id": plan.task_id if plan else None,
                      "title": task.title, "state": to_state, "reason": (reason or failure_code or "")[:500]})
    if to_state in TERMINAL_STATES:
        release_locks(db, task, "TASK_" + to_state)
        _maybe_close_plan(db, task.plan_id)
    return task


def record_event(db: Session, task: PlanTask, event_type: str, *, actor_type: str, actor_id: str,
                 reason: str | None = None, evidence: dict | None = None) -> None:
    db.add(TaskEvent(plan_task_id=task.plan_task_id, plan_id=task.plan_id, event_type=event_type, row_version=task.row_version,
                     attempt_no=task.attempt_no, actor_type=actor_type, actor_id=actor_id,
                     reason=(reason or "")[:255] or None, evidence=evidence or {}))
    db.flush()


def _rowcount(result) -> int:
    """Rows affected by a bulk UPDATE (always a CursorResult for DML)."""
    return cast(CursorResult, result).rowcount


def _dependents(db: Session, task_id: str) -> list[PlanTask]:
    return list(db.scalars(select(PlanTask).join(PlanTaskDependency, PlanTaskDependency.plan_task_id == PlanTask.plan_task_id)
                      .where(PlanTaskDependency.depends_on_plan_task_id == task_id)).all())


def _dependencies(db: Session, task_id: str) -> list[PlanTask]:
    return list(db.scalars(select(PlanTask).join(PlanTaskDependency,
                                            PlanTaskDependency.depends_on_plan_task_id == PlanTask.plan_task_id)
                      .where(PlanTaskDependency.plan_task_id == task_id)).all())


def _release_dependents(db: Session, task: PlanTask, actor_id: str) -> None:
    for child in _dependents(db, task.plan_task_id):
        if child.state in ("PLANNED", "WAITING_DEPENDENCY") and all(
                d.state == "SUCCEEDED" for d in _dependencies(db, child.plan_task_id)):
            plan = db.get_one(ExecutionPlan, child.plan_id)
            if plan.status == "ACTIVE":
                transition(db, child, "READY", actor_type="SYSTEM", actor_id="coordinator",
                           reason="dependencies succeeded")


def _block_descendants(db: Session, task: PlanTask, actor_id: str) -> None:
    for child in _dependents(db, task.plan_task_id):
        if child.state in ("PLANNED", "WAITING_DEPENDENCY", "READY"):
            transition(db, child, "BLOCKED", actor_type="SYSTEM", actor_id="coordinator",
                       reason=f"dependency {task.task_key} ended {task.state}", blocker_type="DEPENDENCY_FAILED",
                       blocker_next_actor="PROJECT_OWNER")


def _maybe_close_plan(db: Session, plan_id: str) -> None:
    states = db.scalars(select(PlanTask.state).where(PlanTask.plan_id == plan_id)).all()
    if states and all(s in TERMINAL_STATES for s in states):
        plan = db.get_one(ExecutionPlan, plan_id)
        if plan.status == "ACTIVE":
            plan.status = "COMPLETED" if all(s in ("SUCCEEDED", "SKIPPED", "SUPERSEDED") for s in states) else "FAILED"
            plan.completed_at = utcnow()
            plan.row_version += 1


# ===================================================================== planning
@dataclass
class TaskSpec:
    task_key: str
    title: str
    task_type: str
    role: str
    objective: str
    owner_type: str = "USER"
    owner_id: str | None = None
    depends_on: tuple[str, ...] = ()
    acceptance_criteria: tuple[str, ...] = ()
    write_paths: tuple[str, ...] = ()
    allowed_tools: tuple[str, ...] = ("read_file", "list_directory", "search_code")
    verification: dict | None = None
    priority: int = 0
    retry_cap: int = 2
    budget: dict | None = None


def normalize_scope_path(raw: str) -> str:
    """Relative POSIX path under the workspace; rejects absolute paths, traversal and wildcards."""
    if not raw or "\\" in raw or any(ch in raw for ch in "*?[]") or raw.startswith("/") or ":" in raw:
        raise HarnessError("PATH_SCOPE_INVALID", f"invalid path scope: {raw!r}", status=422)
    path = PurePosixPath(raw)
    if any(part in ("..", "") for part in path.parts) or path.parts[0] in (".git",):
        raise HarnessError("PATH_SCOPE_INVALID", f"invalid path scope: {raw!r}", status=422)
    return path.as_posix()


def _path_overlaps(a: str, b: str) -> bool:
    return a == b or a.startswith(b.rstrip("/") + "/") or b.startswith(a.rstrip("/") + "/")


def validate_dag(specs: list[TaskSpec], plan_budget: dict, *, criteria_codes: set[str] | None = None) -> list[str]:
    errors: list[str] = []
    keys = [s.task_key for s in specs]
    if len(keys) != len(set(keys)):
        errors.append("DUPLICATE_TASK_KEY")
    by_key = {s.task_key: s for s in specs}
    for spec in specs:
        if spec.task_type not in TASK_TYPES:
            errors.append(f"UNKNOWN_TASK_TYPE:{spec.task_key}")
        if spec.role not in AGENT_ROLES:
            errors.append(f"UNKNOWN_ROLE:{spec.task_key}")
        if not spec.owner_id or spec.owner_type not in ("USER", "AGENT"):
            errors.append(f"MISSING_OWNER:{spec.task_key}")
        for dep in spec.depends_on:
            if dep not in by_key:
                errors.append(f"DANGLING_DEPENDENCY:{spec.task_key}->{dep}")
        unknown_tools = set(spec.allowed_tools) - set(TOOL_REGISTRY)
        if unknown_tools:
            errors.append(f"UNREGISTERED_TOOL:{spec.task_key}:{','.join(sorted(unknown_tools))}")
        if not spec.allowed_tools:
            errors.append(f"NO_TOOLS:{spec.task_key}")
        mutating = set(spec.allowed_tools) & MUTATING_TOOLS
        if mutating and not spec.write_paths:
            errors.append(f"UNBOUNDED_WRITE:{spec.task_key}")
        if spec.write_paths and spec.role != "IMPLEMENTER" and spec.task_type != "CONFLICT_RESOLUTION":
            errors.append(f"WRITE_REQUIRES_IMPLEMENTER:{spec.task_key}")
        for path in spec.write_paths:
            try:
                normalize_scope_path(path)
            except HarnessError:
                errors.append(f"PATH_SCOPE_INVALID:{spec.task_key}:{path}")
        if spec.task_type in ("IMPLEMENTATION", "TEST") and not (spec.verification or {}).get("command"):
            errors.append(f"MISSING_VERIFICATION:{spec.task_key}")
        if criteria_codes is not None:
            for code in spec.acceptance_criteria:
                if code not in criteria_codes:
                    errors.append(f"UNKNOWN_ACCEPTANCE_CRITERION:{spec.task_key}:{code}")
        budget = {**DEFAULT_TASK_BUDGET, **(spec.budget or {})}
        for field_ in DEFAULT_TASK_BUDGET:
            if budget[field_] <= 0:
                errors.append(f"NON_POSITIVE_BUDGET:{spec.task_key}:{field_}")
    # cycle detection (Kahn)
    indegree = {s.task_key: len([d for d in s.depends_on if d in by_key]) for s in specs}
    ready = [k for k, n in indegree.items() if n == 0]
    seen = 0
    while ready:
        key = ready.pop()
        seen += 1
        for other in specs:
            if key in other.depends_on:
                indegree[other.task_key] -= 1
                if indegree[other.task_key] == 0:
                    ready.append(other.task_key)
    if seen != len(specs):
        errors.append("CYCLE_DETECTED")
    # overlapping write sets are only allowed when one task (transitively) depends on the other
    ancestors = _ancestors(specs) if "CYCLE_DETECTED" not in errors else {}
    for i, a in enumerate(specs):
        for b in specs[i + 1:]:
            ordered = b.task_key in ancestors.get(a.task_key, set()) or a.task_key in ancestors.get(b.task_key, set())
            if not ordered and any(_path_overlaps(p, q) for p in a.write_paths for q in b.write_paths):
                errors.append(f"OVERLAPPING_WRITE_PATHS:{a.task_key}:{b.task_key}")
    # child budgets: sum <= (1 - reserve) * parent for every dimension
    for field_ in DEFAULT_TASK_BUDGET:
        total = sum({**DEFAULT_TASK_BUDGET, **(s.budget or {})}[field_] for s in specs)
        allowed = plan_budget[field_] if field_ == "wall_clock_seconds" else int(plan_budget[field_] * (1 - RESERVE_RATIO))
        if field_ != "wall_clock_seconds" and total > allowed:
            errors.append(f"CHILD_BUDGET_OVERSPEND:{field_}:{total}>{allowed}")
    return errors


def _ancestors(specs: list[TaskSpec]) -> dict[str, set[str]]:
    by_key = {s.task_key: s for s in specs}
    memo: dict[str, set[str]] = {}

    def visit(key: str) -> set[str]:
        if key not in memo:
            memo[key] = set()
            for dep in by_key[key].depends_on:
                if dep in by_key:
                    memo[key] |= {dep} | visit(dep)
        return memo[key]

    for s in specs:
        visit(s.task_key)
    return memo


def approved_baseline(db: Session, task_id: str) -> tuple[RequirementVersion | None, ProjectSnapshot | None]:
    version = db.execute(select(RequirementVersion).join(Requirement).where(
        Requirement.task_id == task_id, RequirementVersion.approval_state == "APPROVED")
        .order_by(RequirementVersion.approved_at.desc(), RequirementVersion.version_no.desc()).limit(1)).scalar()
    from .snapshots import current_pre_snapshot

    return version, current_pre_snapshot(db, task_id)  # APPROVED, requirement-current, integrity-checked


def create_plan(db: Session, task_id: str, specs: list[TaskSpec], *, created_by_user_id: str, actor_role: str,
                plan_budget: dict | None = None, max_concurrency: int = 3) -> ExecutionPlan:
    task = db.get(Task, task_id)
    if task is None:
        raise HarnessError("NOT_FOUND", "task not found", status=404)
    version, snapshot = approved_baseline(db, task_id)
    if version is None or version.readiness_state != "R2":
        raise HarnessError("REQUIREMENT_NOT_APPROVED", "an approved R2 requirement version is required")
    if snapshot is None:
        raise HarnessError("SNAPSHOT_NOT_APPROVED", "an approved, current PRE snapshot is required")
    from .artifacts import handoff_problems

    artifact_problems = handoff_problems(db, task_id, version.requirement_version_id)
    if artifact_problems:  # child 07: every selected artifact accepted and current before harness handoff
        raise HarnessError("ARTIFACTS_NOT_ACCEPTED", ", ".join(artifact_problems))
    budget = {k: v * max(1, len(specs)) for k, v in DEFAULT_TASK_BUDGET.items()}
    budget = {k: int(v / (1 - RESERVE_RATIO)) if k != "wall_clock_seconds" else v for k, v in budget.items()}
    if plan_budget:
        raising = any(plan_budget.get(k, 0) > budget[k] for k in budget)
        if raising and actor_role not in ("OWNER", "ADMIN"):
            raise HarnessError("BUDGET_INCREASE_REQUIRES_OWNER", "only OWNER/ADMIN may raise budgets", status=403)
        budget.update({k: int(v) for k, v in plan_budget.items() if k in budget})
    for spec in specs:
        if spec.budget and any(spec.budget.get(k, 0) > v for k, v in DEFAULT_TASK_BUDGET.items()) \
                and actor_role not in ("OWNER", "ADMIN"):
            raise HarnessError("BUDGET_INCREASE_REQUIRES_OWNER", "only OWNER/ADMIN may raise task budgets", status=403)
    codes = set(db.scalars(select(AcceptanceCriterion.criterion_code).where(
        AcceptanceCriterion.requirement_version_id == version.requirement_version_id)).all())
    errors = validate_dag(specs, budget, criteria_codes=codes)
    if errors:
        raise HarnessError("DAG_INVALID", "task DAG failed validation", status=422, details={"errors": errors})
    for spec in specs:
        if spec.owner_type == "USER" and (spec.owner_id is None
                                          or active_membership(db, task.project_id, spec.owner_id) is None):
            raise HarnessError("OWNER_NOT_MEMBER", f"owner of {spec.task_key} is not an active member", status=422)
    plan = ExecutionPlan(project_id=task.project_id, task_id=task_id, requirement_version_id=version.requirement_version_id,
                         requirement_hash=version.requirement_hash, pre_snapshot_id=snapshot.project_snapshot_id,
                         snapshot_hash=snapshot.snapshot_hash, max_concurrency=max(1, min(3, max_concurrency)),
                         created_by_user_id=created_by_user_id, **budget)
    db.add(plan)
    db.flush()
    rows: dict[str, PlanTask] = {}
    for spec in specs:
        tb = {**DEFAULT_TASK_BUDGET, **(spec.budget or {})}
        row = PlanTask(plan_id=plan.plan_id, project_id=task.project_id, task_key=spec.task_key, title=spec.title[:255],
                       task_type=spec.task_type, role=spec.role, objective=spec.objective,
                       acceptance_criteria_ids=list(spec.acceptance_criteria), owner_type=spec.owner_type,
                       owner_id=spec.owner_id, read_only=not spec.write_paths,
                       write_paths=[normalize_scope_path(p) for p in spec.write_paths],
                       allowed_tools=list(dict.fromkeys(spec.allowed_tools)), verification=spec.verification or {},
                       priority=spec.priority, retry_cap=spec.retry_cap,
                       idempotency_key=f"{plan.plan_id}:{spec.task_key}", **tb)
        db.add(row)
        rows[spec.task_key] = row
    db.flush()
    for spec in specs:
        for dep in spec.depends_on:
            db.add(PlanTaskDependency(plan_task_id=rows[spec.task_key].plan_task_id,
                                      depends_on_plan_task_id=rows[dep].plan_task_id))
    db.flush()
    for row in rows.values():
        record_event(db, row, "PLANNED", actor_type="USER", actor_id=created_by_user_id)
    return plan


def activate_plan(db: Session, plan_id: str, *, actor_id: str) -> ExecutionPlan:
    plan = db.scalar(select(ExecutionPlan).where(ExecutionPlan.plan_id == plan_id).with_for_update())
    if plan is None:
        raise HarnessError("NOT_FOUND", "plan not found", status=404)
    if plan.status != "VALIDATED":
        raise HarnessError("INVALID_PLAN_STATE", f"plan is {plan.status}")
    plan.status, plan.row_version = "ACTIVE", plan.row_version + 1
    for row in db.scalars(select(PlanTask).where(PlanTask.plan_id == plan_id)).all():
        target = "READY" if not _dependencies(db, row.plan_task_id) else "WAITING_DEPENDENCY"
        transition(db, row, target, actor_type="USER", actor_id=actor_id, reason="plan activated")
    return plan


# ===================================================================== baseline / preflight
def baseline_problem(db: Session, plan: ExecutionPlan) -> str | None:
    version, snapshot = approved_baseline(db, plan.task_id)
    if version is None or version.requirement_version_id != plan.requirement_version_id \
            or version.requirement_hash != plan.requirement_hash:
        return "STALE_BASELINE_REQUIREMENT"
    if snapshot is None or snapshot.project_snapshot_id != plan.pre_snapshot_id or snapshot.snapshot_hash != plan.snapshot_hash:
        return "STALE_BASELINE_SNAPSHOT"
    project = db.get_one(Project, plan.project_id)
    if not project.is_authorized:
        return "PROJECT_NOT_AUTHORIZED"
    if active_membership(db, plan.project_id, plan.created_by_user_id) is None:
        return "INITIATOR_MEMBERSHIP_REVOKED"
    return None


def _block_stale(db: Session, task: PlanTask, problem: str, worker_id: str) -> None:
    transition(db, task, "BLOCKED", actor_type="SYSTEM", actor_id=worker_id, reason=problem,
               blocker_type=problem, blocker_next_actor="PROJECT_OWNER")


# ===================================================================== claim / lease / heartbeat
def claim_next(db: Session, worker_id: str, *, project_id: str | None = None) -> PlanTask | None:
    """Claim one READY task whose dependencies all SUCCEEDED, highest priority first, SKIP LOCKED."""
    query = (select(PlanTask).join(ExecutionPlan, ExecutionPlan.plan_id == PlanTask.plan_id)
             .where(PlanTask.state == "READY", ExecutionPlan.status == "ACTIVE")
             .order_by(PlanTask.priority.desc(), PlanTask.created_at, PlanTask.plan_task_id)
             .with_for_update(skip_locked=True, of=PlanTask).limit(1))  # lock one candidate at a time
    if project_id:
        query = query.where(PlanTask.project_id == project_id)
    tried: list[str] = []
    for _ in range(20):
        task = db.scalar(query.where(PlanTask.plan_task_id.not_in(tried)) if tried else query)
        if task is None:
            return None
        tried.append(task.plan_task_id)
        if any(d.state != "SUCCEEDED" for d in _dependencies(db, task.plan_task_id)):
            transition(db, task, "WAITING_DEPENDENCY", actor_type="SYSTEM", actor_id=worker_id, reason="dependency not done")
            continue
        plan = db.get_one(ExecutionPlan, task.plan_id)
        problem = baseline_problem(db, plan)
        if problem:
            _block_stale(db, task, problem, worker_id)
            continue
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"claim:{task.project_id}"})
        active = db.scalar(select(func.count()).select_from(PlanTask).where(
            PlanTask.project_id == task.project_id, PlanTask.state.in_(ACTIVE_STATES))) or 0
        if active >= plan.max_concurrency:
            continue
        now = utcnow()
        task.attempt_no += 1
        transition(db, task, "CLAIMED", actor_type="WORKER", actor_id=worker_id, reason="claimed",
                   evidence={"attempt_no": task.attempt_no})
        task.lease_owner, task.lease_expires_at, task.heartbeat_at = worker_id, now + LEASE, now
        db.flush()
        return task
    return None


def heartbeat(db: Session, task: PlanTask, worker_id: str) -> PlanTask:
    now = utcnow()
    result = db.execute(update(PlanTask).where(
        PlanTask.plan_task_id == task.plan_task_id, PlanTask.lease_owner == worker_id,
        PlanTask.state.in_(ACTIVE_STATES), PlanTask.lease_expires_at > now)
        .values(heartbeat_at=now, lease_expires_at=now + LEASE).execution_options(synchronize_session=False))
    if _rowcount(result) != 1:
        raise LeaseLost()
    db.refresh(task)
    return task


def checkpoint(db: Session, task: PlanTask, worker_id: str) -> None:
    """Called by workers between steps: renew lease, honour cancellation, re-check the pinned baseline."""
    db.refresh(task)
    if task.cancel_requested_at is not None:
        raise Cancelled()
    heartbeat(db, task, worker_id)
    problem = baseline_problem(db, db.get_one(ExecutionPlan, task.plan_id))
    if problem:
        raise HarnessError(problem, "pinned requirement/snapshot/authorization changed; stopping before mutation")


def recover_expired_leases(db: Session, *, actor_id: str = "coordinator") -> list[str]:
    now = utcnow()
    expired = db.scalars(select(PlanTask).where(PlanTask.state.in_(ACTIVE_STATES), PlanTask.lease_expires_at < now)
                         .with_for_update(skip_locked=True)).all()
    for task in expired:
        transition(db, task, "RECOVERY_REQUIRED", actor_type="SYSTEM", actor_id=actor_id,
                   reason="lease expired without heartbeat",
                   evidence={"lease_owner": task.lease_owner, "lease_expired_at": task.lease_expires_at.isoformat() if task.lease_expires_at else None})
    from .agents import time_out_expired_runs  # agent runs follow the same lease rules

    time_out_expired_runs(db)
    return [t.plan_task_id for t in expired]


def reconcile_recovery(db: Session, task: PlanTask, *, actor_type: str, actor_id: str, decision: str,
                       reason: str) -> PlanTask:
    """Inspect durable state before resuming: last event, recorded tool mutations, workspace drift."""
    if task.state != "RECOVERY_REQUIRED":
        raise HarnessError("INVALID_TRANSITION", "task is not awaiting recovery")
    calls = db.scalars(select(TaskEvent).where(TaskEvent.plan_task_id == task.plan_task_id,
                                               TaskEvent.event_type == "TOOL_CALL")).all()
    workspace = db.get(TaskWorkspace, task.workspace_id) if task.workspace_id else None
    last = db.scalar(select(TaskEvent).where(TaskEvent.plan_task_id == task.plan_task_id)
                     .order_by(TaskEvent.occurred_at.desc()).limit(1))
    evidence = {"last_event": last.event_type if last else None, "tool_operations": len(calls),
                "completed_operation_hashes": sorted({str(c.evidence["input_hash"]) for c in calls
                                                      if c.evidence.get("status") == "SUCCESS"
                                                      and c.evidence.get("input_hash") is not None}),
                "workspace_drift": workspace_changes(workspace) if workspace else []}
    if decision == "RESUME":
        if task.attempt_no > task.retry_cap:
            return transition(db, task, "FAILED", actor_type=actor_type, actor_id=actor_id, reason="retry cap reached",
                              evidence=evidence, failure_code="RETRY_CAP_EXHAUSTED")
        return transition(db, task, "READY", actor_type=actor_type, actor_id=actor_id, reason=reason, evidence=evidence,
                          event_type="RECOVERY_RESUME")
    if decision == "MANUAL":
        return transition(db, task, "BLOCKED", actor_type=actor_type, actor_id=actor_id, reason=reason, evidence=evidence,
                          blocker_type="MANUAL_RECOVERY", blocker_next_actor="PROJECT_OWNER")
    if decision == "FAIL":
        return transition(db, task, "FAILED", actor_type=actor_type, actor_id=actor_id, reason=reason, evidence=evidence,
                          failure_code="RECOVERY_ABANDONED")
    raise HarnessError("INVALID_DECISION", "decision must be RESUME, MANUAL or FAIL", status=422)


def request_cancel(db: Session, task: PlanTask, *, actor_type: str, actor_id: str, reason: str) -> PlanTask:
    if task.state in TERMINAL_STATES:
        raise HarnessError("ALREADY_TERMINAL", f"task is {task.state}")
    if task.state in ACTIVE_STATES:
        task.cancel_requested_at = utcnow()  # cooperative: worker stops at its next checkpoint
        record_event(db, task, "CANCEL_REQUESTED", actor_type=actor_type, actor_id=actor_id, reason=reason)
        return task
    return transition(db, task, "CANCELLED", actor_type=actor_type, actor_id=actor_id, reason=reason)


def finish_cancel(db: Session, task: PlanTask, worker_id: str, partial: dict) -> PlanTask:
    return transition(db, task, "CANCELLED", actor_type="WORKER", actor_id=worker_id, reason="cancelled at checkpoint",
                      evidence={"partial": partial})


# ===================================================================== budgets
class TaskBudget:
    """Gateway budget adapter backed by plan_task counters (row-locked; failed calls count)."""

    def __init__(self, db_factory, plan_task_id: str, stage: str):
        self.db_factory, self.plan_task_id, self.stage = db_factory, plan_task_id, stage

    def _available(self, task: PlanTask, locality: str) -> int:
        if locality == "LOCAL":
            return task.local_token_budget - task.local_tokens_used - task.local_tokens_reserved
        cap = task.central_token_budget
        if self.stage not in RESERVE_STAGES:  # 20% held back for evaluation / diagnosis / correction
            cap = int(cap * (1 - RESERVE_RATIO))
        return cap - task.central_tokens_used - task.central_tokens_reserved

    def reserve(self, locality: str, tokens: int):
        with self.db_factory() as db:
            task = db.scalar(select(PlanTask).where(PlanTask.plan_task_id == self.plan_task_id).with_for_update())
            if task.model_calls_used >= task.model_call_budget:
                raise BudgetExceeded("model call budget exhausted")
            if tokens > self._available(task, locality):
                raise BudgetExceeded(f"{locality.lower()} token budget cannot cover the maximum response")
            if locality == "LOCAL":
                task.local_tokens_reserved += tokens
            else:
                task.central_tokens_reserved += tokens
            task.model_calls_used += 1
            db.commit()
        return (locality, tokens)

    def settle(self, reservation, actual):
        locality, tokens = reservation
        spent = tokens if actual is None else actual  # unknown usage keeps the whole reservation
        with self.db_factory() as db:
            task = db.scalar(select(PlanTask).where(PlanTask.plan_task_id == self.plan_task_id).with_for_update())
            if locality == "LOCAL":
                task.local_tokens_reserved -= tokens
                task.local_tokens_used += spent
            else:
                task.central_tokens_reserved -= tokens
                task.central_tokens_used += spent
            if actual is None:
                task.unknown_usage_calls += 1
            db.commit()


def charge_tool_call(db: Session, task: PlanTask) -> None:
    result = db.execute(update(PlanTask).where(PlanTask.plan_task_id == task.plan_task_id,
                                               PlanTask.tool_calls_used < PlanTask.tool_call_budget)
                        .values(tool_calls_used=PlanTask.tool_calls_used + 1)
                        .execution_options(synchronize_session=False))
    if _rowcount(result) != 1:
        raise BudgetExceeded("tool call budget exhausted")
    db.refresh(task)


def exhaust_budget(db: Session, task: PlanTask, worker_id: str, detail: str) -> PlanTask:
    return transition(db, task, "BUDGET_EXHAUSTED", actor_type="WORKER", actor_id=worker_id, reason=detail[:255],
                      failure_code="BUDGET_EXHAUSTED",
                      evidence={"central_used": task.central_tokens_used, "local_used": task.local_tokens_used,
                                "model_calls": task.model_calls_used, "tool_calls": task.tool_calls_used})


def create_successor(db: Session, task: PlanTask, *, actor_id: str, actor_role: str, budget: dict) -> PlanTask:
    """Only OWNER/ADMIN continue a budget-exhausted (or blocked) task, as a new task with a raised budget."""
    if actor_role not in ("OWNER", "ADMIN"):
        raise HarnessError("FORBIDDEN", "only OWNER/ADMIN may authorize a successor", status=403)
    if task.state not in ("BUDGET_EXHAUSTED", "BLOCKED", "FAILED"):
        raise HarnessError("INVALID_TRANSITION", "successors replace exhausted, blocked or failed tasks")
    successor = PlanTask(**{c: getattr(task, c) for c in (
        "plan_id", "project_id", "title", "task_type", "role", "objective", "acceptance_criteria_ids", "owner_type",
        "owner_id", "read_only", "write_paths", "allowed_tools", "verification", "priority", "retry_cap",
        "central_token_budget", "local_token_budget", "model_call_budget", "tool_call_budget", "wall_clock_seconds",
        "attempt_model_keys")})
    for key, value in budget.items():
        if key in DEFAULT_TASK_BUDGET:
            setattr(successor, key, int(value))
    successor.task_key = f"{task.task_key}~{task.row_version}"[:64]
    successor.idempotency_key = f"{task.idempotency_key}:successor:{task.row_version}"
    successor.supersedes_plan_task_id = task.plan_task_id
    plan = db.get_one(ExecutionPlan, task.plan_id)
    if plan.status == "FAILED":  # the plan closed when its last task failed; an authorized successor resumes it
        plan.status, plan.completed_at, plan.row_version = "ACTIVE", None, plan.row_version + 1
    db.add(successor)
    db.flush()
    for dep in _dependencies(db, task.plan_task_id):
        db.add(PlanTaskDependency(plan_task_id=successor.plan_task_id, depends_on_plan_task_id=dep.plan_task_id))
    for child in _dependents(db, task.plan_task_id):
        db.add(PlanTaskDependency(plan_task_id=child.plan_task_id, depends_on_plan_task_id=successor.plan_task_id))
        if child.state == "BLOCKED" and child.blocker_type == "DEPENDENCY_FAILED":
            transition(db, child, "READY", actor_type="USER", actor_id=actor_id, reason="successor created")
            transition(db, child, "WAITING_DEPENDENCY", actor_type="SYSTEM", actor_id="coordinator",
                       reason="waits for successor")
    db.flush()
    record_event(db, successor, "PLANNED", actor_type="USER", actor_id=actor_id,
                 evidence={"supersedes": task.plan_task_id})
    if task.state in TERMINAL_STATES:  # FAILED stays FAILED (terminal never reopens); the link is an event
        record_event(db, task, "SUPERSEDED_BY", actor_type="USER", actor_id=actor_id,
                     evidence={"successor": successor.plan_task_id})
    else:
        transition(db, task, "SUPERSEDED", actor_type="USER", actor_id=actor_id, reason="successor created",
                   evidence={"successor": successor.plan_task_id})
    deps_done = all(d.state == "SUCCEEDED" for d in _dependencies(db, successor.plan_task_id))
    transition(db, successor, "READY" if deps_done else "WAITING_DEPENDENCY", actor_type="USER", actor_id=actor_id)
    return successor


# ===================================================================== workspaces
def workspace_root() -> Path:
    root = Path(os.getenv("ST_WORKSPACE_ROOT", str(Path(__file__).resolve().parents[2] / ".st_workspaces")))
    root.mkdir(parents=True, exist_ok=True)
    return root


def workspace_path(workspace: TaskWorkspace) -> Path:
    return workspace_root() / workspace.storage_key


def _manifest(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in WORKSPACE_IGNORE and not (Path(dirpath) / d).is_symlink()]
        for name in filenames:
            path = Path(dirpath) / name
            if path.is_symlink() or not path.is_file():
                continue
            out[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def create_workspace(db: Session, task: PlanTask) -> TaskWorkspace:
    """Isolated copy of the project tree; the base manifest pins every file hash for the merge check."""
    if task.workspace_id:
        return db.get_one(TaskWorkspace, task.workspace_id)
    plan = db.get_one(ExecutionPlan, task.plan_id)
    project = db.get_one(Project, task.project_id)
    source = Path(project.repository_path).resolve()
    storage_key = _hash(f"{task.plan_task_id}:{os.urandom(8).hex()}")[:40]
    target = workspace_root() / storage_key

    def ignore(directory, names):
        return {n for n in names if n in WORKSPACE_IGNORE or (Path(directory) / n).is_symlink()}

    shutil.copytree(source, target, ignore=ignore)
    workspace = TaskWorkspace(plan_task_id=task.plan_task_id, project_id=task.project_id,
                              base_snapshot_hash=plan.snapshot_hash, base_manifest=_manifest(target),
                              storage_key=storage_key)
    db.add(workspace)
    db.flush()
    task.workspace_id = workspace.workspace_id
    db.flush()
    return workspace


def workspace_changes(workspace: TaskWorkspace) -> list[dict]:
    current = _manifest(workspace_path(workspace))
    base = workspace.base_manifest
    changes = []
    for path in sorted(set(current) | set(base)):
        before, after = base.get(path), current.get(path)
        if before != after:
            changes.append({"path": path, "before": before, "after": after,
                            "change": "ADDED" if before is None else "DELETED" if after is None else "MODIFIED"})
    return changes


# ===================================================================== locks
def acquire_lock(db: Session, task: PlanTask, resource_key: str) -> ResourceLock:
    key = normalize_scope_path(resource_key)
    if not task.write_paths or not any(_path_overlaps(key, p) and key.startswith(p.rstrip("/"))
                                       for p in task.write_paths):
        raise HarnessError("PATH_NOT_GRANTED", f"{key} is outside the task's write paths", status=403)
    now = utcnow()
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"lock:{task.project_id}:{key}"})
    live = db.scalars(select(ResourceLock).where(ResourceLock.project_id == task.project_id,
                                                 ResourceLock.released_at.is_(None))).all()
    for lock in live:
        if not _path_overlaps(lock.resource_key, key):
            continue
        if lock.lease_expires_at <= now:
            lock.released_at, lock.release_reason = now, "LEASE_EXPIRED"
            continue
        if lock.owner_plan_task_id == task.plan_task_id and lock.resource_key == key:
            lock.lease_expires_at = now + LOCK_LEASE
            db.flush()
            return lock
        raise HarnessError("PATH_LOCKED", f"{key} is locked by another task (one writer per path)",
                           details={"owner_plan_task_id": lock.owner_plan_task_id})
    db.flush()
    lock = ResourceLock(project_id=task.project_id, plan_id=task.plan_id, resource_key=key,
                        owner_plan_task_id=task.plan_task_id, fencing_token=db.scalar(fence_sequence.next_value()),
                        lease_expires_at=now + LOCK_LEASE)
    db.add(lock)
    db.flush()
    return lock


def verify_fence(db: Session, task: PlanTask, path: str, fencing_token: int | None) -> ResourceLock:
    key = normalize_scope_path(path)
    candidates = db.scalars(select(ResourceLock).where(ResourceLock.owner_plan_task_id == task.plan_task_id,
                                                       ResourceLock.released_at.is_(None))).all()
    lock = next((c for c in candidates if key == c.resource_key or key.startswith(c.resource_key.rstrip("/") + "/")), None)
    if lock is None or lock.lease_expires_at <= utcnow():
        raise HarnessError("LOCK_REQUIRED", f"no live lock covers {key}", status=409)
    if fencing_token is not None and fencing_token != lock.fencing_token:
        raise HarnessError("STALE_FENCING_TOKEN", "an expired lock owner cannot commit", status=409)
    return lock


def release_locks(db: Session, task: PlanTask, reason: str) -> None:
    for lock in db.scalars(select(ResourceLock).where(ResourceLock.owner_plan_task_id == task.plan_task_id,
                                                      ResourceLock.released_at.is_(None))).all():
        lock.released_at, lock.release_reason = utcnow(), reason[:32]
    db.flush()


# ===================================================================== tool calls inside the harness
def run_tool(db: Session, task: PlanTask, *, worker_id: str, tool_name: str, arguments: dict,
             agent_run_id: str | None = None, fencing_token: int | None = None) -> dict:
    from .tools import execute_tool

    if tool_name not in task.allowed_tools:
        raise HarnessError("TOOL_NOT_ALLOWED", f"{tool_name} is not allowed for this task", status=403)
    if task.state != "RUNNING" and not (task.state == "VERIFYING" and tool_name in EXEC_TOOLS | READ_TOOLS):
        raise HarnessError("INVALID_STATE", f"tools run only while RUNNING (task is {task.state})")
    checkpoint(db, task, worker_id)
    if agent_run_id:
        from .agents import preflight_agent

        preflight_agent(db, agent_run_id, task, tool_name=tool_name)
    if tool_name in MUTATING_TOOLS:
        if task.read_only:
            raise HarnessError("READ_ONLY_TASK", "read-only tasks cannot mutate", status=403)
        for written in mutated_paths(tool_name, arguments):  # both ends of a move are fenced
            verify_fence(db, task, written, fencing_token)
    charge_tool_call(db, task)
    if tool_name in KNOWLEDGE_TOOL_NAMES:  # shared memory / code index: no workspace involved
        from .agent_knowledge import run as run_knowledge

        result = run_knowledge(db, task, agent_run_id=agent_run_id, tool_name=tool_name, arguments=arguments)
        record_event(db, task, "TOOL_CALL", actor_type="AGENT" if agent_run_id else "WORKER",
                     actor_id=agent_run_id or worker_id,
                     evidence={"tool": tool_name, "operation_id": result["operation_id"], "status": result["status"],
                               "input_hash": result["audit"]["input_hash"],
                               "output_hash": result["audit"]["output_hash"]})
        return result
    workspace = create_workspace(db, task)
    plan = db.get_one(ExecutionPlan, task.plan_id)
    db.commit()  # state, budget and lease are durable before the external operation
    result = execute_tool(db, plan.task_id, plan.created_by_user_id, tool_name, arguments,
                          execution_id=None, workspace_root=workspace_path(workspace))
    record_event(db, task, "TOOL_CALL", actor_type="AGENT" if agent_run_id else "WORKER",
                 actor_id=agent_run_id or worker_id,
                 evidence={"tool": tool_name, "operation_id": result["operation_id"], "status": result["status"],
                           "input_hash": result["audit"]["input_hash"], "output_hash": result["audit"]["output_hash"]})
    return result


# ===================================================================== verification, review, merge
def submit_for_verification(db: Session, task: PlanTask, *, worker_id: str, summary: str) -> PlanTask:
    return transition(db, task, "VERIFYING", actor_type="WORKER", actor_id=worker_id, reason=summary[:255],
                       evidence={"changes": workspace_changes(db.get_one(TaskWorkspace, task.workspace_id))
                                 if task.workspace_id else []})


def record_verification(db: Session, task: PlanTask, *, worker_id: str, passed: bool, evidence: dict) -> PlanTask:
    if passed:
        return transition(db, task, "REVIEW_REQUIRED", actor_type="WORKER", actor_id=worker_id,
                          reason="deterministic verification passed", evidence={"verification": evidence})
    if task.attempt_no <= task.retry_cap:
        return transition(db, task, "RETRY_WAIT", actor_type="WORKER", actor_id=worker_id,
                          reason="verification failed; bounded retry", evidence={"verification": evidence},
                          failure_code="VERIFICATION_FAILED")
    return transition(db, task, "FAILED", actor_type="WORKER", actor_id=worker_id, reason="verification failed",
                      evidence={"verification": evidence}, failure_code="VERIFICATION_FAILED")


def latest_verification(db: Session, task: PlanTask) -> dict | None:
    event = db.scalar(select(TaskEvent).where(TaskEvent.plan_task_id == task.plan_task_id,
                                              TaskEvent.to_state == "REVIEW_REQUIRED")
                      .order_by(TaskEvent.occurred_at.desc()).limit(1))
    return event.evidence.get("verification") if event else None


def task_authors(db: Session, task: PlanTask) -> set[str]:
    from .harness_models import AgentRun

    authors = {task.owner_id}
    authors |= set(db.scalars(select(AgentRun.agent_id).where(AgentRun.plan_task_id == task.plan_task_id)).all())
    return authors


def review_and_merge(db: Session, task: PlanTask, *, reviewer_type: str, reviewer_id: str, approve: bool,
                     notes: str, reviewer_role: str | None = None) -> dict:
    """Independent review (never by an author), then serialized, hash-checked merge into the project tree."""
    if task.state != "REVIEW_REQUIRED":
        raise HarnessError("INVALID_STATE", f"task is {task.state}, not REVIEW_REQUIRED")
    if reviewer_id in task_authors(db, task):
        raise HarnessError("SELF_REVIEW_FORBIDDEN", "authors cannot review or approve their own work", status=403)
    if reviewer_type == "USER" and reviewer_role not in ("OWNER", "ADMIN", "REVIEWER", "MEMBER"):
        raise HarnessError("FORBIDDEN", "viewers cannot review", status=403)
    review = {"reviewer_type": reviewer_type, "reviewer_id": reviewer_id, "approved": approve, "notes": notes[:2000]}
    if not approve:
        state = "RETRY_WAIT" if task.attempt_no <= task.retry_cap else "FAILED"
        transition(db, task, state, actor_type=reviewer_type, actor_id=reviewer_id, reason="review rejected",
                   evidence={"review": review}, failure_code="REVIEW_REJECTED")
        return {"status": state}
    plan = db.get_one(ExecutionPlan, task.plan_id)
    problem = baseline_problem(db, plan)
    if problem:
        _block_stale(db, task, problem, reviewer_id)
        return {"status": "BLOCKED", "reason": problem}
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"merge:{plan.project_id}"})
    sequence = (db.scalar(select(func.max(MergeRecord.sequence_no)).where(MergeRecord.plan_id == plan.plan_id)) or 0) + 1
    verification = latest_verification(db, task)
    if task.read_only or not task.workspace_id:
        transition(db, task, "SUCCEEDED", actor_type=reviewer_type, actor_id=reviewer_id, reason="review approved",
                   evidence={"verification": verification or {"read_only": True}, "review": review})
        return {"status": "SUCCEEDED", "merged_files": []}
    workspace = db.get_one(TaskWorkspace, task.workspace_id)
    changes = workspace_changes(workspace)
    project_root = Path(db.get_one(Project, plan.project_id).repository_path).resolve()
    conflicts = []
    for change in changes:
        path = change["path"]
        if not any(path == p or path.startswith(p.rstrip("/") + "/") for p in task.write_paths):
            conflicts.append({"path": path, "reason": "OUTSIDE_WRITE_SCOPE"})
            continue
        target = project_root / path
        current = hashlib.sha256(target.read_bytes()).hexdigest() if target.is_file() else None
        if current != change["before"]:
            conflicts.append({"path": path, "reason": "BASE_CHANGED", "expected": change["before"], "found": current})
        try:
            verify_fence(db, task, path, None)
        except HarnessError as error:
            conflicts.append({"path": path, "reason": error.code})
    if conflicts:
        conflict_task = PlanTask(plan_id=plan.plan_id, project_id=plan.project_id,
                                 task_key=f"conflict-{task.task_key}-{sequence}"[:64], title=f"Resolve merge conflict: {task.title}"[:255],
                                 task_type="CONFLICT_RESOLUTION", role="COORDINATOR",
                                 objective="Human resolution of conflicting changes; no last-write-wins.",
                                 owner_type="USER", owner_id=plan.created_by_user_id, read_only=True, write_paths=[],
                                 allowed_tools=["read_file", "inspect_diff"], verification={}, priority=task.priority + 1,
                                 idempotency_key=f"{task.idempotency_key}:conflict:{sequence}", **DEFAULT_TASK_BUDGET)
        db.add(conflict_task)
        db.flush()
        record_event(db, conflict_task, "PLANNED", actor_type="SYSTEM", actor_id="coordinator",
                     evidence={"conflicts": conflicts})
        db.add(MergeRecord(plan_id=plan.plan_id, plan_task_id=task.plan_task_id, workspace_id=workspace.workspace_id,
                           sequence_no=sequence, status="CONFLICT", changed_files=changes, conflicts=conflicts,
                           conflict_plan_task_id=conflict_task.plan_task_id, merged_by_type=reviewer_type,
                           merged_by_id=reviewer_id))
        workspace.status = "CONFLICT"
        transition(db, task, "BLOCKED", actor_type="SYSTEM", actor_id="coordinator", reason="merge conflict",
                   evidence={"conflicts": conflicts, "review": review}, blocker_type="MERGE_CONFLICT",
                   blocker_next_actor="PROJECT_OWNER")
        return {"status": "CONFLICT", "conflicts": conflicts, "conflict_plan_task_id": conflict_task.plan_task_id}
    source_root = workspace_path(workspace)
    from . import git_ops

    branch = git_ops.prepare_branch(project_root, plan.task_id) if changes else None
    for change in changes:  # keep a bounded textual/structural diff as review evidence (child 06)
        change.update(describe_change(project_root / change["path"], source_root / change["path"], change["path"]))
    for change in changes:
        target = project_root / change["path"]
        if change["after"] is None:
            target.unlink(missing_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".st-merge")
            tmp.write_bytes((source_root / change["path"]).read_bytes())
            os.replace(tmp, target)
    db.add(MergeRecord(plan_id=plan.plan_id, plan_task_id=task.plan_task_id, workspace_id=workspace.workspace_id,
                       sequence_no=sequence, status="MERGED" if changes else "NO_CHANGES", changed_files=changes,
                       merged_by_type=reviewer_type, merged_by_id=reviewer_id))
    workspace.status, workspace.closed_at = "MERGED", utcnow()
    git = git_ops.commit(project_root, [c["path"] for c in changes],
                         f"{task.title}\n\nSecure Token agent change ({task.task_key}), reviewed by "
                         f"{reviewer_type.lower()} {reviewer_id}.") if branch is not None else None
    transition(db, task, "SUCCEEDED", actor_type=reviewer_type, actor_id=reviewer_id, reason="reviewed and merged",
               evidence={"verification": verification or {}, "review": review, "merged": changes, "git": git})
    if changes:
        post_what_changed(db, plan, task, changes, git, verification, project_root)
    return {"status": "SUCCEEDED", "merged_files": [c["path"] for c in changes], "sequence_no": sequence, "git": git}


def post_what_changed(db: Session, plan: ExecutionPlan, task: PlanTask, changes: list[dict], git: dict | None,
                      verification: dict | None, project_root: Path) -> None:
    """Proof of execution in the task's thread: the files the agents changed (with the diff), the checks that ran,
    and the commit in the user's own repository. The parent thread is told too."""
    from .models import Task
    from .threads import append, notify_workspace, task_thread

    parent = db.get(Task, plan.task_id)
    if parent is None:
        return
    files = []
    for change in changes:
        diff = change.get("diff") or ""
        lines = diff.splitlines()
        files.append({"path": change["path"], "category": change.get("category"),
                      "added": sum(1 for ln in lines if ln.startswith("+") and not ln.startswith("+++")),
                      "removed": sum(1 for ln in lines if ln.startswith("-") and not ln.startswith("---")),
                      "status": "deleted" if change.get("after") is None else
                                "added" if change.get("before") is None else "modified",
                      "diff": diff[:DIFF_LIMIT]})
    check = verification or {}
    ran = check.get("method") == "COMMAND"
    check_line = (f"Ran `{check.get('command')}`: exit code {check.get('exit_code')} (passed)." if ran else
                  "No automated check was configured for this step; an independent reviewer approved it.")
    rows = [f"- `{f['path']}` ({f['status']}, +{f['added']} −{f['removed']})" for f in files]
    text = "\n".join([f"**What changed: {task.title}**", "", *rows, "",
                      check_line,
                      (f"Committed on branch `{git['branch']}` ({git['commit'][:10]}) in `{project_root}`."
                       if git else f"Written to `{project_root}` (not committed: git is off or this is not a "
                       "git repository).")])
    append(db, task_thread(db, parent), "assistant", text, task_id=parent.task_id,
           meta={"kind": "changes", "plan_task_id": task.plan_task_id, "files": files, "git": git,
                 "repository": str(project_root),
                 "check": {"command": check.get("command"), "exit_code": check.get("exit_code")} if ran else None})
    notify_workspace(db, parent.project_id, parent.user_id,
                     f"**{_short(parent.raw_request)}**: {len(files)} file(s) changed"
                     + (f" and committed on `{git['branch']}`." if git else "."), parent.task_id)


def _short(text: str, limit: int = 70) -> str:
    first = (text or "").strip().splitlines()[0] if (text or "").strip() else "Task"
    return first if len(first) <= limit else first[: limit - 1] + "…"


DIFF_LIMIT = 20_000


def classify_path(path: str) -> str:
    lower = path.lower()
    name = lower.rsplit("/", 1)[-1]
    if "migration" in lower or lower.endswith(".sql"):
        return "DB_SCHEMA"
    if name.startswith("test_") or "/tests/" in f"/{lower}" or name.endswith((".test.ts", ".test.tsx", "_test.py")):
        return "TEST"
    if name in ("requirements.txt", "package.json", "package-lock.json", "pyproject.toml", "poetry.lock", "uv.lock"):
        return "DEPENDENCY"
    if name.endswith((".md", ".rst", ".txt")) or lower.startswith("docs/"):
        return "DOCUMENT"
    if name.endswith((".yml", ".yaml", ".toml", ".ini", ".cfg", ".env.example")) or name.startswith("."):
        return "CONFIG"
    if "route" in name or "api" in lower.split("/")[0:-1] or name.endswith((".openapi.json",)):
        return "API"
    if name.endswith((".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".java", ".css", ".html")):
        return "SOURCE"
    return "UNKNOWN"


def describe_change(before_path: Path, after_path: Path, rel: str) -> dict:
    import difflib
    import json as _json

    def read(path: Path) -> bytes | None:
        return path.read_bytes() if path.is_file() else None

    before, after = read(before_path), read(after_path)
    info: dict = {"category": classify_path(rel)}
    try:
        before_text = before.decode("utf-8") if before is not None else ""
        after_text = after.decode("utf-8") if after is not None else ""
    except UnicodeDecodeError:
        info["diff"] = "[binary change]"
        return info
    diff = "".join(difflib.unified_diff(before_text.splitlines(keepends=True), after_text.splitlines(keepends=True),
                                        fromfile=f"a/{rel}", tofile=f"b/{rel}"))
    truncated = len(diff) > DIFF_LIMIT
    info["diff"] = diff[:DIFF_LIMIT] + ("\n[DIFF_TRUNCATED]" if truncated else "")
    if rel.endswith(".json"):
        try:
            old = _json.loads(before_text) if before_text else {}
            new = _json.loads(after_text) if after_text else {}
            if isinstance(old, dict) and isinstance(new, dict):
                info["structural"] = {"added": sorted(set(new) - set(old)), "removed": sorted(set(old) - set(new)),
                                      "changed": sorted(k for k in set(old) & set(new) if old[k] != new[k])}
        except ValueError:
            info["structural"] = {"error": "invalid JSON"}
    return info


def retry_from_wait(db: Session, task: PlanTask, *, actor_id: str) -> PlanTask:
    if task.attempt_no > task.retry_cap:
        return transition(db, task, "FAILED", actor_type="SYSTEM", actor_id=actor_id, reason="retry cap reached",
                          failure_code="RETRY_CAP_EXHAUSTED")
    return transition(db, task, "READY", actor_type="SYSTEM", actor_id=actor_id, reason="bounded retry",
                      event_type="RETRY")


def task_view(db: Session, task: PlanTask) -> dict:
    return {
        "plan_task_id": task.plan_task_id, "plan_id": task.plan_id, "task_key": task.task_key, "title": task.title,
        "task_type": task.task_type, "role": task.role, "state": task.state, "row_version": task.row_version,
        "owner_type": task.owner_type, "owner_id": task.owner_id, "read_only": task.read_only,
        "write_paths": task.write_paths, "allowed_tools": task.allowed_tools, "priority": task.priority,
        "attempt_no": task.attempt_no, "retry_cap": task.retry_cap, "lease_owner": task.lease_owner,
        "lease_expires_at": task.lease_expires_at.isoformat() if task.lease_expires_at else None,
        "blocker_type": task.blocker_type, "blocker_next_actor": task.blocker_next_actor,
        "failure_code": task.failure_code, "cancel_requested": task.cancel_requested_at is not None,
        "acceptance_criteria": task.acceptance_criteria_ids,
        "depends_on": [d.task_key for d in _dependencies(db, task.plan_task_id)],
        "budget": {"central": [task.central_tokens_used, task.central_token_budget],
                   "local": [task.local_tokens_used, task.local_token_budget],
                   "model_calls": [task.model_calls_used, task.model_call_budget],
                   "tool_calls": [task.tool_calls_used, task.tool_call_budget],
                   "unknown_usage_calls": task.unknown_usage_calls},
    }
