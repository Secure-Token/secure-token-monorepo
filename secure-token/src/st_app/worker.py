"""Harness worker (child 08 §scheduler/worker): ``python -m src.st_app.worker --worker-id w1 [--once]``.

Each cycle: recover expired leases -> claim one READY task (SKIP LOCKED) -> execute -> verify.
Executors:
- Deterministic (no model call): TEST tasks and any task whose only work is its verification command.
- Agent loop: an AGENT-owned task gets an agent_run; the agent asks the metered gateway for a bounded
  JSON action list (registered tools only), the harness applies it through run_tool (grant, path, lock,
  fence and budget re-checked per call), then runs the deterministic verification command.
Model output never decides success: verification evidence and an independent review do.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import threading
import time
from contextlib import contextmanager

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from . import core_llm, lean
from .agent_catalog import active_grant
from .agents import (
    accept_handoff,
    agent_gateway_preflight,
    agent_heartbeat,
    create_handoff,
    end_agent_run,
    start_agent_run,
)
from .context_service import ContextError, PacketRequest, build_context_packet
from .database import SessionLocal
from .evaluation import redact
from .gateway import BudgetExceeded, CallRequest, GatewayError
from .harness import (
    Cancelled,
    HarnessError,
    TaskBudget,
    acquire_lock,
    checkpoint,
    claim_next,
    exhaust_budget,
    finish_cancel,
    heartbeat,
    record_event,
    record_verification,
    recover_expired_leases,
    run_tool,
    submit_for_verification,
    transition,
)
from .harness_models import (
    AgentHandoff,
    AgentRun,
    ExecutionPlan,
    PlanTask,
    PlanTaskDependency,
)
from .tool_names import MUTATING_TOOLS
from .tools import ARGUMENT_TYPES, ToolError
from .usage import estimate_tokens

log = logging.getLogger("st.worker")

MAX_AGENT_STEPS = 6
HEARTBEAT_SECONDS = 20.0
EXCERPT_CHARS = 3000
ACTION_SCHEMA = {"type": "object", "required": ["actions", "summary", "done"],
                 "properties": {"actions": {"type": "array", "maxItems": 10, "items": {
                     "type": "object", "required": ["tool", "arguments"],
                     "properties": {"tool": {"type": "string"}, "arguments": {"type": "object"}}}},
                     "summary": {"type": "string", "maxLength": 2000}, "done": {"type": "boolean"}}}


def _valid_actions(text_: str) -> bool:
    try:
        data = json.loads(text_)
    except ValueError:
        return False
    return isinstance(data, dict) and isinstance(data.get("actions"), list) and isinstance(data.get("done"), bool) \
        and all(isinstance(a, dict) and isinstance(a.get("tool"), str) and isinstance(a.get("arguments"), dict)
                for a in data["actions"][:10])


def verify(db, task: PlanTask, worker_id: str, agent_run_id: str | None = None, prior: dict | None = None) -> PlanTask:
    """Run the step's verification command and record the evidence. `prior` is a passing run of the same command
    made after the step's last change (lean in-loop check): it is the evidence, so the tests do not run twice."""
    command = task.verification or {}
    if not command.get("command"):
        return record_verification(db, task, worker_id=worker_id, passed=True,
                                   evidence={"method": "NONE_REQUIRED", "task_type": task.task_type})
    tool = "run_tests"
    if tool not in task.allowed_tools:
        task.allowed_tools = [*task.allowed_tools, tool]  # verification is coordinator-run, not agent-chosen
        db.flush()
    if prior is not None:
        result = prior
    else:
        executable, *arguments = str(command["command"]).split()
        result = run_tool(db, task, worker_id=worker_id, tool_name=tool,
                          arguments={"executable": executable,
                                     "arguments": arguments + list(command.get("arguments", [])),
                                     "timeout_seconds": int(command.get("timeout_seconds", 300))})
    db.refresh(task)
    exit_code = result["output"].get("exit_code")
    evidence = {"method": "COMMAND", "command": command["command"], "exit_code": exit_code,
                "operation_id": result["operation_id"], "output_hash": result["audit"]["output_hash"],
                "isolation": result["audit"]["isolation_level"]}
    return record_verification(db, task, worker_id=worker_id, passed=result["status"] == "SUCCESS" and exit_code == 0,
                               evidence=evidence)


