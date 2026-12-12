"""Workspace chat: casual messages and questions get a normal reply; work requests go to intake.

``respond`` answers from what the platform actually knows - the project, its recent tasks and their states, the
active task's plan progress, and the code index - so "what's the progress?" is answered with real numbers rather
than a guess. If every model is unavailable the reply falls back to that same status summary, so the chat never
fails just because a model is slow.
"""
from __future__ import annotations

import logging

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import code_index, core_llm
from .cancellation import RunCancelled
from .core_llm import ModelContext
from .harness_models import ExecutionPlan, PlanTask
from .models import Project, Task

logger = logging.getLogger(__name__)


def _task_line(db: Session, task: Task) -> str:
    plan = db.scalar(select(ExecutionPlan).where(ExecutionPlan.task_id == task.task_id)
                     .order_by(ExecutionPlan.created_at.desc()).limit(1))
    progress = ""
    if plan is not None:
        rows = db.execute(select(PlanTask.state, func.count()).where(PlanTask.plan_id == plan.plan_id)
                          .group_by(PlanTask.state)).all()
        total = sum(count for _, count in rows)
        done = sum(count for state, count in rows if state in ("SUCCEEDED", "SKIPPED"))
        running = sum(count for state, count in rows if state in ("RUNNING", "CLAIMED", "VERIFYING"))
        progress = f" - plan {plan.status.lower()}, {done}/{total} steps done" + (f", {running} running" if running else "")
    kind = f" [{task.task_kind}]" if getattr(task, "task_kind", None) else ""
    return f"- {task.raw_request[:90]!r}{kind}: {task.state.lower().replace('_', ' ')}{progress}"


def status_summary(db: Session, project_id: str, task_id: str | None = None, limit: int = 6) -> str:
    project = db.get(Project, project_id)
    tasks = list(db.scalars(select(Task).where(Task.project_id == project_id)
                            .order_by(Task.created_at.desc()).limit(limit)))
    active = db.get(Task, task_id) if task_id else None
    lines = [f"Project: {project.name if project else project_id}"]
    if active is not None:
        lines.append("Active task:\n" + _task_line(db, active))
    lines.append("Recent tasks:" if tasks else "No tasks yet.")
    lines += [_task_line(db, task) for task in tasks if active is None or task.task_id != active.task_id]
    return "\n".join(lines)


async def respond(db: Session, *, project_id: str, message: str, task_id: str | None = None,
                  history: list[dict] | None = None) -> dict:
    """``history`` is the thread's last few turns (oldest first), so follow-ups like "and the tests?" make sense."""
    status = status_summary(db, project_id, task_id)
    earlier = "\n".join(f"{turn['role'].upper()}: {turn['text']}" for turn in (history or []))
    hits = code_index.locate(db, project_id, message, limit=4) if len(message.split()) > 2 else []
    code = "\n".join(f"- {hit['path']}: {', '.join(hit.get('symbols') or [])}" for hit in hits) or "(none matched)"
    prompt = ("You are Secure Token's workspace assistant. Reply conversationally and briefly, like a helpful "
              "colleague in chat: plain sentences, short lists only when they help, no document headings, no specs. "
              "Use the project status below for any question about progress; never invent progress, files or "
              "results. If the user is asking for work to be planned, built, fixed or changed, say you can start it "
              "and ask them to describe it as a task.\n\n"
              f"PROJECT STATUS\n{status}\n\nRELATED CODE (from the index)\n{code}\n\n"
              + (f"EARLIER IN THIS CONVERSATION\n{earlier}\n\n" if earlier else "")
              + f"USER MESSAGE\n{message}\n")
    try:
        result = await core_llm.generate(ModelContext(project_id=project_id, task_id=task_id), stage="INTAKE",
                                         task_class="SUMMARIZE", prompt=prompt, call_role="ASSISTANT",
                                         temperature=0.3, max_output_tokens=800, template_version="workspace-chat/v1")
        reply = core_llm._strip_reasoning(result.text).strip()
        if reply:
            return {"mode": "chat", "reply": reply, "model": result.model_key, "model_call_id": result.model_call_id}
    except RunCancelled:
        raise  # the user pressed Stop: answer "stopped", not a fallback reply
    except Exception as exc:  # noqa: BLE001 - chat degrades to the factual status, never to an error
        logger.warning("workspace chat model call failed: %s", exc)
    return {"mode": "chat", "reply": "The model is not reachable right now. Here is where things stand:\n\n" + status,
            "model": None, "model_call_id": None}
