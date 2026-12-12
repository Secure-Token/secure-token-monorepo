"""Child 06 review contract.

A decision binds the exact object id + current hash; any hash change invalidates earlier approvals. Decisions
are append-only with a per-object sequence: the caller states the sequence it saw, so concurrent members
cannot silently overwrite each other (first commit wins, second gets STALE_REVIEW_STATE). There is no implicit
approval. Authors (task owner or an agent that ran the task) never accept or waive their own work. WAIVE is
OWNER/ADMIN only, needs a reason, scope and expiry, and is refused for protected classes.
"""
from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .harness import (
    HarnessError,
    classify_path,
    describe_change,
    review_and_merge,
    task_authors,
    workspace_changes,
)
from .harness_models import AgentRun, ExecutionPlan, PlanTask, TaskWorkspace
from .models import (
    ModelCall,
    Project,
    ProjectSnapshot,
    Requirement,
    RequirementVersion,
    TokenUsageSnapshot,
    utcnow,
)
from .review_models import REVIEW_DECISIONS, ReviewDecision

PROTECTED_CLASSES = {"AUTH", "AUTHORIZATION", "SECRET_HANDLING", "MANDATORY_AC", "CRITICAL_AC", "SNAPSHOT_INTEGRITY",
                     "DETERMINISTIC_SAFETY", "TENANT_ISOLATION", "SECURITY"}
MAX_WAIVER = timedelta(days=90)


