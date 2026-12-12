"""Stored chat threads: the workspace thread (one per person per project) and one thread per task.

Every message is written before anything else happens, so nothing typed into the chat can vanish. A work request
("build authentication", "fix the login bug") becomes a task: the parent thread gets a task card that shows live
progress, and the task gets its own thread where the agents ask their questions and report back. Several requests
in a row run side by side, each with its own card. Questions are asked as chat messages and answered in the same
composer; there are no separate forms.
"""
from __future__ import annotations

import logging
import re
import threading
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import cancellation
from .authz import Principal, require_project_role
from .conversation_models import Conversation, ConversationMessage
from .database import SessionLocal, get_db
from .models import (
    ClarificationQuestion,
    Project,
    Requirement,
    RequirementVersion,
    Task,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["threads"])

READERS = ("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")
STARTERS = ("OWNER", "ADMIN", "MEMBER")  # who may turn a message into work
PAGE = 200

# ----------------------------------------------------------------------------- progress shown on task cards
_PHASES = {  # task state -> (label, percent before any plan exists)
    "CREATED": ("Queued", 5), "ANALYZING": ("Reading the code", 15), "CONTEXT_RETRIEVAL": ("Reading the code", 15),
    "REVIEW_PENDING": ("Spec ready for review", 35), "ANSWERED": ("Answered", 100),
    "DOCUMENTS_GENERATED": ("Documents ready", 45), "READY_FOR_EXECUTION": ("Planning", 50),
    "EXECUTING": ("Agents working", 55), "COMPLETED": ("Done", 100), "FAILED": ("Failed", 100),
    "ANALYSIS_FAILED": ("Analysis failed", 100), "CANCELLED": ("Stopped", 100), "NEEDS_USER": ("Needs your input", 60),
}


def task_progress(db: Session, task: Task) -> dict:
    """One compact status line per task: phase label, percent, steps, and whether it needs the user."""
    from .harness_routes import agent_feed

    label, percent = _PHASES.get(task.state, (task.state.replace("_", " ").capitalize(), 10))
    feed = agent_feed(db, task.task_id, after=None) if task.state not in ("CREATED", "ANALYZING") else None
    steps_total = feed["steps_total"] if feed else 0
    steps_done = feed["steps_done"] if feed else 0
    active = bool(feed and feed["active"]) or task.state in ("CREATED", "ANALYZING", "CONTEXT_RETRIEVAL")
    if steps_total:
        percent = 50 + int(50 * steps_done / steps_total)
        if steps_done < steps_total:
            label = "Agents working" if active else label
        failed = any(s["state"] == "FAILED" for s in feed["steps"]) if feed else False
        if steps_done == steps_total:
            label = "Failed" if failed else "Done"
    open_questions = 0
    if task.state == "REVIEW_PENDING":
        version = _latest_version(db, task.task_id)
        if version is not None:
            open_questions = len(_open_questions(db, version.requirement_version_id))
    return {"task_id": task.task_id, "title": _title(task.raw_request), "kind": task.task_kind, "state": task.state,
            "execution": _execution_outcome(db, task, steps_total, steps_done, feed),
            "label": "Needs your answers" if open_questions else label, "percent": min(100, percent),
            "steps_total": steps_total, "steps_done": steps_done, "active": active,
            "needs_user": bool(open_questions) or task.state in ("REVIEW_PENDING", "NEEDS_USER"),
            "open_questions": open_questions}


