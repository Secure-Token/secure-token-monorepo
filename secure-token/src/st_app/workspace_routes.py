"""Workspace inputs and feedback: file uploads, @-tagged repository files, file search, explicit agent runs and
"not satisfied" feedback on agent output.

Uploads (spec 04): each file is checked before it is stored, never executed, and recorded as its own
``task_input`` row with its hash. Limits: 25 MB per file, 100 MB per task, 20 files per task. Allowed types are
text, Markdown, JSON, YAML, CSV, source code, PDF, DOCX, PNG/JPEG/WebP and ZIP. ZIP archives are inspected without
extraction: at most 2,000 entries, 100 MB expanded, depth 5, no absolute or ``..`` paths and no symlinks. Text
that looks like a secret is rejected. Stored files are TASK_RESTRICTED artifacts (context_service.store_artifact).
"""
from __future__ import annotations

import io
import stat
import zipfile
from pathlib import PurePosixPath

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .authz import CAPABILITIES, Principal, require_project_role, task_in_scope
from .context_models import RepositoryIndexFile
from .context_service import ContextError, store_artifact
from .database import get_db
from .feedback_models import FeedbackEvent, FeedbackResolution, TaskInput
from .identity import audit
from .models import Project, utcnow
from .services import SECRET_PATTERN

router = APIRouter(prefix="/api/v1")

MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_TASK_BYTES = 100 * 1024 * 1024
MAX_FILES_PER_TASK = 20
ZIP_MAX_ENTRIES, ZIP_MAX_EXPANDED, ZIP_MAX_DEPTH = 2000, 100 * 1024 * 1024, 5
TEXT_SUFFIXES = {
    ".txt", ".md", ".markdown", ".json", ".yaml", ".yml", ".csv", ".toml", ".ini", ".cfg", ".log", ".xml", ".html",
    ".css", ".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".go", ".rs", ".rb", ".php", ".cs", ".c", ".h", ".cpp",
    ".hpp", ".kt", ".swift", ".sql", ".sh", ".ps1", ".vue", ".svelte", ".scala",
}
BINARY_TYPES = {  # suffix -> (magic prefix, mime type, input kind)
    ".pdf": (b"%PDF-", "application/pdf", "FILE"),
    ".docx": (b"PK\x03\x04", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "FILE"),
    ".png": (b"\x89PNG\r\n\x1a\n", "image/png", "IMAGE"),
    ".jpg": (b"\xff\xd8\xff", "image/jpeg", "IMAGE"),
    ".jpeg": (b"\xff\xd8\xff", "image/jpeg", "IMAGE"),
    ".webp": (b"RIFF", "image/webp", "IMAGE"),
    ".zip": (b"PK\x03\x04", "application/zip", "ARCHIVE"),
}