def _agent_loop(db, task: PlanTask, worker_id: str) -> None:
    plan = db.get(ExecutionPlan, task.plan_id)
    grant = active_grant(db, agent_id=task.owner_id, project_id=task.project_id, task_id=plan.task_id)
    if grant is None:
        transition(db, task, "BLOCKED", actor_type="WORKER", actor_id=worker_id, reason="no active grant for agent",
                   blocker_type="AGENT_GRANT_MISSING", blocker_next_actor="PROJECT_OWNER")
        return
    run = start_agent_run(db, task, agent_id=task.owner_id, grant_id=grant.grant_id, assigned_by_type="SYSTEM",
                          assigned_by_id=worker_id)
    try:
        packet = build_context_packet(db, PacketRequest(task_id=plan.task_id, actor_type="AGENT", actor_id=task.owner_id,
                                                        stage="IMPLEMENTATION", query=task.objective,
                                                        explicit_paths=list(task.write_paths), locality="LOCAL",
                                                        model_context_window=32768))
    except ContextError as error:
        packet = {"status": "BLOCKED", "blocked_reason": error.code}
    if packet["status"] == "BLOCKED":
        end_agent_run(db, run, "FAILED", packet["blocked_reason"])
        transition(db, task, "BLOCKED", actor_type="WORKER", actor_id=worker_id, reason=packet["blocked_reason"],
                   blocker_type=packet["blocked_reason"][:40], blocker_next_actor="PROJECT_OWNER")
        return
    task.context_packet_id = packet["context_packet_id"]
    for path in task.write_paths:
        acquire_lock(db, task, path)
    db.commit()
    observations: list[dict] = []
    summaries: list[str] = []
    excerpts: list[str] = []  # prompt-only working memory, never persisted
    findings = _receive_handoffs(db, task, run)
    pin, excluded = attempt_model(task)
    recorded = False
    persona = agent_persona(db, task)
    # Lean: after any step that changed files, run the step's own check at once. A pass ends the loop (no extra
    # "run the tests" and "I'm done" turns); a fail is shown to the agent instead of ending the attempt.
    lean_mode = lean.enabled()
    checkable = lean_mode and bool((task.verification or {}).get("command"))
    verified: dict | None = None  # a passing in-loop check with no change after it
    for step in range(MAX_AGENT_STEPS):
        checkpoint(db, task, worker_id)
        db.commit()  # lease/heartbeat durable and row locks released before the external model call
        latest = "\n".join(excerpts[-3:]) or "none"
        history = (", ".join(f"{o['tool']}:{o.get('status') or o.get('refused')}" for o in observations[-10:]) or "none"
                   if lean_mode else json.dumps(observations[-6:]))  # hashes mean nothing to the model
        prompt = (f"{persona}{packet['text']}\n\n# Task\n{task.objective}\n"
                  f"Allowed tools and their arguments:\n{_tool_signatures(task.allowed_tools)}\n"
                  f"Write paths: {', '.join(task.write_paths) or 'none (read-only)'}\n"
                  "Shared memory: use recall/find_symbol/index_search before reading whole files, and remember "
                  "facts or decisions the next agent will need (no secrets, no file contents).\n"
                  f"Findings handed off by prerequisite tasks: {json.dumps(findings) if findings else 'none'}\n"
                  f"Previous tool results: {history}\n"
                  f"Latest tool output (redacted, truncated):\n{latest}\n"
                  "Reply with JSON {\"actions\": [{\"tool\": str, \"arguments\": {}}], \"summary\": str, \"done\": bool}.")
        # Where this step's prompt tokens go (estimates), so the benchmark and the audit show which layer costs what.
        layers = {"persona": estimate_tokens(persona), "packet": estimate_tokens(packet["text"]),
                  "task_and_tools": estimate_tokens(task.objective + _tool_signatures(task.allowed_tools)),
                  "handoffs": estimate_tokens(json.dumps(findings)) if findings else 0,
                  "history": estimate_tokens(history), "latest_output": estimate_tokens(latest),
                  "total": estimate_tokens(prompt)}
        with _keep_alive(task.plan_task_id, run.agent_run_id, worker_id):
            result = core_llm.GATEWAY.call(CallRequest(
                project_id=task.project_id, task_id=plan.task_id, agent_run_id=run.agent_run_id, stage="IMPLEMENTATION",
                task_class="CODE", call_role=task.role, prompt=prompt, context_packet_id=packet["context_packet_id"],
                prompt_template_version="agent-loop-v1", response_schema=ACTION_SCHEMA, validator=_valid_actions,
                max_output_tokens=2048, idempotency_key=f"{task.idempotency_key}:a{task.attempt_no}:s{step}",
                # operator pin (e.g. a local qwen3:4b); routing records PINNED_BY_CONFIG, grants and budgets still apply
                pinned_model_key=pin, excluded_model_keys=excluded,
                timeout_seconds=float(os.getenv("ST_AGENT_TIMEOUT_SECONDS", "600")),
                preflight=[agent_gateway_preflight(SessionLocal, run.agent_run_id, task.plan_task_id)],
                cancel_check=_stop_requested(task.plan_task_id),
                budget=TaskBudget(SessionLocal, task.plan_task_id, "IMPLEMENTATION")))
        db.refresh(task)
        if not recorded:  # one entry per attempt: the retry policy reads which models were already tried
            task.attempt_model_keys = [*(task.attempt_model_keys or []), result.model_key]
            recorded = True
        decision = json.loads(result.text)
        locks = {lock.resource_key: lock.fencing_token for lock in _locks(db, task)}
        steps_shown: list[dict] = []  # readable trace for the live feed: tool + target + one redacted result line
        step_start = len(observations)
        for action in decision["actions"][:10]:
            before = len(observations)
            path = action["arguments"].get("path", "")
            try:
                out = run_tool(db, task, worker_id=worker_id, tool_name=action["tool"], arguments=action["arguments"],
                               agent_run_id=run.agent_run_id, fencing_token=locks.get(path))
                observations.append({"tool": action["tool"], "status": out["status"],
                                     "output_hash": out["audit"]["output_hash"]})
                excerpts.append(_excerpt(action["tool"], out["output"]))
            except ToolError as error:  # malformed arguments from the model: reported back so it can correct itself
                observations.append({"tool": action["tool"], "refused": "INVALID_TOOL_ARGUMENTS"})
                excerpts.append(f"[{action['tool']}] rejected: {_argument_problem(error)}")
            except HarnessError as error:  # refused actions are evidence, never silently retried
                observations.append({"tool": action["tool"], "refused": error.code})
                if error.code in ("PERMISSION_DENIED", "LEASE_LOST", "CANCELLED"):
                    raise
            finally:
                observed = observations[before] if len(observations) > before else {"refused": "ERROR"}
                steps_shown.append({"tool": action["tool"], "target": _target(action.get("arguments") or {}),
                                    "status": observed.get("status") or observed.get("refused"),
                                    "result": redact(excerpts[-1] if excerpts and "refused" not in observed
                                                     else observed.get("refused", ""))[:300]})
        record_event(db, task, "AGENT_STEP", actor_type="AGENT", actor_id=run.agent_run_id,
                     reason=decision.get("summary", "")[:255],
                     evidence={"step": step, "observations": observations[-10:], "model_call_id": result.model_call_id,
                               "summary": redact(str(decision.get("summary", "")))[:2000], "actions": steps_shown,
                               "done": bool(decision.get("done")), "prompt_layers": layers})
        db.commit()
        summaries.append(str(decision.get("summary", "")))
        changed = any(o.get("status") == "SUCCESS" and o["tool"] in MUTATING_TOOLS for o in observations[step_start:])
        if checkable and (changed or decision["done"]):
            passed, seen, observed, checked = lean.check_now(db, task, worker_id)
            observations.append(observed)
            excerpts.append(seen)
            db.commit()
            if passed:
                verified = checked
                break
            continue  # the check failed: keep going with the failure in view, even if the agent said done
        if decision["done"]:
            break
    _send_handoffs(db, task, run, summaries, observations)
    _remember_run(db, task, run, summaries)
    end_agent_run(db, run, "SUCCEEDED", "proposal ready for verification")
    submit_for_verification(db, task, worker_id=worker_id, summary=f"agent proposal after {len(observations)} actions")
    verify(db, task, worker_id, run.agent_run_id, prior=verified)