def _canonical(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def plan_task_hash(db: Session, task: PlanTask) -> str:
    if not task.workspace_id:
        return _canonical({"plan_task_id": task.plan_task_id, "row_version": task.row_version, "read_only": True})
    changes = workspace_changes(db.get_one(TaskWorkspace, task.workspace_id))
    return _canonical([{k: c[k] for k in ("path", "before", "after")} for c in changes])


def resolve_object(db: Session, task_id: str, object_type: str, object_id: str) -> tuple[str, str]:
    """(project_id, current hash) of a reviewable object that belongs to task_id; 404 otherwise."""
    if object_type == "REQUIREMENT":
        version = db.get(RequirementVersion, object_id)
        requirement = db.get(Requirement, version.requirement_id) if version else None
        if version is None or requirement is None or requirement.task_id != task_id:
            raise HarnessError("NOT_FOUND", "requirement version not found", status=404)
        return _project_of(db, task_id), version.requirement_hash or _canonical(object_id)
    if object_type == "SNAPSHOT":
        snapshot = db.get(ProjectSnapshot, object_id)
        if snapshot is None or snapshot.task_id != task_id:
            raise HarnessError("NOT_FOUND", "snapshot not found", status=404)
        return _project_of(db, task_id), snapshot.snapshot_hash
    if object_type == "PLAN_TASK":
        task = db.get(PlanTask, object_id)
        if task is None or db.get_one(ExecutionPlan, task.plan_id).task_id != task_id:
            raise HarnessError("NOT_FOUND", "plan task not found", status=404)
        return task.project_id, plan_task_hash(db, task)
    if object_type == "ARTIFACT_DECISION":
        from .models import RequirementsReview

        review = db.get(RequirementsReview, object_id)
        if review is None or review.task_id != task_id:
            raise HarnessError("NOT_FOUND", "artifact decision not found", status=404)
        return _project_of(db, task_id), _canonical({"id": object_id, "version": review.version_no,
                                                     "review": review.review_json, "state": review.state})
    raise HarnessError("INVALID_OBJECT", f"unknown review object {object_type}", status=422)


def _project_of(db: Session, task_id: str) -> str:
    from .models import Task

    return db.get_one(Task, task_id).project_id


def decisions_for(db: Session, object_type: str, object_id: str) -> list[ReviewDecision]:
    return list(db.scalars(select(ReviewDecision).where(ReviewDecision.object_type == object_type,
                                                        ReviewDecision.object_id == object_id)
                           .order_by(ReviewDecision.sequence_no)).all())


def review_status(db: Session, object_type: str, object_id: str, current_hash: str) -> str:
    """DRAFT/READY_FOR_REVIEW/APPROVED/CHANGES_REQUESTED/REJECTED/WAIVED/BLOCKED/SUPERSEDED for the current hash."""
    rows = decisions_for(db, object_type, object_id)
    if not rows:
        return "READY_FOR_REVIEW"
    last = rows[-1]
    if last.object_hash != current_hash:
        return "SUPERSEDED" if last.decision == "ACCEPT" else "READY_FOR_REVIEW"
    return {"ACCEPT": "APPROVED", "REQUEST_CHANGE": "CHANGES_REQUESTED", "REJECT": "REJECTED", "WAIVE": "WAIVED",
            "DEFER": "BLOCKED", "ESCALATE": "BLOCKED"}[last.decision]


def is_approved(db: Session, object_type: str, object_id: str, current_hash: str) -> bool:
    rows = [r for r in decisions_for(db, object_type, object_id) if r.item_code is None]
    return bool(rows) and rows[-1].decision == "ACCEPT" and rows[-1].object_hash == current_hash


def decide(db: Session, *, task_id: str, object_type: str, object_id: str, object_hash: str, decision: str,
           expected_sequence: int, actor_user_id: str, actor_role: str, reason: str, item_code: str | None = None,
           item_class: str | None = None, waiver_scope: str | None = None, waiver_days: int | None = None,
           assigned_reviewer_id: str | None = None) -> ReviewDecision:
    if decision not in REVIEW_DECISIONS:
        raise HarnessError("INVALID_DECISION", decision, status=422)
    if actor_role not in ("OWNER", "ADMIN", "REVIEWER", "MEMBER"):
        raise HarnessError("FORBIDDEN", "viewers cannot record review decisions", status=403)
    if not reason or not reason.strip():
        raise HarnessError("REASON_REQUIRED", "every review decision needs a reason", status=422)
    project_id, current = resolve_object(db, task_id, object_type, object_id)
    if object_hash != current:
        raise HarnessError("HASH_MISMATCH", "the displayed version is no longer current; refresh and review again")
    if (object_type == "PLAN_TASK" and decision in ("ACCEPT", "WAIVE")
            and actor_user_id in task_authors(db, db.get_one(PlanTask, object_id))):
        raise HarnessError("SELF_REVIEW_FORBIDDEN", "authors cannot accept or waive their own work", status=403)
    if decision == "WAIVE":
        if actor_role not in ("OWNER", "ADMIN"):
            raise HarnessError("FORBIDDEN", "only OWNER/ADMIN may waive", status=403)
        if not item_code or not waiver_scope or not waiver_days:
            raise HarnessError("WAIVER_INCOMPLETE", "a waiver needs item, scope and expiry", status=422)
        if (item_class or "").upper() in PROTECTED_CLASSES:
            raise HarnessError("WAIVE_FORBIDDEN", f"{item_class} gates can never be waived", status=403)
        if object_type == "PLAN_TASK" and _is_gated_criterion(db, object_id, item_code):
            raise HarnessError("WAIVE_FORBIDDEN", "mandatory/critical acceptance criteria can never be waived", status=403)
    if decision == "ESCALATE" and not assigned_reviewer_id:
        raise HarnessError("REVIEWER_REQUIRED", "escalation names a human reviewer", status=422)
    if decision in ("ACCEPT", "REJECT") and item_code:
        raise HarnessError("INVALID_DECISION", "ACCEPT/REJECT apply to the whole object", status=422)
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"review:{object_type}:{object_id}"))))
    rows = decisions_for(db, object_type, object_id)
    if len(rows) != expected_sequence:
        raise HarnessError("STALE_REVIEW_STATE", f"another decision was recorded first (sequence {len(rows)})")
    outcome: dict = {}
    if object_type == "PLAN_TASK" and decision in ("ACCEPT", "REJECT"):  # same transaction: all or nothing
        outcome = review_and_merge(db, db.get_one(PlanTask, object_id), reviewer_type="USER", reviewer_id=actor_user_id,
                                   approve=decision == "ACCEPT", notes=reason, reviewer_role=actor_role)
    row = ReviewDecision(project_id=project_id, task_id=task_id, object_type=object_type, object_id=object_id,
                         object_hash=current, sequence_no=len(rows) + 1, decision=decision, item_code=item_code,
                         item_class=item_class, reason=reason[:4000], waiver_scope=waiver_scope,
                         waiver_expires_at=utcnow() + min(timedelta(days=waiver_days), MAX_WAIVER) if waiver_days else None,
                         assigned_reviewer_id=assigned_reviewer_id, actor_user_id=actor_user_id, actor_role=actor_role,
                         supersedes_decision_id=rows[-1].decision_id if rows else None, outcome=outcome)
    db.add(row)
    try:
        db.flush()
    except IntegrityError as error:
        raise HarnessError("STALE_REVIEW_STATE", "another decision was recorded first") from error
    from .outbox import emit

    emit(db, "review.decided", project_id=project_id,
         payload={"task_id": task_id, "decision": decision, "object_type": object_type,
                  "actor_user_id": actor_user_id, "reason": reason[:500]})
    return row


def _is_gated_criterion(db: Session, plan_task_id: str, item_code: str) -> bool:
    from .models import AcceptanceCriterion

    task = db.get_one(PlanTask, plan_task_id)
    plan = db.get_one(ExecutionPlan, task.plan_id)
    criticality = db.scalar(select(AcceptanceCriterion.criticality).where(
        AcceptanceCriterion.requirement_version_id == plan.requirement_version_id,
        AcceptanceCriterion.criterion_code == item_code))
    return criticality in ("MANDATORY", "CRITICAL")