def _execution_outcome(db: Session, task: Task, steps_total: int, steps_done: int, feed: dict | None) -> str:
    """One plain answer to "did the agents actually do it?", from the records the harness writes."""
    changed = db.scalar(select(ConversationMessage.message_id).where(
        ConversationMessage.task_id == task.task_id,
        ConversationMessage.meta_json["kind"].as_string() == "changes").limit(1))
    if changed:
        return "Changes committed to the repository"
    if task.state == "ANSWERED":
        return "Answered (no code change)"
    failed = next((s for s in (feed or {}).get("steps", []) if s["state"] == "FAILED"), None)
    if failed or task.state in ("FAILED", "ANALYSIS_FAILED"):
        return f"Failed at {failed['title']}" if failed and failed.get("title") else "Failed"
    if task.state == "CANCELLED":
        return "Stopped"
    if steps_total:
        return f"Running (step {min(steps_done + 1, steps_total)} of {steps_total})" if steps_done < steps_total \
            else "Finished without code changes"
    return "Not started: no code has been changed yet"


def _title(text: str) -> str:
    first = text.strip().splitlines()[0] if text.strip() else "Task"
    return first if len(first) <= 80 else first[:77].rstrip() + "..."


# ----------------------------------------------------------------------------- storage
def workspace_thread(db: Session, project_id: str, user_id: str) -> Conversation:
    found = db.scalar(select(Conversation).where(Conversation.project_id == project_id, Conversation.kind == "WORKSPACE",
                                                 Conversation.owner_user_id == user_id))
    if found is not None:
        return found
    return _create(db, Conversation(project_id=project_id, kind="WORKSPACE", owner_user_id=user_id),
                   lambda: workspace_thread(db, project_id, user_id))


def task_thread(db: Session, task: Task) -> Conversation:
    found = db.scalar(select(Conversation).where(Conversation.kind == "TASK", Conversation.task_id == task.task_id))
    if found is not None:
        return found
    return _create(db, Conversation(project_id=task.project_id, kind="TASK", task_id=task.task_id,
                                    owner_user_id=task.user_id), lambda: task_thread(db, task))


def _create(db: Session, row: Conversation, again) -> Conversation:
    try:
        with db.begin_nested():  # two tabs opening the thread at once: the unique index picks one
            db.add(row)
            db.flush()
    except IntegrityError:
        return again()
    return row


def append(db: Session, conversation: Conversation, role: str, text: str, *, author_id: str | None = None,
           task_id: str | None = None, model_call_id: str | None = None, meta: dict | None = None) -> ConversationMessage:
    """Add a message with the next sequence number. The row lock keeps concurrent writers in order."""
    locked = db.scalars(select(Conversation).where(Conversation.conversation_id == conversation.conversation_id)
                        .with_for_update()).one()
    locked.last_seq += 1
    message = ConversationMessage(conversation_id=locked.conversation_id, seq=locked.last_seq, role=role,
                                  author_id=author_id, text=text[:20000], task_id=task_id,
                                  model_call_id=model_call_id, meta_json=meta or {})
    db.add(message)
    db.flush()
    return message


def _view(db: Session, message: ConversationMessage, cards: dict[str, dict]) -> dict:
    view = {"message_id": message.message_id, "seq": message.seq, "role": message.role, "text": message.text,
            "task_id": message.task_id, "model_call_id": message.model_call_id, "meta": message.meta_json or {},
            "created_at": message.created_at}
    if message.task_id and (message.meta_json or {}).get("card"):
        if message.task_id not in cards:
            task = db.get(Task, message.task_id)
            cards[message.task_id] = task_progress(db, task) if task is not None else {}
        view["card"] = cards[message.task_id]
    return view


def read_thread(db: Session, conversation: Conversation, after: int = 0) -> dict:
    rows = db.scalars(select(ConversationMessage).where(ConversationMessage.conversation_id == conversation.conversation_id,
                                                        ConversationMessage.seq > after)
                      .order_by(ConversationMessage.seq).limit(PAGE)).all()
    cards: dict[str, dict] = {}
    messages = [_view(db, m, cards) for m in rows]
    # Cards of tasks still running are refreshed on every read, even when their message is older than `after`.
    running = db.scalars(select(ConversationMessage).where(
        ConversationMessage.conversation_id == conversation.conversation_id, ConversationMessage.task_id.is_not(None))
        .order_by(ConversationMessage.seq.desc()).limit(50)).all()
    for message in running:
        if message.task_id and (message.meta_json or {}).get("card") and message.task_id not in cards:
            task = db.get(Task, message.task_id)
            if task is not None:
                cards[message.task_id] = task_progress(db, task)
    return {"conversation_id": conversation.conversation_id, "kind": conversation.kind, "task_id": conversation.task_id,
            "messages": messages, "cursor": messages[-1]["seq"] if messages else after, "cards": cards}