class InputRejected(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _check_zip(data: bytes) -> None:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise InputRejected("the ZIP archive is damaged") from exc
    entries = archive.infolist()
    if len(entries) > ZIP_MAX_ENTRIES:
        raise InputRejected(f"the archive has more than {ZIP_MAX_ENTRIES} entries")
    if sum(e.file_size for e in entries) > ZIP_MAX_EXPANDED:
        raise InputRejected("the archive expands to more than 100 MB")
    for entry in entries:
        name = entry.filename.replace("\\", "/")
        parts = PurePosixPath(name).parts
        if name.startswith("/") or (parts and ":" in parts[0]):
            raise InputRejected(f"absolute path in archive: {name}")
        if ".." in parts:
            raise InputRejected(f"path traversal in archive: {name}")
        if len(parts) > ZIP_MAX_DEPTH + 1:
            raise InputRejected(f"archive nesting deeper than {ZIP_MAX_DEPTH} levels: {name}")
        if stat.S_ISLNK(entry.external_attr >> 16):
            raise InputRejected(f"symlink in archive: {name}")


def classify_upload(file_name: str, data: bytes) -> tuple[str, str]:
    """Return (mime type, input kind) or raise InputRejected with a reason the user can act on."""
    suffix = PurePosixPath(file_name.lower()).suffix
    if len(data) > MAX_FILE_BYTES:
        raise InputRejected("the file is larger than 25 MB")
    if not data:
        raise InputRejected("the file is empty")
    if suffix in TEXT_SUFFIXES:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise InputRejected("text files must be UTF-8") from exc
        if SECRET_PATTERN.search(text.lower()):
            raise InputRejected("the file appears to contain a secret (key, token or password); remove it first")
        return ("text/markdown" if suffix in (".md", ".markdown") else "text/plain"), "FILE"
    if suffix in BINARY_TYPES:
        magic, mime, kind = BINARY_TYPES[suffix]
        if not data.startswith(magic):
            raise InputRejected(f"the content does not match the {suffix} file type")
        if suffix == ".zip":
            _check_zip(data)
        return mime, kind
    raise InputRejected(f"{suffix or 'files without an extension'} are not accepted")


def _input_view(row: TaskInput) -> dict:
    return {"input_id": row.input_id, "kind": row.input_kind, "file_name": row.file_name,
            "repository_path": row.repository_path, "mime_type": row.mime_type, "byte_size": row.byte_size,
            "sha256": row.sha256, "status": row.status, "rejection_reason": row.rejection_reason,
            "created_at": row.created_at}


@router.post("/tasks/{task_id}/inputs", status_code=201)
async def upload_inputs(task_id: str, files: list[UploadFile] = File(...),
                        principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "MEMBER")),
                        db: Session = Depends(get_db)):
    task = task_in_scope(db, principal, task_id)
    from .models import Task

    db.scalar(select(Task.task_id).where(Task.task_id == task_id).with_for_update())  # serialise quota checks
    existing = db.execute(select(func.count(), func.coalesce(func.sum(TaskInput.byte_size), 0)).where(
        TaskInput.task_id == task_id, TaskInput.status == "ACCEPTED")).one()
    count, total = int(existing[0]), int(existing[1])
    results = []
    for upload in files:
        name = PurePosixPath((upload.filename or "upload").replace("\\", "/")).name[:255]
        data = await upload.read(MAX_FILE_BYTES + 1)
        row = TaskInput(task_id=task_id, project_id=task.project_id, input_kind="FILE", file_name=name,
                        byte_size=len(data), source_actor_id=principal.user_id)
        try:
            if count >= MAX_FILES_PER_TASK:
                raise InputRejected(f"a task accepts at most {MAX_FILES_PER_TASK} files")
            if total + len(data) > MAX_TASK_BYTES:
                raise InputRejected("the task's files would exceed 100 MB")
            mime, kind = classify_upload(name, data)
            artifact = store_artifact(db, data=data, kind="TASK_INPUT", mime_type=mime,
                                      classification="TASK_RESTRICTED", actor_type="USER",
                                      actor_id=principal.user_id, project_id=task.project_id, task_id=task_id,
                                      source_ref={"file_name": name}, retention_class="TASK_LIFETIME")
            row.input_kind, row.mime_type, row.artifact_id, row.sha256 = kind, mime, artifact.artifact_id, artifact.sha256
            count, total = count + 1, total + len(data)
        except InputRejected as rejected:
            row.status, row.rejection_reason = "REJECTED", rejected.reason
        except ContextError as error:
            row.status, row.rejection_reason = "REJECTED", error.code
        db.add(row)
        db.flush()
        results.append(_input_view(row))
    audit(db, "TASK_INPUTS_UPLOADED", "task", task_id, actor_id=principal.user_id, project_id=task.project_id,
          metadata={"accepted": sum(r["status"] == "ACCEPTED" for r in results), "rejected":
                    sum(r["status"] == "REJECTED" for r in results)})
    db.commit()
    return results


class TaggedFiles(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=20)


