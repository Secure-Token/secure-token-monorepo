"""Multi-agent runtime (child 09): agent runs, least-privilege preflight, handoffs, concurrency, recovery.

- Agent identity is issued server-side (agent_identity + agent_grant from child 02); a run binds one
  agent, one grant version, one role and one plan task. Agents never spawn agents.
- Before every model/tool call the grant, role, task scope, run state and lease are re-checked, so a
  revoked grant blocks the *next* call.
- At most ``plan.max_concurrency`` (<= 3) active agent runs per project.
- Handoffs are immutable, schema-validated artifacts carrying source refs and hashes, never transcripts;
  the receiver re-validates ACL/grant/role/hashes and stale ones become HANDOFF_STALE. Chains <= 3 hops.
- Timed-out runs are TIMED_OUT; reassignment creates attempt_no+1 linked to the prior run.
"""
from __future__ import annotations

import json
from datetime import timedelta

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from .agent_catalog import role_tools
from .context_service import read_artifact_bytes, sha256, store_artifact
from .harness import LEASE, HarnessError, baseline_problem, workspace_changes
from .harness_models import (
    ACTIVE_AGENT_RUN_STATES,
    AgentHandoff,
    AgentRun,
    ExecutionPlan,
    PlanTask,
    TaskWorkspace,
)
from .identity import IdentityError, authorize_agent_tool
from .identity_models import AgentGrant, AgentIdentity
from .models import ModelCall, TokenUsageSnapshot, utcnow

HANDOFF_SCHEMA_VERSION = "handoff-v1"
HANDOFF_TTL = timedelta(hours=24)
MAX_HANDOFF_HOPS = 3
MAX_HANDOFF_BYTES = 64 * 1024
HANDOFF_REQUIRED = ("status", "objective", "completed_steps", "decisions", "unresolved_questions", "evidence_refs",
                    "next_action", "risks")
HANDOFF_FORBIDDEN_KEYS = {"conversation", "transcript", "messages", "chat_history", "reasoning", "chain_of_thought"}
def _role_tools(role: str) -> frozenset[str]:
    """Least privilege per role (agent_catalog); grants may narrow further, never widen."""
    return role_tools(role)


def start_agent_run(db: Session, task: PlanTask, *, agent_id: str, grant_id: str, assigned_by_type: str,
                    assigned_by_id: str, prior_run: AgentRun | None = None) -> AgentRun:
    plan = db.get_one(ExecutionPlan, task.plan_id)
    agent = db.scalar(select(AgentIdentity).where(AgentIdentity.agent_id == agent_id,
                                                  AgentIdentity.project_id == task.project_id))
    grant = db.get(AgentGrant, grant_id)
    if agent is None or grant is None or grant.project_id != task.project_id or grant.agent_id != agent_id:
        raise HarnessError("NOT_FOUND", "agent or grant not found in this project", status=404)
    if agent.status != "ACTIVE" or grant.revoked_at is not None or grant.expires_at <= utcnow():
        raise HarnessError("AGENT_GRANT_INVALID", "agent inactive or grant revoked/expired", status=403)
    if agent.agent_type != task.role:
        raise HarnessError("ROLE_MISMATCH", f"task needs a {task.role}, agent is {agent.agent_type}", status=403)
    if grant.task_id is not None and grant.task_id != plan.task_id:
        raise HarnessError("AGENT_TASK_SCOPE", "grant is scoped to a different task", status=403)
    if task.owner_type == "AGENT" and task.owner_id != agent_id:
        raise HarnessError("NOT_TASK_OWNER", "task is assigned to a different agent", status=403)
    if task.state not in ("CLAIMED", "RUNNING"):
        raise HarnessError("INVALID_STATE", f"agent runs start on CLAIMED/RUNNING tasks (task is {task.state})")
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"agents:{task.project_id}"})
    active = db.scalar(select(func.count()).select_from(AgentRun).where(
        AgentRun.project_id == task.project_id, AgentRun.status.in_(ACTIVE_AGENT_RUN_STATES))) or 0
    if active >= plan.max_concurrency:
        raise HarnessError("AGENT_CONCURRENCY_CAP", f"project already has {active} active agent runs", status=429)
    now = utcnow()
    run = AgentRun(project_id=task.project_id, plan_id=task.plan_id, plan_task_id=task.plan_task_id, agent_id=agent_id,
                   grant_id=grant_id, grant_version=grant.grant_version, role=task.role, status="RUNNING",
                   attempt_no=(prior_run.attempt_no + 1) if prior_run else 1,
                   prior_agent_run_id=prior_run.agent_run_id if prior_run else None,
                   assigned_by_type=assigned_by_type, assigned_by_id=assigned_by_id, heartbeat_at=now,
                   lease_expires_at=now + LEASE)
    db.add(run)
    db.flush()
    return run