# ----------------------------------------------------------------------------- splitting several requests
_ITEM = re.compile(r"^\s*(?:[a-zA-Z]\s*[:.)]|\d+\s*[:.)]|[-*•])\s+(.+)$")


def split_requests(text: str) -> list[str]:
    """'a: build auth / b: add tests / c: rbac' typed as a list becomes one task per item."""
    from .intent import is_conversational

    lines = [line for line in text.splitlines() if line.strip()]
    items = [match.group(1).strip() for line in lines if (match := _ITEM.match(line))]
    looks_like_work = [len(item.split()) >= 2 and not item.endswith("?") for item in items]
    if len(items) >= 2 and len(items) == len(lines) and all(looks_like_work) and \
            not all(is_conversational(item) for item in items):
        return items
    return [text.strip()]


# ----------------------------------------------------------------------------- background work
def _start_analysis(task_id: str, user_id: str, workspace_conversation_id: str) -> None:
    """Run intake (read the code, write the spec) off the request thread, then report in both threads."""
    run_id = f"bg-{uuid4()}"

    def work() -> None:
        token = cancellation._current.set(run_id)
        cancellation.begin(run_id)
        cancellation.claim(run_id, user_id)
        cancellation.attach_task(task_id)
        try:
            from fastapi import HTTPException as _HTTPException

            from .main import analyze_and_generate_review

            outcome: dict[str, Any] | None = None
            error = None
            with SessionLocal() as db:
                try:
                    outcome = analyze_and_generate_review(task_id, allow_no_repo=True, db=db)
                except cancellation.RunCancelled:
                    error = "Stopped. Nothing was saved."
                except _HTTPException as exc:
                    error = str(exc.detail)
                except Exception as exc:
                    logger.exception("background analysis failed for %s", task_id)
                    error = f"The analysis failed: {type(exc).__name__}. Ask me to try again."
            with SessionLocal() as db:
                _report_analysis(db, task_id, workspace_conversation_id, outcome, error)
                db.commit()
        finally:
            cancellation.end(run_id)
            cancellation._current.reset(token)

    threading.Thread(target=work, name=f"intake-{task_id[:8]}", daemon=True).start()


def _start_reply(conversation_id: str, project_id: str, task_id: str | None, text: str, user_id: str) -> None:
    """A chat reply, written into the thread when the model answers. The send returns at once, so the person can
    keep typing (in this thread or another) while several replies and tasks run side by side."""
    import asyncio

    run_id = f"bg-{uuid4()}"

    def work() -> None:
        from . import conversation

        token = cancellation._current.set(run_id)
        cancellation.begin(run_id)
        cancellation.claim(run_id, user_id)
        if task_id:
            cancellation.attach_task(task_id)
        try:
            with SessionLocal() as db:
                thread = db.get(Conversation, conversation_id)
                if thread is None:
                    return
                try:
                    reply = asyncio.run(conversation.respond(db, project_id=project_id, message=text, task_id=task_id,
                                                             history=_history(db, thread)))
                    append(db, thread, "assistant", reply["reply"], task_id=task_id,
                           model_call_id=reply.get("model_call_id"), meta={"model": reply.get("model")})
                except cancellation.RunCancelled:
                    db.rollback()
                    append(db, thread, "assistant", "Stopped. Nothing was saved.", task_id=task_id,
                           meta={"kind": "stopped"})
                except Exception as exc:
                    db.rollback()
                    logger.exception("chat reply failed in %s", conversation_id)
                    append(db, thread, "assistant", "I couldn't answer that just now "
                           f"({type(exc).__name__}). Send it again in a moment.", task_id=task_id,
                           meta={"kind": "error"})
                db.commit()
        finally:
            cancellation.end(run_id)
            cancellation._current.reset(token)

    threading.Thread(target=work, name=f"reply-{conversation_id[:8]}", daemon=True).start()


