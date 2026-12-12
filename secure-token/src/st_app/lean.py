"""Token-lean execution: spend model tokens only where a model adds something.

Measured on the benchmark, most of a plan's tokens went to steps whose work is deterministic. Here:

* VERIFY (TEST steps): running the verification command needs no model. The step runs it, records the evidence and
  hands it on. Zero tokens.
* DISCOVER (DISCOVERY steps): the planner has already localized the files to change. Reproducing the defect is
  running the test command; the failing tests and their assertion messages are the findings. Those, the files to
  change and (for new work) the repository layout go to the next agent as a structured handoff. Zero tokens.
* REVIEW (REVIEW steps): one compact call with the merged diffs and the acceptance criteria, in place of a tool loop
  that re-sent the full context packet every step.

Every step still gets an agent run, the same grant check, audit events, handoffs and verification as an agent loop;
the model call (REVIEW) still goes through the gateway with the agent's preflight and budget. Set
ST_LEAN_EXECUTION=false to run every step as a full agent loop (the A/B switch used by the benchmark).
"""
from __future__ import annotations

import json
import os
import re

from sqlalchemy import select

from .harness_models import ExecutionPlan, MergeRecord, PlanTask, PlanTaskDependency

FAILURE_LINE = re.compile(r"^(FAIL|ERROR): (\S+) \(([\w.]+)\)")
TRACE_FILE = re.compile(r'File "([^"]+)", line (\d+)')
ASSERTION = re.compile(r"^(?!(?:FAIL|ERROR|FAILED|OK)\b)(?:[A-Za-z_]\w*\.)*[A-Z]\w*: .+$")  # an exception message line
STEP_CHARS = 300  # one handoff line (agents.create_handoff keeps steps short)
REVIEW_DIFF_CHARS = 6000
REVIEW_SCHEMA = {"type": "object", "required": ["summary", "approve"],
                 "properties": {"summary": {"type": "string", "maxLength": 1500}, "approve": {"type": "boolean"},
                                "unmapped_changes": {"type": "array", "items": {"type": "string"}},
                                "criteria_without_evidence": {"type": "array", "items": {"type": "string"}},
                                "concerns": {"type": "array", "items": {"type": "string"}}}}


def enabled() -> bool:
    return os.getenv("ST_LEAN_EXECUTION", "true").strip().lower() not in ("0", "false", "no", "off")


def mode_for(task: PlanTask) -> str | None:
    """The lean executor for this step, or None for a full agent loop."""
    if not enabled() or task.owner_type != "AGENT":
        return None
    return {"TEST": "VERIFY", "DISCOVERY": "DISCOVER", "REVIEW": "REVIEW"}.get(task.task_type)


def summarize_test_output(output: str, limit: int = 1200) -> dict:
    """Failing test ids, assertion lines and project frames from unittest/pytest output; never the whole log."""
    lines = output.splitlines()
    failing = []
    for line in lines:
        match = FAILURE_LINE.match(line)
        if match:
            name, where = match.group(2), match.group(3)  # 3.11+ prints the full id in the parentheses
            failing.append(where if where.endswith("." + name) else f"{where}.{name}")
        elif line.startswith(("FAILED ", "ERROR ")) and "::" in line:  # pytest short summary
            failing.append(line.split(" ", 1)[1].split(" - ")[0])
    assertions = list(dict.fromkeys(m.group(0).strip()[:200] for line in lines if (m := ASSERTION.match(line))))
    frames = []
    for path, number in TRACE_FILE.findall(output):
        posix = path.replace("\\", "/")
        if "site-packages" in posix or "/lib/python" in posix.lower() or "/unittest/" in posix:
            continue
        frames.append(f"{'/'.join(posix.split('/')[-2:])}:{number}")
    frames = list(dict.fromkeys(frames))
    tail = "\n".join(lines[-12:])
    return {"failing": list(dict.fromkeys(failing))[:12], "assertions": assertions[:8], "frames": frames[:10],
            "tail": tail[-limit:]}