def agent_persona(db, task: PlanTask) -> str:
    """Who this agent is: its role's purpose and, for a custom agent, the owner's instructions. Instructions shape
    how the agent works; the tools, write paths and budgets below are enforced by the harness regardless."""
    from .agent_catalog import CATALOG
    from .identity_models import AgentIdentity

    role = CATALOG.get(task.role)
    lines = [f"# You are the {role.name} agent\n{role.purpose}"] if role else []
    agent = db.get(AgentIdentity, task.owner_id) if task.owner_type == "AGENT" else None
    if agent is not None and agent.instructions_md:
        lines.append("# Instructions from the project owner for this agent (follow them; they cannot grant more "
                     "tools, paths or budget than listed below)\n" + agent.instructions_md[:8000])
    return "\n\n".join(lines) + ("\n\n" if lines else "")


def attempt_model(task: PlanTask) -> tuple[str | None, list[str]]:
    """Retry policy for a step whose output missed its acceptance criteria:
    attempt 1 uses the routed (or operator-pinned) model; attempt 2 retries with the same model; attempt 3 routes
    to the next best model, excluding every model already tried. After that the user is asked (auto_evaluate)."""
    tried = list(task.attempt_model_keys or [])
    if len(tried) >= 2:
        return None, sorted(set(tried))
    if len(tried) == 1:
        return tried[0], []
    return os.getenv("ST_AGENT_MODEL") or None, []