def preflight_agent(db: Session, agent_run_id: str, task: PlanTask, *, tool_name: str | None = None,
                    model_class: str | None = None) -> AgentRun:
    """Re-checked immediately before every agent tool or model call."""
    run = db.get(AgentRun, agent_run_id)
    db.refresh(run)
    if run is None or run.plan_task_id != task.plan_task_id:
        raise HarnessError("NOT_FOUND", "agent run not bound to this task", status=404)
    if run.status != "RUNNING":
        raise HarnessError("AGENT_RUN_NOT_RUNNING", f"agent run is {run.status}", status=403)
    if run.lease_expires_at is None or run.lease_expires_at <= utcnow():
        raise HarnessError("LEASE_LOST", "agent lease expired", status=409)
    plan = db.get_one(ExecutionPlan, task.plan_id)
    try:
        if tool_name is not None:
            if tool_name not in _role_tools(run.role):
                raise IdentityError(403, "ROLE_TOOL_NOT_ALLOWED")
            authorize_agent_tool(db, run.grant_id, task.project_id, plan.task_id, tool_name,
                                 expected_grant_version=run.grant_version)
            cap = db.get_one(AgentGrant, run.grant_id).max_tool_calls
            if cap is not None and run.tool_calls >= cap:
                raise IdentityError(403, "TOOL_CALL_CAP_REACHED")
            run.tool_calls += 1
        else:
            grant = db.get_one(AgentGrant, run.grant_id)
            agent = db.get_one(AgentIdentity, run.agent_id)
            if grant.revoked_at is not None or agent.status != "ACTIVE":
                raise IdentityError(403, "AGENT_GRANT_REVOKED")
            if grant.expires_at <= utcnow():
                raise IdentityError(403, "AGENT_GRANT_EXPIRED")
            if grant.grant_version != run.grant_version:
                raise IdentityError(403, "AGENT_GRANT_VERSION_CHANGED")
            if model_class and model_class not in (grant.model_classes or []):
                raise IdentityError(403, "MODEL_CLASS_NOT_GRANTED")
    except IdentityError as error:
        code = error.code
        if "REVOKED" in code or "EXPIRED" in code or "VERSION" in code:
            run.status, run.status_reason, run.ended_at = "REVOKED", code[:255], utcnow()
            db.commit()
        raise HarnessError("PERMISSION_DENIED", code, status=403) from error
    return run


def agent_gateway_preflight(db_factory, agent_run_id: str, plan_task_id: str):
    """A gateway preflight callable: fresh session, so revocation committed elsewhere is seen. The gateway passes
    the routed locality, so a grant without that model class refuses the call before it is made."""
    from .gateway import GatewayError

    def check(locality: str) -> None:
        with db_factory() as db:
            task = db.get_one(PlanTask, plan_task_id)
            if task.cancel_requested_at is not None:
                raise GatewayError("CANCELLED", "task cancellation requested")
            try:
                preflight_agent(db, agent_run_id, task, model_class=locality)
            except HarnessError as error:
                raise GatewayError("PERMISSION_DENIED", str(error)) from error
            run = db.get(AgentRun, agent_run_id)
            grant = db.get(AgentGrant, run.grant_id)
            calls = db.scalar(select(func.count()).select_from(ModelCall).where(ModelCall.agent_run_id == agent_run_id))
            if grant.max_calls is not None and calls >= grant.max_calls:
                raise GatewayError("BUDGET_EXCEEDED", "agent grant call cap reached")
    return check


def agent_heartbeat(db: Session, run: AgentRun) -> AgentRun:
    now = utcnow()
    db.refresh(run)
    if run.status != "RUNNING" or run.lease_expires_at is None or run.lease_expires_at <= now:
        raise HarnessError("LEASE_LOST", "agent lease lost", status=409)
    run.heartbeat_at, run.lease_expires_at = now, now + LEASE
    db.flush()
    return run