@router.post("/tasks/{task_id}/inputs/tagged", status_code=201)
def tag_repository_files(task_id: str, body: TaggedFiles,
                         principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "MEMBER")),
                         db: Session = Depends(get_db)):
    """@-tagged repository files: recorded as explicit inputs so analysis and the agents' context start there."""
    task = task_in_scope(db, principal, task_id)
    known = set(db.scalars(select(RepositoryIndexFile.normalized_path).where(
        RepositoryIndexFile.project_id == task.project_id, RepositoryIndexFile.normalized_path.in_(body.paths))))
    rows = []
    for path in dict.fromkeys(body.paths):
        row = TaskInput(task_id=task_id, project_id=task.project_id, input_kind="REPOSITORY_FILE",
                        repository_path=path, source_actor_id=principal.user_id,
                        status="ACCEPTED" if path in known else "REJECTED",
                        rejection_reason=None if path in known else "not in the project's code index")
        db.add(row)
        db.flush()
        rows.append(_input_view(row))
    db.commit()
    return rows


@router.get("/tasks/{task_id}/inputs")
def list_inputs(task_id: str, principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")),
                db: Session = Depends(get_db)):
    task_in_scope(db, principal, task_id)
    rows = db.scalars(select(TaskInput).where(TaskInput.task_id == task_id).order_by(TaskInput.created_at)).all()
    return [_input_view(r) for r in rows]


def tagged_paths(db: Session, task_id: str) -> list[str]:
    return list(db.scalars(select(TaskInput.repository_path).where(
        TaskInput.task_id == task_id, TaskInput.input_kind == "REPOSITORY_FILE", TaskInput.status == "ACCEPTED")))


_INDEXING: set[str] = set()


def _index_in_background(project_id: str, user_id: str) -> None:
    from .context_service import index_repository
    from .database import SessionLocal

    try:
        with SessionLocal() as db:
            index_repository(db, project_id, actor_type="USER", actor_id=user_id)
            db.commit()
    except Exception:
        import logging

        logging.getLogger("st_app.index").warning("background index of project %s failed", project_id,
                                                  exc_info=True)
    finally:
        _INDEXING.discard(project_id)


def ensure_indexed(db: Session, background: BackgroundTasks, project_id: str, user_id: str) -> bool:
    """Start indexing a connected project that has no index yet. Returns True while indexing is under way."""
    if project_id in _INDEXING:
        return True
    project = db.get(Project, project_id)
    has_index = db.scalar(select(RepositoryIndexFile.index_file_id)
                          .where(RepositoryIndexFile.project_id == project_id).limit(1)) is not None
    if has_index or project is None or not project.repository_path or not project.is_authorized:
        return False
    _INDEXING.add(project_id)
    background.add_task(_index_in_background, project_id, user_id)
    return True


@router.get("/projects/{project_id}/files")
def search_files(project_id: str, background: BackgroundTasks, q: str = "", limit: int = 20,
                 principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")),
                 db: Session = Depends(get_db)):
    """Paths and symbols for @ autocomplete, from the project's code index. A connected project without an
    index starts indexing here, so tagging works without a separate step (``indexing: true`` until done)."""
    from .context_models import CodeSymbol

    indexing = ensure_indexed(db, background, project_id, principal.user_id)
    term = q.strip().lower()[:200]
    limit = max(1, min(limit, 50))
    files = select(RepositoryIndexFile.normalized_path).where(RepositoryIndexFile.project_id == project_id)
    if term:
        files = files.where(func.lower(RepositoryIndexFile.normalized_path).contains(term))
    paths = list(dict.fromkeys(db.scalars(files.order_by(func.length(RepositoryIndexFile.normalized_path))
                                          .limit(limit * 3))))[:limit]
    symbols: list[dict] = []
    if term:
        rows = db.execute(select(CodeSymbol.name, CodeSymbol.kind, CodeSymbol.path).where(
            CodeSymbol.project_id == project_id,
            or_(func.lower(CodeSymbol.name).startswith(term), func.lower(CodeSymbol.qualname).contains(term)))
            .limit(limit)).all()
        symbols = [{"name": n, "kind": k, "path": p} for n, k, p in rows]
    return {"files": paths, "symbols": symbols, "indexing": indexing}


# ------------------------------------------------------------------ explicit agent run (@agent / /tool)
class AgentRunIn(BaseModel):
    role: str | None = Field(default=None, pattern="^(CONTEXT_CURATOR|REVIEWER|TESTER|IMPLEMENTER|PLANNER|DOC_GENERATOR)$")
    agent_name: str | None = Field(default=None, max_length=128)  # a custom agent, by name
    instruction: str = Field(min_length=3, max_length=4000)