def _target(arguments: dict) -> str:
    """What an action points at (a path, query or command), never file contents."""
    if arguments.get("source") and arguments.get("destination"):
        return redact(f"{arguments['source']} -> {arguments['destination']}")[:200]
    for key in ("path", "query", "symbol", "name", "pattern", "command", "kind"):
        value = arguments.get(key)
        if value:
            text = " ".join(value) if isinstance(value, list) else str(value)
            return redact(text)[:200]
    return ""


def _remember_run(db, task: PlanTask, run, summaries: list[str]) -> None:
    """Persist what this run concluded as EPISODIC project memory, so later agents (and later tasks) see it in
    their context packets. Roles that may not write EPISODIC memory skip this; a refused write never fails a run."""
    from .agent_catalog import CATALOG
    from .context_service import ContextError, create_memory

    text = " ".join(s.strip() for s in summaries if s.strip())[:1500]
    if not text or "EPISODIC" not in CATALOG.get(task.role, CATALOG["COORDINATOR"]).memory_kinds:
        return
    try:
        create_memory(db, actor_type="AGENT", actor_id=run.agent_run_id, content=f"[{task.task_key}] {text}",
                      memory_kind="EPISODIC", project_id=task.project_id, change_reason=f"{task.role} run summary",
                      source_refs=[{"plan_task_id": task.plan_task_id, "agent_run_id": run.agent_run_id}])
    except ContextError:
        return


def _tool_signatures(tools: list[str]) -> str:
    """`tool(arg: type, ...)` lines from the real argument models, so the model sees the exact contract."""
    lines = []
    for name in tools:
        model = ARGUMENT_TYPES.get(name)
        if model is None:
            continue
        fields = ", ".join(f"{field}{'' if info.is_required() else '?'}: "
                           f"{getattr(info.annotation, '__name__', info.annotation)}"
                           for field, info in model.model_fields.items())
        lines.append(f"- {name}({fields})")
    return "\n".join(lines)


def _argument_problem(error: ToolError) -> str:
    """Field names and error kinds only: never echo argument values (they may hold file content)."""
    cause = error.__cause__
    if isinstance(cause, ValidationError):
        return "; ".join(f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['type']}" for e in cause.errors())[:400]
    return "invalid arguments"


def _stop_requested(plan_task_id: str, every: float = 1.0):
    """Polled by the gateway during a model call: has the user pressed Stop? Reads the flag at most once a second."""
    state = {"at": 0.0, "stop": False}

    def check() -> bool:
        now = time.monotonic()
        if not state["stop"] and now - state["at"] >= every:
            state["at"] = now
            with SessionLocal() as db:
                state["stop"] = db.scalar(select(PlanTask.cancel_requested_at)
                                          .where(PlanTask.plan_task_id == plan_task_id)) is not None
        return bool(state["stop"])

    return check