def end_agent_run(db: Session, run: AgentRun, status: str, reason: str | None = None) -> AgentRun:
    if status not in ("SUCCEEDED", "FAILED", "CANCELLED", "HANDOFF_PENDING", "WAITING"):
        raise HarnessError("INVALID_STATE", f"cannot end a run as {status}", status=422)
    if run.status not in ("RUNNING", "WAITING", "HANDOFF_PENDING"):
        raise HarnessError("INVALID_STATE", f"run is {run.status}")
    run.status, run.status_reason = status, (reason or "")[:255] or None
    if status in ("SUCCEEDED", "FAILED", "CANCELLED"):
        run.ended_at = utcnow()
    db.flush()
    return run


def time_out_expired_runs(db: Session) -> list[str]:
    expired = db.scalars(select(AgentRun).where(AgentRun.status.in_(("RUNNING", "WAITING")),
                                                AgentRun.lease_expires_at < utcnow())
                         .with_for_update(skip_locked=True)).all()
    for run in expired:
        run.status, run.status_reason, run.ended_at = "TIMED_OUT", "lease expired", utcnow()
    db.flush()
    return [r.agent_run_id for r in expired]


def reassign(db: Session, prior: AgentRun, *, agent_id: str, grant_id: str, assigned_by_type: str,
             assigned_by_id: str) -> AgentRun:
    if prior.status not in ("TIMED_OUT", "FAILED", "REVOKED", "CANCELLED"):
        raise HarnessError("INVALID_STATE", "only ended runs can be reassigned")
    task = db.get_one(PlanTask, prior.plan_task_id)
    run = start_agent_run(db, task, agent_id=agent_id, grant_id=grant_id, assigned_by_type=assigned_by_type,
                          assigned_by_id=assigned_by_id, prior_run=prior)
    return run


def revoke_run(db: Session, run: AgentRun, *, actor_id: str, reason: str) -> AgentRun:
    if run.status in ("SUCCEEDED", "FAILED", "REVOKED", "CANCELLED", "TIMED_OUT"):
        return run
    run.status, run.status_reason, run.ended_at = "REVOKED", f"{actor_id}: {reason}"[:255], utcnow()
    db.flush()
    return run


# ===================================================================== handoffs
def _validate_payload(payload: dict) -> None:
    missing = [k for k in HANDOFF_REQUIRED if k not in payload]
    if missing:
        raise HarnessError("HANDOFF_SCHEMA_INVALID", f"missing fields: {', '.join(missing)}", status=422)

    def walk(value):
        if isinstance(value, dict):
            for key, inner in value.items():
                if str(key).lower() in HANDOFF_FORBIDDEN_KEYS:
                    raise HarnessError("HANDOFF_TRANSCRIPT_FORBIDDEN", f"handoffs carry refs, not '{key}'", status=422)
                walk(inner)
        elif isinstance(value, list):
            for inner in value:
                walk(inner)

    walk(payload)
    if payload["status"] not in ("COMPLETED", "PARTIAL", "BLOCKED", "FAILED"):
        raise HarnessError("HANDOFF_SCHEMA_INVALID", "status must be COMPLETED/PARTIAL/BLOCKED/FAILED", status=422)
    for key in ("completed_steps", "decisions", "unresolved_questions", "evidence_refs", "risks"):
        if not isinstance(payload[key], list):
            raise HarnessError("HANDOFF_SCHEMA_INVALID", f"{key} must be a list", status=422)


def _run_tokens(db: Session, agent_run_id: str) -> dict:
    rows = db.execute(select(ModelCall.execution_class, func.sum(TokenUsageSnapshot.total_tokens), func.count())
                      .outerjoin(TokenUsageSnapshot, TokenUsageSnapshot.model_call_id == ModelCall.model_call_id)
                      .where(ModelCall.agent_run_id == agent_run_id).group_by(ModelCall.execution_class)).all()
    return {locality.lower(): {"tokens": int(total) if total is not None else None, "calls": calls}
            for locality, total, calls in rows}