def notify_workspace(db: Session, project_id: str, user_id: str, text: str, task_id: str | None) -> None:
    """An update for one person, posted in their workspace (parent) thread."""
    append(db, workspace_thread(db, project_id, user_id), "event", text, task_id=task_id, meta={"notify": True})


def _report_analysis(db: Session, task_id: str, workspace_conversation_id: str, outcome: dict | None,
                     error: str | None) -> None:
    task = db.get(Task, task_id)
    if task is None:
        return
    thread = task_thread(db, task)
    workspace = db.get(Conversation, workspace_conversation_id)
    title = _title(task.raw_request)
    if error:
        append(db, thread, "assistant", error, task_id=task_id, meta={"kind": "error"})
        if workspace is not None:
            append(db, workspace, "event", f"**{title}**: {error}", task_id=task_id, meta={"notify": True})
        return
    assert outcome is not None
    if outcome.get("kind") in ("QUESTION", "RESEARCH") or not outcome.get("executable", True):
        append(db, thread, "assistant", outcome.get("markdown") or "Done.", task_id=task_id, meta={"kind": "answer"})
        if workspace is not None:
            append(db, workspace, "event", f"**{title}** answered. Open the task to read it.", task_id=task_id,
                   meta={"notify": True})
        return
    kind = (outcome.get("kind") or "BUILD").lower()
    append(db, thread, "assistant", outcome.get("markdown") or "", task_id=task_id,
           meta={"kind": "spec", "spec_kind": kind, "review_version": outcome.get("review_version"),
                 "requirement_version_id": outcome.get("requirement_version_id")})
    version = _latest_version(db, task_id)
    questions = _open_questions(db, version.requirement_version_id) if version is not None else []
    if questions:
        append(db, thread, "assistant", _ask(questions), task_id=task_id,
               meta={"kind": "questions", "question_ids": [q.question_id for q in questions]})
    if workspace is not None:
        note = (f"**{title}**: I have {len(questions)} question(s) before I go on. Answer them in the task's thread."
                if questions else f"**{title}**: the {kind} spec is ready for your review.")
        append(db, workspace, "event", note, task_id=task_id, meta={"notify": True})


def _ask(questions: list[ClarificationQuestion]) -> str:
    lines = ["Before I continue I need a few details. Reply here; one answer per line works, or answer one at a time:"]
    lines += [f"{index}. {q.question.removeprefix('Please clarify: ')}" for index, q in enumerate(questions, 1)]
    return "\n".join(lines)


def _latest_version(db: Session, task_id: str) -> RequirementVersion | None:
    return db.scalar(select(RequirementVersion).join(Requirement, Requirement.requirement_id ==
                                                     RequirementVersion.requirement_id)
                     .where(Requirement.task_id == task_id).order_by(RequirementVersion.version_no.desc()).limit(1))


def _open_questions(db: Session, version_id: str) -> list[ClarificationQuestion]:
    return list(db.scalars(select(ClarificationQuestion).where(
        ClarificationQuestion.requirement_version_id == version_id, ClarificationQuestion.status == "OPEN")
        .order_by(ClarificationQuestion.created_at)))


# ----------------------------------------------------------------------------- routes
class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    tagged_files: list[str] = Field(default_factory=list, max_length=50)
    tagged_text: list[str] = Field(default_factory=list, max_length=20)