@contextmanager
def _keep_alive(plan_task_id: str, agent_run_id: str, worker_id: str, every: float | None = None,
                max_seconds: float | None = None):
    """Renew the task and agent-run leases while a slow external model call is in flight (a local model can take
    minutes; leases are 60 s). Renewal is fenced: it only extends a lease this worker still holds and that has not
    expired, so it never resurrects a task that was cancelled, recovered or reassigned. If renewal fails, it stops and
    the next preflight refuses the call."""
    interval = every or HEARTBEAT_SECONDS
    limit = max_seconds if max_seconds is not None else float(os.getenv("ST_MAX_CALL_SECONDS", "900"))
    deadline = time.monotonic() + limit
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(interval):
            if time.monotonic() >= deadline:
                # A call that never returns must not hold its task forever: stop renewing so the lease expires
                # and recovery hands the task to another worker.
                log.warning("lease renewal stopped for %s after %.0f s without the call returning",
                            plan_task_id, limit)
                return
            try:
                with SessionLocal() as session:
                    heartbeat(session, session.get_one(PlanTask, plan_task_id), worker_id)
                    agent_heartbeat(session, session.get_one(AgentRun, agent_run_id))
                    session.commit()
            except HarnessError:
                return
            except SQLAlchemyError:  # a transient database error: try again at the next beat, do not die
                log.warning("lease renewal for %s failed; retrying", plan_task_id, exc_info=True)

    thread = threading.Thread(target=beat, name=f"lease-{plan_task_id[:8]}", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=interval)


def _excerpt(tool: str, output: dict, limit: int = EXCERPT_CHARS) -> str:
    """What the agent sees of a tool result on its next step: secret lines redacted, size-bounded. Persisted audit
    keeps hashes only (child 09); this text lives only in the next prompt."""
    if isinstance(output.get("content"), str):
        text_ = output["content"]
    elif "stdout" in output:
        text_ = f"exit_code={output.get('exit_code')}\n{output.get('stdout', '')}\n{output.get('stderr', '')}"
    else:
        text_ = json.dumps(output, default=str)
    body = redact(text_)
    return f"[{tool}] " + (body if len(body) <= limit else body[:limit] + "\n[TRUNCATED]")


def _receive_handoffs(db, task: PlanTask, run) -> list[str]:
    """Accept pending handoffs addressed to this task's role from the tasks it depends on (hash-checked by
    accept_handoff); returns compact findings for the prompt. A stale or mismatched handoff is rejected, not used."""
    upstream = db.scalars(select(PlanTaskDependency.depends_on_plan_task_id)
                          .where(PlanTaskDependency.plan_task_id == task.plan_task_id)).all()
    if not upstream:
        return []
    findings: list[str] = []
    pending = db.scalars(select(AgentHandoff).where(AgentHandoff.plan_task_id.in_(upstream),
                                                    AgentHandoff.receiver_role == task.role,
                                                    AgentHandoff.status == "PENDING")
                         .order_by(AgentHandoff.created_at)).all()
    for handoff in pending:
        outcome = accept_handoff(db, handoff, run)
        if outcome["status"] == "ACCEPTED":
            body = outcome["payload"]
            findings.append(json.dumps({"from": handoff.plan_task_id, "completed_steps": body["completed_steps"][-6:],
                                        "next_action": body["next_action"], "risks": body["risks"]})[:4000])
    return findings