def create_handoff(db: Session, sender: AgentRun, *, receiver_role: str, payload: dict,
                   idempotency_key: str, parent_handoff_id: str | None = None) -> AgentHandoff:
    existing = db.scalar(select(AgentHandoff).where(AgentHandoff.idempotency_key == idempotency_key))
    if existing is not None:
        if existing.sender_agent_run_id != sender.agent_run_id:
            raise HarnessError("IDEMPOTENCY_CONFLICT", "key used by another sender")
        return existing
    task = db.get_one(PlanTask, sender.plan_task_id)
    preflight_agent(db, sender.agent_run_id, task)
    _validate_payload(payload)
    hops = 1
    if parent_handoff_id:
        parent = db.get(AgentHandoff, parent_handoff_id)
        if parent is None or parent.plan_id != sender.plan_id:
            raise HarnessError("NOT_FOUND", "parent handoff not found", status=404)
        hops = parent.hop_count + 1
        if hops > MAX_HANDOFF_HOPS:
            raise HarnessError("HANDOFF_CHAIN_TOO_LONG", "handoff chains are limited to 3 hops; coordinator must replan")
    plan = db.get_one(ExecutionPlan, sender.plan_id)
    packet_hash = None
    if task.context_packet_id:
        from .context_models import ContextPacket
        packet_hash = db.get_one(ContextPacket, task.context_packet_id).packet_hash
    files = workspace_changes(db.get_one(TaskWorkspace, task.workspace_id)) if task.workspace_id else []
    body = {**payload, "schema_version": HANDOFF_SCHEMA_VERSION, "changed_files": files,
            "requirement_hash": plan.requirement_hash, "snapshot_hash": plan.snapshot_hash,
            "context_packet_id": task.context_packet_id, "packet_hash": packet_hash,
            "remaining_budget": {"central": task.central_token_budget - task.central_tokens_used,
                                 "local": task.local_token_budget - task.local_tokens_used,
                                 "model_calls": task.model_call_budget - task.model_calls_used},
            "tokens_used": _run_tokens(db, sender.agent_run_id)}
    data = json.dumps(body, sort_keys=True, default=str).encode()
    if len(data) > MAX_HANDOFF_BYTES:
        raise HarnessError("HANDOFF_TOO_LARGE", "handoffs carry compact refs (64 KiB max)", status=422)
    artifact = store_artifact(db, data=data, kind="HANDOFF", mime_type="application/json",
                              classification="TASK_RESTRICTED", actor_type="AGENT", actor_id=sender.agent_id,
                              project_id=sender.project_id, task_id=plan.task_id)
    handoff = AgentHandoff(schema_version=HANDOFF_SCHEMA_VERSION, project_id=sender.project_id, plan_id=sender.plan_id,
                           plan_task_id=sender.plan_task_id, sender_agent_run_id=sender.agent_run_id,
                           receiver_role=receiver_role, requirement_hash=plan.requirement_hash,
                           snapshot_hash=plan.snapshot_hash, context_packet_id=task.context_packet_id,
                           packet_hash=packet_hash, grant_version=sender.grant_version,
                           payload_artifact_id=artifact.artifact_id, payload_hash=artifact.sha256, hop_count=hops,
                           tokens_used=body["tokens_used"], idempotency_key=idempotency_key,
                           expires_at=utcnow() + HANDOFF_TTL)
    db.add(handoff)
    sender.status = "HANDOFF_PENDING"
    db.flush()
    return handoff