def _chunks(text: str, size: int = STEP_CHARS) -> list[str]:
    return [text[i:i + size] for i in range(0, len(text), size)] if text else []


def _plan_verification(db, task: PlanTask) -> dict | None:
    """The plan's test command (the TEST step's, else any step's): what 'reproduce' means for this plan."""
    rows = db.scalars(select(PlanTask).where(PlanTask.plan_id == task.plan_id)).all()
    rows.sort(key=lambda r: (r.task_type != "TEST", r.created_at))
    for row in rows:
        if (row.verification or {}).get("command") and not str(row.verification["command"]).startswith("python -B -c"):
            return row.verification
    return None


def _dependents(db, task: PlanTask) -> list[PlanTask]:
    return list(db.scalars(select(PlanTask).join(PlanTaskDependency, PlanTaskDependency.plan_task_id ==
                                                 PlanTask.plan_task_id)
                           .where(PlanTaskDependency.depends_on_plan_task_id == task.plan_task_id)).all())


def _run_command(db, task: PlanTask, worker_id: str, verification: dict) -> dict:
    from .harness import run_tool

    if "run_tests" not in task.allowed_tools:
        task.allowed_tools = [*task.allowed_tools, "run_tests"]  # coordinator-run, like verification itself
        db.flush()
    executable, *arguments = str(verification["command"]).split()
    result = run_tool(db, task, worker_id=worker_id, tool_name="run_tests",
                      arguments={"executable": executable,
                                 "arguments": arguments + list(verification.get("arguments", [])),
                                 "timeout_seconds": int(verification.get("timeout_seconds", 300))})
    return result


def check_now(db, task: PlanTask, worker_id: str) -> tuple[bool, str, dict, dict]:
    """Run the step's own verification command mid-loop: (passed, what the agent sees, observation, the tool
    result). A passing result is reused as the step's verification evidence when nothing changed after it."""
    result = _run_command(db, task, worker_id, task.verification)
    output = result["output"]
    passed = result["status"] == "SUCCESS" and output.get("exit_code") == 0
    found = summarize_test_output(f"{output.get('stdout', '')}\n{output.get('stderr', '')}")
    seen = (f"[verification] `{task.verification['command']}` exit {output.get('exit_code')}"
            + ("" if passed else "\nFailing: " + (", ".join(found["failing"]) or "-")
               + "\n" + ("\n".join(found["assertions"]) or found["tail"])))
    return passed, seen[:2000], {"tool": "verification", "status": "PASS" if passed else "FAIL"}, result


def discover(db, task: PlanTask, worker_id: str, run) -> tuple[list[str], list[dict]]:
    """Findings for the next agent, from evidence rather than a model."""
    steps: list[str] = []
    observations: list[dict] = []
    targets = sorted({p for dependent in _dependents(db, task) for p in (dependent.write_paths or [])})
    verification = _plan_verification(db, task)
    if verification:
        result = _run_command(db, task, worker_id, verification)
        output = result["output"]
        text = f"{output.get('stdout', '')}\n{output.get('stderr', '')}"
        found = summarize_test_output(text)
        observations.append({"tool": "run_tests", "status": result["status"],
                             "output_hash": result["audit"]["output_hash"]})
        code = output.get("exit_code")
        if code == 0:
            steps.append(f"Reproduce: `{verification['command']}` passes today (exit 0); no failing test yet.")
        else:
            steps.append(f"Reproduce: `{verification['command']}` exits {code}. Failing: "
                         + (", ".join(found["failing"]) or "see output")[:200])
            detail = "; ".join(found["assertions"]) or found["tail"]
            steps += _chunks(f"Failure detail: {detail}")[:2]
            if found["frames"]:
                steps.append("Frames: " + ", ".join(found["frames"])[:STEP_CHARS - 8])
    if targets:
        steps.append("Files to change (localized by the planner): " + ", ".join(targets)[:240])
    else:
        from pathlib import Path

        from .models import Project

        root = Path(db.get_one(Project, task.project_id).repository_path)
        files = sorted(p.relative_to(root).as_posix() for p in root.rglob("*")
                       if p.is_file() and not any(part.startswith((".", "__pycache__")) for part in p.parts))
        steps.append(f"Repository layout ({len(files)} files): " + ", ".join(files[:40])[:240])
    return steps[:6], observations