@router.post("/tasks/{task_id}/agent-runs", status_code=201)
def request_agent_run(task_id: str, body: AgentRunIn,
                      principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "MEMBER")),
                      db: Session = Depends(get_db)):
    """Ask one agent role to do one thing on this task. It becomes a one-step plan, so every normal gate still
    applies: an approved requirement and PRE snapshot, a task-scoped grant, budgets, verification and review.
    Read-only roles get no write paths; IMPLEMENTER may only write the task's tagged or located files."""
    from .agent_catalog import select_agent
    from .harness import HarnessError, TaskSpec, activate_plan, create_plan
    from .planner import grant_plan_agents

    task = task_in_scope(db, principal, task_id)
    if principal.role == "MEMBER" and task.user_id != principal.user_id:
        raise HTTPException(403, "members can direct agents only on their own tasks")
    if body.agent_name:
        from .identity_models import AgentIdentity

        wanted = body.agent_name.lower().replace(" ", "-")  # the composer writes "My Agent" as @agent:My-Agent
        named = db.scalar(select(AgentIdentity).where(
            AgentIdentity.project_id == task.project_id, AgentIdentity.status == "ACTIVE",
            func.lower(func.replace(AgentIdentity.agent_name, " ", "-")) == wanted))
        if named is None:
            raise HTTPException(404, f"no active agent named {body.agent_name!r} in this project")
        if named.agent_type not in ("CONTEXT_CURATOR", "REVIEWER", "TESTER", "IMPLEMENTER", "PLANNER",
                                    "DOC_GENERATOR"):
            raise HTTPException(409, "that agent's role cannot be asked directly")
        body.role, agent_id = named.agent_type, named.agent_id
    elif body.role:
        agent_id = select_agent(db, task.project_id, body.role, principal.user_id)
    else:
        raise HTTPException(422, "name a role (@agent:TESTER) or a custom agent (@agent:my-agent)")
    assert body.role is not None
    writes: tuple[str, ...] = ()
    if body.role == "IMPLEMENTER":
        writes = tuple(tagged_paths(db, task_id)[:5])
        if not writes:
            raise HTTPException(409, "tag the files the implementer may change with @path first")
    tools = {"CONTEXT_CURATOR": ("read_file", "search_files", "index_search", "find_symbol", "find_references",
                                 "recall", "remember"),
             "REVIEWER": ("read_file", "inspect_diff", "index_search", "recall", "remember"),
             "TESTER": ("read_file", "run_tests", "recall"),
             "PLANNER": ("read_file", "index_search", "recall"),
             "DOC_GENERATOR": ("read_file", "index_search", "recall"),
             "IMPLEMENTER": ("read_file", "apply_patch", "run_tests", "index_search", "recall", "remember")}[body.role]
    spec = TaskSpec(task_key=f"ask-{body.role.lower()}", title=f"{body.role.title()}: {body.instruction[:80]}",
                    task_type="IMPLEMENTATION" if writes else "ANALYSIS", role=body.role,
                    objective=body.instruction, owner_type="AGENT", owner_id=agent_id,
                    write_paths=writes, allowed_tools=tools,
                    verification={"command": "python -c pass"} if writes else {},
                    acceptance_criteria=("AC-01",))
    try:
        plan = create_plan(db, task_id, [spec], created_by_user_id=principal.user_id,
                           actor_role=principal.role or "MEMBER")
        grant_plan_agents(db, plan, [spec], principal.user_id)
        activate_plan(db, plan.plan_id, actor_id=principal.user_id)
    except HarnessError as error:
        db.rollback()
        raise HTTPException(409 if error.status == 409 else error.status, f"{error.code}: {error}") from error
    db.commit()
    return {"plan_id": plan.plan_id, "role": body.role, "agent_id": agent_id, "write_paths": list(writes)}