@router.get("/projects/{project_id}/messages")
def workspace_messages(project_id: str, after: int = 0,
                       principal: Principal = Depends(require_project_role(*READERS)), db: Session = Depends(get_db)):
    thread = workspace_thread(db, project_id, principal.user_id)
    db.commit()
    return read_thread(db, thread, after)


@router.post("/projects/{project_id}/messages", status_code=202)
def post_workspace_message(project_id: str, body: MessageIn,
                                 principal: Principal = Depends(require_project_role(*READERS)),
                                 db: Session = Depends(get_db)):
    from .intent import is_conversational

    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "project not found")
    thread = workspace_thread(db, project_id, principal.user_id)
    meta = {"tagged_files": body.tagged_files, "tagged_text": body.tagged_text} if (body.tagged_files or
                                                                                    body.tagged_text) else {}
    append(db, thread, "user", body.text, author_id=principal.user_id, meta=meta)
    db.commit()  # the user's message is stored before any model is asked anything

    if is_conversational(body.text) and not body.tagged_files:
        _start_reply(thread.conversation_id, project_id, None, body.text, principal.user_id)
        return read_thread(db, thread, after=0) | {"pending": True}

    if principal.role not in STARTERS:
        append(db, thread, "assistant", "Your role in this project can review and comment but not start work. "
               "Ask an owner, admin or member to start it, or ask me a question about the project.")
        db.commit()
        return read_thread(db, thread, after=0)
    if not project.is_authorized:
        append(db, thread, "assistant", "Connect this project's repository first (Projects page). Then send the "
               "request again and I will start on it.")
        db.commit()
        return read_thread(db, thread, after=0)

    from .services import build_requirement_source_snapshot

    for request_text in split_requests(body.text):
        text = request_text
        if body.tagged_text:
            text += "\n\nQuoted requirements:\n" + "\n".join(f'- "{quote}"' for quote in body.tagged_text)
        if body.tagged_files:
            text += "\n\nFiles to look at: " + ", ".join(body.tagged_files)
        task = Task(task_id=str(uuid4()), project_id=project_id, user_id=principal.user_id, raw_request=text)
        db.add(task)
        db.flush()
        db.add(build_requirement_source_snapshot(task, project))
        append(db, thread, "event", f"Started: {_title(request_text)}", task_id=task.task_id, meta={"card": True})
        child = task_thread(db, task)
        append(db, child, "user", text, author_id=principal.user_id, task_id=task.task_id, meta=meta)
        append(db, child, "assistant", "I'm reading the code and writing the spec. I'll post it here when it's "
               "ready.", task_id=task.task_id, meta={"kind": "status"})
        db.commit()
        _start_analysis(task.task_id, principal.user_id, thread.conversation_id)
    return read_thread(db, thread, after=0)


def _history(db: Session, thread: Conversation, turns: int = 8) -> list[dict]:
    rows = db.scalars(select(ConversationMessage).where(ConversationMessage.conversation_id == thread.conversation_id,
                                                        ConversationMessage.role.in_(("user", "assistant")))
                      .order_by(ConversationMessage.seq.desc()).limit(turns + 1)).all()
    return [{"role": r.role, "text": r.text[:1500]} for r in reversed(rows[1:])]  # skip the message just sent