def _merged_diffs(db, task: PlanTask) -> list[dict]:
    upstream = db.scalars(select(PlanTaskDependency.depends_on_plan_task_id)
                          .where(PlanTaskDependency.plan_task_id == task.plan_task_id)).all()
    seen, out = set(upstream), []
    frontier = list(upstream)
    while frontier:  # the reviewed change may sit further up (fix <- tests <- review)
        current = frontier.pop()
        for record in db.scalars(select(MergeRecord).where(MergeRecord.plan_task_id == current,
                                                           MergeRecord.status == "MERGED")).all():
            out += [c for c in record.changed_files or [] if c.get("diff")]
        for parent in db.scalars(select(PlanTaskDependency.depends_on_plan_task_id)
                                 .where(PlanTaskDependency.plan_task_id == current)).all():
            if parent not in seen:
                seen.add(parent)
                frontier.append(parent)
    return out


def review(db, task: PlanTask, worker_id: str, run) -> tuple[list[str], list[dict]]:
    """One compact model call over the merged diffs and the acceptance criteria."""
    from . import core_llm
    from .agents import agent_gateway_preflight
    from .database import SessionLocal
    from .gateway import CallRequest
    from .harness import TaskBudget, record_event
    from .models import AcceptanceCriterion

    diffs = _merged_diffs(db, task)
    if not diffs:
        return ["Review: no merged change to review."], []
    plan = db.get_one(ExecutionPlan, task.plan_id)
    criteria = db.scalars(select(AcceptanceCriterion).where(
        AcceptanceCriterion.requirement_version_id == plan.requirement_version_id)
        .order_by(AcceptanceCriterion.criterion_code)).all()
    body = "\n".join(f"{c['path']} ({c.get('change', '')}):\n{c['diff']}" for c in diffs)
    prompt = ("# You are the reviewer\nCheck that the change does what the request asks and nothing else.\n"
              f"# Request\n{task.objective[:1500]}\n"
              "# Acceptance criteria\n" + "\n".join(f"- {c.criterion_code}: {c.description}" for c in criteria) +
              f"\n# Merged change (unified diff)\n{body[:REVIEW_DIFF_CHARS]}"
              + ("\n[DIFF_TRUNCATED]" if len(body) > REVIEW_DIFF_CHARS else "") +
              '\nReply with JSON {"summary": str, "approve": bool, "unmapped_changes": [str], '
              '"criteria_without_evidence": [str], "concerns": [str]}.')

    def valid(text_: str) -> bool:
        try:
            data = json.loads(text_)
        except ValueError:
            return False
        return isinstance(data, dict) and isinstance(data.get("summary"), str) and isinstance(data.get("approve"), bool)

    from .worker import _keep_alive, _stop_requested, attempt_model

    pin, excluded = attempt_model(task)
    db.commit()  # row locks released before the external call; the leases are renewed while it runs
    with _keep_alive(task.plan_task_id, run.agent_run_id, worker_id):
        result = core_llm.GATEWAY.call(CallRequest(
            project_id=task.project_id, task_id=plan.task_id, agent_run_id=run.agent_run_id, stage="REVIEW",
            # agent steps route as CODE (the class models are benchmarked and learn under)
            task_class="CODE", call_role=task.role, prompt=prompt, response_schema=REVIEW_SCHEMA, validator=valid,
            max_output_tokens=800, prompt_template_version="lean-review-v1",
            idempotency_key=f"{task.idempotency_key}:a{task.attempt_no}:review", pinned_model_key=pin,
            excluded_model_keys=excluded, timeout_seconds=float(os.getenv("ST_AGENT_TIMEOUT_SECONDS", "600")),
            preflight=[agent_gateway_preflight(SessionLocal, run.agent_run_id, task.plan_task_id)],
            cancel_check=_stop_requested(task.plan_task_id),
            budget=TaskBudget(SessionLocal, task.plan_task_id, "REVIEW")))
    db.refresh(task)
    task.attempt_model_keys = [*(task.attempt_model_keys or []), result.model_key]
    verdict = json.loads(result.text)
    record_event(db, task, "AGENT_STEP", actor_type="AGENT", actor_id=run.agent_run_id,
                 reason=str(verdict.get("summary", ""))[:255],
                 evidence={"step": 0, "model_call_id": result.model_call_id, "lean": "REVIEW",
                           "approve": verdict.get("approve"), "files": [c["path"] for c in diffs],
                           "unmapped_changes": verdict.get("unmapped_changes") or [],
                           "criteria_without_evidence": verdict.get("criteria_without_evidence") or [],
                           "concerns": verdict.get("concerns") or [], "done": True})
    steps = [f"Review ({'approve' if verdict.get('approve') else 'changes requested'}): {verdict.get('summary', '')}"]
    for key in ("unmapped_changes", "criteria_without_evidence", "concerns"):
        if verdict.get(key):
            steps.append(f"{key.replace('_', ' ')}: " + "; ".join(map(str, verdict[key]))[:STEP_CHARS - 30])
    return steps[:6], []