def usage_by_stage(db: Session, *, plan_task_id: str | None = None, task_id: str | None = None) -> list[dict]:
    """Actual vs estimated vs missing usage by stage/provider/class; missing is counted, never zero-filled."""
    query = select(ModelCall, TokenUsageSnapshot).outerjoin(TokenUsageSnapshot,
                                                            TokenUsageSnapshot.model_call_id == ModelCall.model_call_id)
    if plan_task_id:
        runs = select(AgentRun.agent_run_id).where(AgentRun.plan_task_id == plan_task_id)
        query = query.where(ModelCall.agent_run_id.in_(runs))
    elif task_id:
        query = query.where(ModelCall.task_id == task_id)
    buckets: dict = {}
    for call, usage in db.execute(query).all():
        key = (call.stage, call.provider_id, call.execution_class)
        b = buckets.setdefault(key, {"stage": key[0], "provider": key[1], "execution_class": key[2], "calls": 0,
                                     "failed_calls": 0, "actual_tokens": 0, "estimated_tokens": 0, "missing_usage_calls": 0})
        b["calls"] += 1
        b["failed_calls"] += call.status not in ("SUCCEEDED", "SUCCESS", "COMPLETED")
        if usage is None or usage.usage_status in ("MISSING", "UNKNOWN") or usage.total_tokens is None:
            b["missing_usage_calls"] += 1
            if usage is not None:
                b["estimated_tokens"] += (usage.estimated_input_tokens or 0) + (usage.estimated_output_tokens or 0)
        elif usage.usage_provenance.upper().startswith("ESTIMAT"):
            b["estimated_tokens"] += usage.total_tokens
        else:
            b["actual_tokens"] += usage.total_tokens
    return sorted(buckets.values(), key=lambda b: (b["stage"], b["provider"]))


def plan_task_review_packet(db: Session, task: PlanTask) -> dict:
    """What changed, why, evidence, mapping to actor/task/requirement/AC (or UNMAPPED), usage and decisions."""
    from .harness import latest_verification

    plan = db.get_one(ExecutionPlan, task.plan_id)
    current = plan_task_hash(db, task)
    changes = []
    if task.workspace_id:
        workspace = db.get_one(TaskWorkspace, task.workspace_id)
        from .harness import workspace_path

        project_root = Path(db.get_one(Project, plan.project_id).repository_path).resolve()
        source_root = workspace_path(workspace)
        agents = sorted(set(db.scalars(select(AgentRun.agent_id).where(AgentRun.plan_task_id == task.plan_task_id))))
        for change in workspace_changes(workspace):
            in_scope = any(change["path"] == p or change["path"].startswith(p.rstrip("/") + "/") for p in task.write_paths)
            info = describe_change(project_root / change["path"], source_root / change["path"], change["path"])
            changes.append({**change, **info, "category": classify_path(change["path"]),
                            "mapping": {"plan_task_id": task.plan_task_id, "agents": agents,
                                        "requirement_version_id": plan.requirement_version_id,
                                        "snapshot_id": plan.pre_snapshot_id,
                                        "acceptance_criteria": task.acceptance_criteria_ids or []}
                            if in_scope and task.acceptance_criteria_ids else "UNMAPPED"})
    decisions = decisions_for(db, "PLAN_TASK", task.plan_task_id)
    return {"object_type": "PLAN_TASK", "object_id": task.plan_task_id, "object_hash": current,
            "state": task.state, "review_status": review_status(db, "PLAN_TASK", task.plan_task_id, current),
            "sequence": len(decisions), "requirement_version_id": plan.requirement_version_id,
            "requirement_hash": plan.requirement_hash, "snapshot_id": plan.pre_snapshot_id,
            "snapshot_hash": plan.snapshot_hash, "verification": latest_verification(db, task),
            "changes": changes, "usage": usage_by_stage(db, plan_task_id=task.plan_task_id),
            "decisions": [decision_view(d) for d in decisions],
            "note": "Hashes prove byte identity, not correctness."}


def decision_view(d: ReviewDecision) -> dict:
    return {"decision_id": d.decision_id, "sequence_no": d.sequence_no, "decision": d.decision,
            "object_hash": d.object_hash, "item_code": d.item_code, "item_class": d.item_class, "reason": d.reason,
            "waiver_scope": d.waiver_scope,
            "waiver_expires_at": d.waiver_expires_at.isoformat() if d.waiver_expires_at else None,
            "assigned_reviewer_id": d.assigned_reviewer_id, "actor_user_id": d.actor_user_id,
            "actor_role": d.actor_role, "outcome": d.outcome, "created_at": d.created_at.isoformat()}