@router.get("/tasks/{task_id}/messages")
def task_messages(task_id: str, after: int = 0, principal: Principal = Depends(require_project_role(*READERS)),
                  db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(404, "task not found")
    thread = task_thread(db, task)
    db.commit()
    data = read_thread(db, thread, after)
    data["progress"] = task_progress(db, task)
    return data


@router.post("/tasks/{task_id}/messages", status_code=202)
def post_task_message(task_id: str, body: MessageIn,
                      principal: Principal = Depends(require_project_role(*READERS)),
                      db: Session = Depends(get_db)):
    """A message in a task's own thread: answers the open questions first; a reviewer's message is a review
    comment for the task's owner; anything else gets a chat reply about the task (in the background)."""
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(404, "task not found")
    thread = task_thread(db, task)
    sent = append(db, thread, "user", body.text, author_id=principal.user_id, task_id=task_id)
    db.commit()
    version = _latest_version(db, task_id)
    questions = _open_questions(db, version.requirement_version_id) if version is not None else []
    may_answer = principal.role in ("OWNER", "ADMIN", "REVIEWER") or principal.user_id == task.user_id
    if questions and may_answer and version is not None and version.approval_state != "APPROVED":
        answered = _answer(db, version, questions, body.text, principal.user_id)
        left = len(questions) - answered
        if left:
            append(db, thread, "assistant", f"Thanks, noted. {left} question(s) still open:\n" +
                   _ask(questions[answered:]).split("\n", 1)[1], task_id=task_id,
                   meta={"kind": "questions", "question_ids": [q.question_id for q in questions[answered:]]})
        else:
            append(db, thread, "assistant", "Thanks, that answers everything. Use **Save & Re-evaluate** on the spec "
                   "and I'll rewrite it with your answers.", task_id=task_id, meta={"kind": "status"})
        db.commit()
        return read_thread(db, thread, after=0) | {"progress": task_progress(db, task)}
    if principal.role == "REVIEWER":
        # Reviewers comment; the comment goes to the person who owns the task, who acts on it (or asks the agent).
        sent.meta_json = {**(sent.meta_json or {}), "kind": "review_comment"}
        title = _title(task.raw_request)
        if task.user_id != principal.user_id:
            notify_workspace(db, task.project_id, task.user_id,
                             f"**{title}**: {principal.display_name} left a review comment. Open the task to reply.",
                             task_id)
        append(db, thread, "assistant", "Comment sent to the task's owner. They'll reply here or ask the agent to "
               "apply it.", task_id=task_id, meta={"kind": "status"})
        db.commit()
        return read_thread(db, thread, after=0) | {"progress": task_progress(db, task)}
    _start_reply(thread.conversation_id, task.project_id, task_id, body.text, principal.user_id)
    return read_thread(db, thread, after=0) | {"progress": task_progress(db, task), "pending": True}


def _answer(db: Session, version: RequirementVersion, questions: list[ClarificationQuestion], text: str,
            user_id: str) -> int:
    """Map a chat reply onto the open questions: numbered lines ("1. ...") or one line per question, in order;
    a single paragraph answers the first open question."""
    from .models import ClarificationAnswer, RequirementFinding, RequirementTransition
    from .services import assess_readiness

    numbered = {int(m.group(1)): m.group(2).strip() for line in text.splitlines()
                if (m := re.match(r"\s*(\d+)[.):]\s*(.+)", line))}
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if numbered:
        pairs = [(questions[i - 1], answer) for i, answer in sorted(numbered.items()) if 0 < i <= len(questions)]
    elif len(lines) == len(questions) and len(lines) > 1:
        pairs = list(zip(questions, lines, strict=True))
    else:
        pairs = [(questions[0], text.strip())]
    for question, answer in pairs:
        db.add(ClarificationAnswer(question_id=question.question_id, answer_text=answer[:4000],
                                   answered_by_user_id=user_id))
        question.status = "ANSWERED"
        if question.finding_id:
            finding = db.get(RequirementFinding, question.finding_id)
            if finding is not None:
                finding.resolved = True
    db.flush()
    prior = version.readiness_state
    version.readiness_state = assess_readiness(db, version.requirement_version_id)
    db.add(RequirementTransition(requirement_version_id=version.requirement_version_id, transition_type="CLARIFICATION",
                                 actor_user_id=user_id, prior_state=prior, resulting_state=version.readiness_state))
    # questions answered out of order: report how many of the leading ones are now closed
    answered_ids = {q.question_id for q, _ in pairs}
    remaining = [q for q in questions if q.question_id not in answered_ids]
    questions[:] = [q for q in questions if q.question_id in answered_ids] + remaining
    return len(answered_ids)