# ------------------------------------------------------------------ feedback
FEEDBACK_TARGETS = ("CHAT_REPLY", "SPEC", "DOCUMENT", "PLAN_TASK", "AGENT_STEP", "TASK")
FEEDBACK_CATEGORIES = ("WRONG", "INCOMPLETE", "BROKE_SOMETHING", "TOO_SLOW", "UNSAFE", "OTHER")


class FeedbackIn(BaseModel):
    target_type: str = Field(pattern="^(" + "|".join(FEEDBACK_TARGETS) + ")$")
    target_id: str | None = Field(default=None, max_length=64)
    category: str = Field(pattern="^(" + "|".join(FEEDBACK_CATEGORIES) + ")$")
    severity: str = Field(default="MEDIUM", pattern="^(LOW|MEDIUM|HIGH)$")
    reason: str = Field(min_length=3, max_length=4000)
    model_call_id: str | None = Field(default=None, max_length=36)
    agent_run_id: str | None = Field(default=None, max_length=36)
    plan_task_id: str | None = Field(default=None, max_length=36)


def _feedback_view(row: FeedbackEvent) -> dict:
    return {k: getattr(row, k) for k in ("feedback_id", "project_id", "task_id", "target_type", "target_id",
                                         "model_call_id", "agent_run_id", "plan_task_id", "actor_id", "category",
                                         "severity", "reason", "disposition", "created_at", "resolved_at")}


@router.post("/tasks/{task_id}/feedback", status_code=201)
def give_feedback(task_id: str, body: FeedbackIn,
                  principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")),
                  db: Session = Depends(get_db)):
    """Any project member, viewers included, can mark agent output as not satisfactory and say why."""
    task = task_in_scope(db, principal, task_id)
    row = FeedbackEvent(project_id=task.project_id, task_id=task_id, actor_id=principal.user_id,
                        **body.model_dump())
    db.add(row)
    db.flush()
    audit(db, "FEEDBACK_GIVEN", "feedback", row.feedback_id, actor_id=principal.user_id, project_id=task.project_id,
          metadata={"target_type": body.target_type, "category": body.category, "severity": body.severity})
    db.commit()
    return _feedback_view(row)


@router.post("/projects/{project_id}/conversation-feedback", status_code=201)
def give_chat_feedback(project_id: str, body: FeedbackIn,
                       principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")),
                       db: Session = Depends(get_db)):
    """Feedback on a chat reply that belongs to no task."""
    if db.get(Project, project_id) is None:
        raise HTTPException(404, "project not found")
    row = FeedbackEvent(project_id=project_id, task_id=None, actor_id=principal.user_id, **body.model_dump())
    db.add(row)
    db.commit()
    return _feedback_view(row)


@router.get("/projects/{project_id}/feedback")
def list_feedback(project_id: str, task_id: str | None = None,
                  principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")),
                  db: Session = Depends(get_db)):
    stmt = select(FeedbackEvent).where(FeedbackEvent.project_id == project_id)
    if task_id:
        stmt = stmt.where(FeedbackEvent.task_id == task_id)
    if "resolveFeedback" not in CAPABILITIES[principal.role or "VIEWER"]:
        stmt = stmt.where(FeedbackEvent.actor_id == principal.user_id)  # others see their own
    return [_feedback_view(r) for r in db.scalars(stmt.order_by(FeedbackEvent.created_at.desc()).limit(500))]


class ResolveIn(BaseModel):
    disposition: str = Field(pattern="^(ACCEPTED|REJECTED|FIXED)$")
    note: str | None = Field(default=None, max_length=2000)


@router.post("/projects/{project_id}/feedback/{feedback_id}/resolve")
def resolve_feedback(project_id: str, feedback_id: str, body: ResolveIn,
                     principal: Principal = Depends(require_project_role("OWNER", "ADMIN")),
                     db: Session = Depends(get_db)):
    row = db.get(FeedbackEvent, feedback_id)
    if row is None or row.project_id != project_id:
        raise HTTPException(404, "feedback not found")
    row.disposition, row.resolved_at = body.disposition, utcnow()
    db.add(FeedbackResolution(feedback_id=feedback_id, resolver_id=principal.user_id,
                              disposition=body.disposition, note=body.note))
    db.commit()
    return _feedback_view(row)