def _send_handoffs(db, task: PlanTask, run, summaries: list[str], observations: list[dict]) -> None:
    """Hand findings to every dependent task's role: compact refs and summaries only, never a transcript."""
    dependents = db.scalars(select(PlanTask).join(PlanTaskDependency, PlanTaskDependency.plan_task_id ==
                                                  PlanTask.plan_task_id)
                            .where(PlanTaskDependency.depends_on_plan_task_id == task.plan_task_id)).all()
    for dependent in dependents:
        payload = {"status": "COMPLETED", "objective": task.objective[:500],
                   "completed_steps": [s[:300] for s in summaries[-8:]], "decisions": [], "unresolved_questions": [],
                   "evidence_refs": [o["output_hash"] for o in observations if o.get("output_hash")][-20:],
                   "next_action": dependent.title[:200], "risks": []}
        try:
            create_handoff(db, run, receiver_role=dependent.role, payload=payload,
                           idempotency_key=f"{task.plan_task_id}:a{task.attempt_no}:to:{dependent.plan_task_id}")
        except HarnessError as error:  # handoff failure is evidence on the task, not a silent success
            record_event(db, task, "HANDOFF_FAILED", actor_type="AGENT", actor_id=run.agent_run_id,
                         reason=error.code, evidence={"dependent": dependent.plan_task_id})


def _locks(db, task):
    from .harness_models import ResourceLock
    return db.scalars(select(ResourceLock).where(ResourceLock.owner_plan_task_id == task.plan_task_id,
                                                 ResourceLock.released_at.is_(None))).all()


def _close_open_runs(db, task: PlanTask, status: str, reason: str) -> None:
    """After a failed step, end the agent runs it left open. The rollback undoes only uncommitted work; a run
    committed before the model call stayed RUNNING and held one of the project's agent slots until its lease
    expired, so retries (and other tasks) hit AGENT_CONCURRENCY_CAP instead of seeing the real error."""
    open_runs = db.scalars(select(AgentRun).where(AgentRun.plan_task_id == task.plan_task_id,
                                                  AgentRun.status.in_(("RUNNING", "WAITING")))).all()
    for run in open_runs:
        end_agent_run(db, run, status, reason[:255])


def execute(db, task: PlanTask, worker_id: str) -> PlanTask:
    transition(db, task, "RUNNING", actor_type="WORKER", actor_id=worker_id, reason="executing")
    db.commit()
    try:
        if task.owner_type == "AGENT":
            mode = lean.mode_for(task)
            if mode:
                lean.run(db, task, worker_id, mode)
            else:
                _agent_loop(db, task, worker_id)
        else:
            if task.task_type not in ("TEST",) and not task.verification.get("command"):
                # human-owned work: the worker parks it for the human owner instead of pretending to do it
                transition(db, task, "WAITING_INPUT", actor_type="WORKER", actor_id=worker_id,
                           reason="human-owned task awaits its owner")
            else:
                submit_for_verification(db, task, worker_id=worker_id, summary="deterministic verification")
                verify(db, task, worker_id)
    except Cancelled:
        db.rollback()
        db.refresh(task)
        _close_open_runs(db, task, "CANCELLED", "stopped")
        finish_cancel(db, task, worker_id, {"state_at_checkpoint": task.state})
    except BudgetExceeded as error:
        db.rollback()
        db.refresh(task)
        _close_open_runs(db, task, "FAILED", f"BUDGET_EXHAUSTED: {error}")
        if task.state in ("RUNNING", "VERIFYING"):
            exhaust_budget(db, task, worker_id, str(error))
    except (GatewayError, HarnessError) as error:
        db.rollback()
        db.refresh(task)
        code = getattr(error, "error_class", None) or getattr(error, "code", "WORKER_ERROR")
        _close_open_runs(db, task, "FAILED", f"{code}: {error}")
        if code == "CANCELLED" and task.cancel_requested_at is not None and task.state in ("RUNNING", "VERIFYING"):
            finish_cancel(db, task, worker_id, {"state_at_checkpoint": task.state, "stopped_mid_call": True})
            db.commit()
            return task
        if task.state in ("RUNNING", "VERIFYING"):
            if code in ("PERMISSION_DENIED", "HUMAN_REQUIRED") or str(code).startswith("STALE_BASELINE"):
                transition(db, task, "BLOCKED", actor_type="WORKER", actor_id=worker_id, reason=str(error)[:255],
                           blocker_type=str(code)[:40], blocker_next_actor="PROJECT_OWNER")
            elif task.attempt_no <= task.retry_cap:
                transition(db, task, "RETRY_WAIT", actor_type="WORKER", actor_id=worker_id, reason=str(error)[:255],
                           failure_code=str(code)[:48])
            else:
                transition(db, task, "FAILED", actor_type="WORKER", actor_id=worker_id, reason=str(error)[:255],
                           failure_code=str(code)[:48])
    db.commit()
    db.refresh(task)
    if task.state == "REVIEW_REQUIRED":
        auto_evaluate(db, task, worker_id)
    return task