def accept_handoff(db: Session, handoff: AgentHandoff, receiver: AgentRun) -> dict:
    if handoff.status != "PENDING":
        raise HarnessError("HANDOFF_NOT_PENDING", f"handoff is {handoff.status}")
    if receiver.project_id != handoff.project_id or receiver.plan_id != handoff.plan_id:
        raise HarnessError("NOT_FOUND", "handoff not found", status=404)
    if receiver.role != handoff.receiver_role:
        return _reject(db, handoff, "REJECTED", "RECEIVER_ROLE_MISMATCH")
    if receiver.agent_run_id == handoff.sender_agent_run_id:
        return _reject(db, handoff, "REJECTED", "SELF_HANDOFF")
    preflight_agent(db, receiver.agent_run_id, db.get_one(PlanTask, receiver.plan_task_id))
    if handoff.expires_at <= utcnow():
        return _reject(db, handoff, "EXPIRED", "HANDOFF_EXPIRED")
    plan = db.get_one(ExecutionPlan, handoff.plan_id)
    problem = baseline_problem(db, plan)
    if problem or plan.requirement_hash != handoff.requirement_hash or plan.snapshot_hash != handoff.snapshot_hash:
        return _reject(db, handoff, "HANDOFF_STALE", problem or "SOURCE_HASH_CHANGED")
    data = read_artifact_bytes(db, handoff.payload_artifact_id, actor_type="AGENT", actor_id=receiver.agent_id,
                               purpose="handoff-accept", authorized=True)
    if sha256(data) != handoff.payload_hash:
        return _reject(db, handoff, "REJECTED", "PAYLOAD_HASH_MISMATCH")
    body = json.loads(data)
    if handoff.context_packet_id:
        from .context_models import ContextPacket
        packet = db.get(ContextPacket, handoff.context_packet_id)
        if packet is None or packet.packet_hash != handoff.packet_hash:
            return _reject(db, handoff, "HANDOFF_STALE", "PACKET_HASH_CHANGED")
    sender_task = db.get_one(PlanTask, handoff.plan_task_id)
    if sender_task.workspace_id:
        current = {c["path"]: c["after"] for c in workspace_changes(db.get_one(TaskWorkspace, sender_task.workspace_id))}
        recorded = {c["path"]: c["after"] for c in body.get("changed_files", [])}
        if current != recorded:
            return _reject(db, handoff, "HANDOFF_STALE", "CHANGED_FILES_DIFFER")
    handoff.status, handoff.receiver_agent_run_id, handoff.decided_at = "ACCEPTED", receiver.agent_run_id, utcnow()
    db.flush()
    return {"status": "ACCEPTED", "payload": body}


def _reject(db: Session, handoff: AgentHandoff, status: str, reason: str) -> dict:
    handoff.status, handoff.decision_reason, handoff.decided_at = status, reason, utcnow()
    db.flush()
    return {"status": status, "reason": reason}


def invalidate_stale_handoffs(db: Session, plan: ExecutionPlan) -> int:
    pending = db.scalars(select(AgentHandoff).where(AgentHandoff.plan_id == plan.plan_id,
                                                    AgentHandoff.status == "PENDING")).all()
    stale = 0
    problem = baseline_problem(db, plan)
    for handoff in pending:
        if problem or handoff.requirement_hash != plan.requirement_hash or handoff.snapshot_hash != plan.snapshot_hash:
            _reject(db, handoff, "HANDOFF_STALE", problem or "SOURCE_HASH_CHANGED")
            stale += 1
    return stale


def agent_metrics(db: Session, project_id: str) -> dict:
    """Central tokens and context-transfer overhead by role (child 09 acceptance)."""
    rows = db.execute(select(AgentRun.role, ModelCall.execution_class, func.sum(TokenUsageSnapshot.total_tokens),
                             func.count(ModelCall.model_call_id))
                      .join(ModelCall, ModelCall.agent_run_id == AgentRun.agent_run_id)
                      .outerjoin(TokenUsageSnapshot, TokenUsageSnapshot.model_call_id == ModelCall.model_call_id)
                      .where(AgentRun.project_id == project_id)
                      .group_by(AgentRun.role, ModelCall.execution_class)).all()
    by_role: dict[str, dict] = {}
    for role, locality, total, calls in rows:
        entry = by_role.setdefault(role, {"central_tokens": 0, "local_tokens": 0, "calls": 0})
        entry[f"{locality.lower()}_tokens"] += int(total or 0)
        entry["calls"] += calls
    handoffs = db.scalars(select(AgentHandoff).where(AgentHandoff.project_id == project_id)).all()
    from .context_models import ArtifactRegistry
    transfer = sum(db.get_one(ArtifactRegistry, h.payload_artifact_id).byte_size for h in handoffs)
    runs = db.execute(select(AgentRun.status, func.count()).where(AgentRun.project_id == project_id)
                      .group_by(AgentRun.status)).all()
    return {"by_role": by_role, "handoffs": len(handoffs),
            "handoff_status": {s: sum(h.status == s for h in handoffs) for s in {h.status for h in handoffs}},
            "context_transfer_bytes": transfer, "context_transfer_tokens_estimate": transfer // 4,
            "runs_by_status": dict(runs)}