def run(db, task: PlanTask, worker_id: str, mode: str) -> None:
    """Execute one step without a tool loop. Same grant, audit, handoff and verification path as an agent run."""
    from .agent_catalog import active_grant
    from .agents import end_agent_run, start_agent_run
    from .harness import record_event, submit_for_verification, transition
    from .worker import _receive_handoffs, _send_handoffs, verify

    plan = db.get(ExecutionPlan, task.plan_id)
    grant = active_grant(db, agent_id=task.owner_id, project_id=task.project_id, task_id=plan.task_id)
    if grant is None:
        transition(db, task, "BLOCKED", actor_type="WORKER", actor_id=worker_id, reason="no active grant for agent",
                   blocker_type="AGENT_GRANT_MISSING", blocker_next_actor="PROJECT_OWNER")
        return
    agent_run = start_agent_run(db, task, agent_id=task.owner_id, grant_id=grant.grant_id, assigned_by_type="SYSTEM",
                                assigned_by_id=worker_id)
    db.commit()
    run_id = agent_run.agent_run_id
    try:
        _receive_handoffs(db, task, agent_run)
        if mode == "VERIFY":
            steps: list[str] = ["Verification ran deterministically (no model call)."]
            observations: list[dict] = []
        elif mode == "DISCOVER":
            steps, observations = discover(db, task, worker_id, agent_run)
        else:
            steps, observations = review(db, task, worker_id, agent_run)
    except Exception as error:
        # Close the run before the worker records the failure, or a retry meets the concurrency cap.
        db.rollback()
        from .harness_models import AgentRun

        end_agent_run(db, db.get_one(AgentRun, run_id), "FAILED",
                      str(getattr(error, "error_class", None) or getattr(error, "code", None) or type(error).__name__)[:64])
        db.commit()
        raise
    if mode != "REVIEW":
        record_event(db, task, "AGENT_STEP", actor_type="AGENT", actor_id=agent_run.agent_run_id,
                     reason=steps[0][:255] if steps else mode,
                     evidence={"step": 0, "lean": mode, "observations": observations, "summary": "\n".join(steps)[:2000],
                               "actions": [], "done": True})
    db.commit()
    _send_handoffs(db, task, agent_run, steps, observations)
    end_agent_run(db, agent_run, "SUCCEEDED", f"lean {mode.lower()} step")
    submit_for_verification(db, task, worker_id=worker_id, summary=f"lean {mode.lower()}: {len(observations)} commands")
    verify(db, task, worker_id, agent_run.agent_run_id)