def auto_evaluate(db, task: PlanTask, worker_id: str) -> None:
    """Deterministic evaluation right after verification; a FAIL is diagnosed and, when policy allows, a
    bounded correction is scheduled (no human needed only for non-sensitive, evidence-supported causes)."""
    from .quality import close_correction, evaluate_plan_task, propose_correction
    from .quality_models import FailureEvent

    evaluation = evaluate_plan_task(db, task, actor_type="WORKER", actor_id=worker_id)
    close_correction(db, task, evaluation)
    if evaluation.overall_status == "FAIL":
        failure = db.scalar(select(FailureEvent).where(FailureEvent.evaluation_id == evaluation.evaluation_id))
        if failure is not None:
            outcome = propose_correction(db, failure, proposed_fix="Address failing criteria: "
                                         + ", ".join(failure.evidence.get("failed_criteria", [])))
            # Evaluation is internal: the user hears about it only when the retries are used up or a person
            # has to decide, and then in the task's own thread, with what is needed from them.
            stopped = isinstance(outcome, FailureEvent) or getattr(outcome, "requires_human_approval", False)
            if stopped or len(task.attempt_model_keys or []) >= 3:
                _ask_user_after_failures(db, task, failure)
    db.commit()


def _ask_user_after_failures(db, task: PlanTask, failure) -> None:
    from .models import Task
    from .threads import append as thread_append
    from .threads import task_thread

    plan = db.get(ExecutionPlan, task.plan_id)
    parent = db.get(Task, plan.task_id) if plan is not None else None
    if parent is None:
        return
    tried = list(dict.fromkeys(task.attempt_model_keys or []))
    criteria = ", ".join(failure.evidence.get("failed_criteria", [])) or "the acceptance criteria"
    text = (f"I could not finish **{task.title}**: after {len(task.attempt_model_keys or [])} attempt(s) "
            f"({'same model, then a different one' if len(tried) > 1 else 'with the same model'}) the result still "
            f"misses {criteria}.\n\nTo continue I need more from you: which behaviour is expected for {criteria}, "
            "and any example input and output. Reply here and I'll try again with that.")
    thread_append(db, task_thread(db, parent), "assistant", text, task_id=parent.task_id,
                  meta={"kind": "needs_user", "plan_task_id": task.plan_task_id})


def run_once(worker_id: str, project_id: str | None = None) -> dict:
    with SessionLocal() as db:
        recovered = recover_expired_leases(db, actor_id=worker_id)
        retry = db.scalars(select(PlanTask).where(PlanTask.state == "RETRY_WAIT")).all()
        from .harness import retry_from_wait
        for waiting in retry:
            retry_from_wait(db, waiting, actor_id=worker_id)
        db.commit()
        task = claim_next(db, worker_id, project_id=project_id)
        db.commit()
        if task is None:
            return {"claimed": None, "recovered": recovered}
        execute(db, task, worker_id)
        return {"claimed": task.plan_task_id, "state": task.state, "recovered": recovered}


def dispatch_events() -> dict:
    """Deliver due outbox events (notifications). A failure here never stops the worker from running tasks."""
    from .outbox import dispatch_once

    try:
        with SessionLocal() as db:
            return dispatch_once(db)
    except SQLAlchemyError:
        log.warning("outbox dispatch failed; will retry next cycle", exc_info=True)
        return {"dispatched": 0, "failed": 0, "dead": 0}


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="Secure Token harness worker")
    parser.add_argument("--worker-id", required=True)
    parser.add_argument("--project-id")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--idle-seconds", type=float, default=5.0)
    args = parser.parse_args(argv)
    while True:
        dispatch_events()
        result = run_once(args.worker_id, args.project_id)
        print(json.dumps(result))
        if args.once:
            return
        if result["claimed"] is None:
            time.sleep(args.idle_seconds)


if __name__ == "__main__":
    main()
