import functools
import hashlib
import logging
import os
import re
import subprocess
import threading
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import (
    DataError,
    IntegrityError,
    NoResultFound,
    OperationalError,
    SQLAlchemyError,
)
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.orm import Session

from .artifact_routes import router as artifact_router
from .context_routes import router as context_router
from .core_llm import (
    ModelContext,
    local_model_key,
    task_evaluator,
)
from .database import get_db, verify_migrations
from .evaluation import evaluate_execution
from .generation_routes import router as generation_router
from .harness_routes import router as harness_router
from .notifications import router as notifications_router
from .quality_routes import router as quality_router
from .review_routes import router as review_router
from .role_ops_routes import router as role_ops_router
from .services_control import router as services_router
from .services_control import stop_all as stop_local_services
from .snapshot_routes import router as snapshot_router
from .snapshots import manifest_hash as snapshot_manifest_hash
from .telemetry_routes import router as telemetry_router
from .threads import router as threads_router


async def evaluate_task_with_ollama(requirement, manifest, tool_evidence, *, ctx: ModelContext):
    """Advisory, metered task evaluator (replaceable in tests)."""
    return await task_evaluator(ctx)(requirement, manifest, tool_evidence)
from . import doc_service, spec_service
from .authz import (
    Principal,
    current_principal,
    enforce_core_access,
    require_project_role,
    retired_router,
    visible_project_ids,
)
from .cancellation import RunCancelled, RunIdMiddleware
from .core_pool import router as core_pool_router
from .identity import IdentityError, active_membership, add_owner_membership
from .identity_routes import router as identity_router
from .models import (
    AcceptanceCriterion,
    ChangeManifest,
    ChangeManifestEntry,
    Claim,
    ClaimAppeal,
    ClaimEvaluation,
    ClaimInteraction,
    ClarificationAnswer,
    ClarificationQuestion,
    ContextSnapshot,
    ContextSnapshotItem,
    CriterionEvaluation,
    EvaluationRun,
    Finding,
    HarnessHandoff,
    InsurancePool,
    Investigation,
    MemoryEntry,
    PolicyVersion,
    PoolLedgerEntry,
    PricingRate,
    PricingSchedule,
    Project,
    ProjectContextItem,
    ProjectDocument,
    ProjectSnapshot,
    Requirement,
    RequirementFinding,
    RequirementPostSnapshot,
    RequirementSourceSnapshot,
    RequirementsReview,
    RequirementTransition,
    RequirementVersion,
    Task,
    ToolMutation,
    ToolOperationAudit,
    UserAccount,
    Wallet,
    WalletLedgerEntry,
    WorkflowExecution,
)
from .pool.auth import PoolError
from .pool.routes import router as pool_router
from .repo_analysis import RepoAnalysisError, analyze_repository
from .reports import router as reports_router
from .schemas import (
    ApprovalRequest,
    ClaimEvaluationOut,
    ClaimOut,
    ClarificationAnswerCreate,
    ClarificationQuestionCreate,
    ContextClassificationUpdate,
    ContextSnapshotOut,
    EvaluationRequest,
    InsuranceDashboardOut,
    InsurancePoolSummaryOut,
    ProjectCreate,
    ProjectOut,
    RejectionCreate,
    RequirementDraft,
    RequirementFindingCreate,
    RequirementVersionOut,
    ReviewReevaluateRequest,
    RoutingOut,
    RoutingRequest,
    SuccessorVersionCreate,
    TaskCreate,
    TaskOut,
    ToolExecutionRequest,
)
from .services import (
    analyze_requirement_text,
    assess_readiness,
    build_requirement_source_snapshot,
    canonical_json_hash,
    canonical_requirement_hash,
    core_evidence_hash,
    fixed_route,
    git_repository_state,
    is_explicitly_approved_r2_requirement_version,
    latest_requirement_versions_for_task,
    manifest_hash,
    sha256_bytes,
    snapshot_directory,
)
from .tools import TOOL_REGISTRY, execute_tool
from .workspace_routes import router as workspace_router


@asynccontextmanager
async def lifespan(_app: FastAPI):
    verify_migrations()
    from .database import SessionLocal
    from .deployment import verify_deployment
    with SessionLocal() as db:
        verify_deployment(db)
    from .mailer import warn_if_misconfigured
    warn_if_misconfigured()
    yield
    stop_local_services()

app = FastAPI(
    title="Secure Token (ST)", version="2.0", lifespan=lifespan,
    # Every route authenticates and resolves project scope server-side (child 02/14).
    dependencies=[Depends(enforce_core_access)],
)
@app.exception_handler(HTTPException)
async def http_exception_handler(_request: Request, exc: HTTPException):
    return JSONResponse({"detail": f"Error:{exc.detail}"}, status_code=exc.status_code)


@app.exception_handler(NoResultFound)
async def not_found_handler(_request: Request, _exc: NoResultFound):
    # Session.get_one() on an id that does not exist (or is not visible under RLS): never a 500
    return JSONResponse({"detail": "Error:NOT_FOUND", "code": "NOT_FOUND"}, status_code=404)


@app.exception_handler(IntegrityError)
async def conflict_handler(_request: Request, _exc: IntegrityError):
    # Two users (or a double-click) racing the same unique key: a clear 409, never a 500 or SQL text
    return JSONResponse({"detail": "Error:CONFLICT: this changed at the same time elsewhere; reload and retry",
                         "code": "CONFLICT"}, status_code=409)


@app.exception_handler(RequestValidationError)
async def validation_handler(_request: Request, exc: RequestValidationError):
    """FastAPI's default echoes the raw input back; input with a lone surrogate (\ud800) then cannot be encoded
    and the 422 became a 500. Return the location, message and type only, ASCII-escaped."""
    import json as _json

    from fastapi.responses import Response

    errors = [{"loc": list(e.get("loc", ())), "msg": str(e.get("msg", "")), "type": str(e.get("type", ""))}
              for e in exc.errors()]
    first = errors[0] if errors else {"loc": [], "msg": "invalid request"}
    where = ".".join(str(p) for p in first["loc"] if p != "body")
    message = f"{where}: {first['msg']}" if where else first["msg"]
    return Response(_json.dumps({"detail": errors, "code": "VALIDATION_FAILED", "message": message},
                                ensure_ascii=True, default=str), status_code=422,
                    media_type="application/json")


@app.exception_handler(DataError)
async def bad_value_handler(_request: Request, _exc: DataError):
    # A value the database cannot store or compare (NUL byte, out-of-range number): the client's input, not a 500
    return JSONResponse({"detail": "Error:INVALID_VALUE: a value in the request is not valid",
                         "code": "INVALID_VALUE"}, status_code=422)


@app.exception_handler(OperationalError)
@app.exception_handler(PoolTimeoutError)
async def database_unavailable_handler(_request: Request, _exc: Exception):
    # Database down, restarting, or every pooled connection busy: tell the client to retry, never a bare 500
    return JSONResponse({"detail": "Error:DATABASE_UNAVAILABLE: the service is busy or restarting; retry shortly",
                         "code": "DATABASE_UNAVAILABLE"}, status_code=503, headers={"Retry-After": "5"})


@app.exception_handler(IdentityError)
async def identity_exception_handler(_request: Request, exc: IdentityError):
    return JSONResponse({"detail": f"Error:{exc.code}", "code": exc.code, "message": exc.message},
                        status_code=exc.status)


@app.exception_handler(PoolError)
async def pool_exception_handler(_request: Request, exc: PoolError):
    return JSONResponse({"detail": f"Error:{exc.code}", "code": exc.code, "message": exc.message},
                        status_code=exc.status, headers=exc.headers)


app.include_router(identity_router)
app.include_router(reports_router)
app.include_router(pool_router)
app.include_router(core_pool_router)
app.include_router(telemetry_router)
app.include_router(context_router)
app.include_router(harness_router)
app.include_router(quality_router)
app.include_router(snapshot_router)
app.include_router(review_router)
app.include_router(artifact_router)
app.include_router(workspace_router)
app.include_router(threads_router)
app.include_router(services_router)
app.include_router(role_ops_router)
app.include_router(generation_router)
app.include_router(retired_router)
app.include_router(notifications_router)


@app.exception_handler(RunCancelled)
async def _stopped(_request, _exc: RunCancelled):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=409, content={"detail": "STOPPED: you stopped this run; nothing was saved"})


app.add_middleware(RunIdMiddleware)  # stop buttons: the request's X-ST-Run-Id (cancellation.py)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _may_act(db: Session, project_id: str, user_id: str, task_owner_id: str | None = None) -> bool:
    """Project mutation rule shared by every legacy handler (mirrors authz.enforce_core_access).

    OWNER/ADMIN may act on any task in the project; MEMBER only on their own tasks; VIEWER never. REVIEWER is
    refused here: the middleware lets REVIEWER reach only the review routes, which check with ``_may_review``.
    """
    membership = active_membership(db, project_id, user_id)
    if membership is None or membership.role in ("VIEWER", "REVIEWER"):
        return False
    return membership.role in ("OWNER", "ADMIN") or task_owner_id in (None, user_id)



def _may_review(db: Session, project_id: str, user_id: str, task_owner_id: str | None = None) -> bool:
    """Approve or reject a spec: anyone who may act on the task, plus the project's REVIEWERs."""
    membership = active_membership(db, project_id, user_id)
    return (membership is not None and membership.role == "REVIEWER") or \
        _may_act(db, project_id, user_id, task_owner_id)


def require_version_owner(db: Session, version: RequirementVersion, user_id: str, role: str) -> None:
    requirement = db.get(Requirement, version.requirement_id)
    if requirement is None:
        raise HTTPException(404, "requirement not found")
    task = db.get(Task, requirement.task_id)
    if task is None:
        raise HTTPException(404, "task not found")
    project = db.get(Project, task.project_id)
    if project is None:
        raise HTTPException(404, "project not found")
    if not _may_act(db, project.project_id, user_id):
        raise HTTPException(403, f"{role} does not own the task project")


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "baseline": "2.0"}


@app.get("/api/health/ready")
def ready() -> JSONResponse:
    """Readiness for load balancers: 200 only when the database answers."""
    from .database import engine

    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("SELECT 1")
    except SQLAlchemyError:
        return JSONResponse({"status": "unavailable", "database": "down"}, status_code=503)
    return JSONResponse({"status": "ready", "database": "ok"})


@app.get("/api/tools/registry")
def tool_registry():
    return {"tools": list(TOOL_REGISTRY.values())}


class ProjectToolIn(BaseModel):
    tool_name: str = Field(min_length=1, max_length=64)
    arguments: dict = Field(default_factory=dict)


@app.post("/api/v1/projects/{project_id}/tools/execute")
def execute_project_read_tool(project_id: str, payload: ProjectToolIn,
                              principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "MEMBER",
                                                                                  "REVIEWER")),
                              db: Session = Depends(get_db)):
    """`/tool read_file {...}` typed in the workspace thread: read-only tools on the project repository."""
    from .tools import ToolError, run_project_read_tool

    try:
        return run_project_read_tool(db, project_id, payload.tool_name, payload.arguments)
    except ToolError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/tools/execute")
def execute_coding_agent_tool(payload: ToolExecutionRequest, db: Session = Depends(get_db)):
    task = db.get(Task, payload.task_id)
    if not task:
        raise HTTPException(404, "task not found")
    project = db.get(Project, task.project_id)
    if not project:
        raise HTTPException(404, "project not found")
    if not _may_act(db, project.project_id, payload.user_id, task.user_id):
        raise HTTPException(403, "user does not own the task project")

    execution: WorkflowExecution | None = None
    if payload.execution_id:
        execution = db.get(WorkflowExecution, payload.execution_id)
        if not execution:
            raise HTTPException(404, "workflow execution not found")
        if execution.task_id != payload.task_id:
            raise HTTPException(409, "execution does not belong to the task")
    from .tools import READ_TOOL_NAMES

    read_only = payload.tool_name in READ_TOOL_NAMES and payload.execution_id is None
    requirement_versions = latest_requirement_versions_for_task(db, payload.task_id)
    # Reading the code is always allowed to the task's people; changing it needs the approved requirement.
    if not read_only and (not requirement_versions or not all(
        is_explicitly_approved_r2_requirement_version(db, payload.task_id, version)
        for version in requirement_versions
    )):
        raise HTTPException(409, "tool execution requires the current approved R2 requirement version")
    current_version_ids = {
        version.requirement_version_id for version in requirement_versions or []
    }
    if execution is not None and execution.state in {"COMPLETED", "FAILED", "CANCELLED"}:
        raise HTTPException(409, f"cannot execute tool on {execution.state.lower()} workflow execution")
    if execution is not None and execution.requirement_version_id not in current_version_ids:
        raise HTTPException(409, "execution is not bound to the current approved R2 requirement version")
    try:
        return execute_tool(
            db,
            payload.task_id,
            payload.user_id,
            payload.tool_name,
            payload.arguments,
            payload.execution_id,
        )
# ...
    except HTTPException:
        raise
    except (ValueError, ValidationError) as exc:
        raise HTTPException(422, str(exc)) from exc



@app.post("/api/tasks/{task_id}/checks/run")
def run_declared_checks(task_id: str, principal: Principal = Depends(current_principal),
                        db: Session = Depends(get_db)):
    """Run every command check declared on the approved requirement, through the sandboxed tool path, so the
    evaluation finds their results. File checks need no run: they are read from the snapshots."""
    from .evaluation import CommandCheck, parse_checks

    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(404, "task not found")
    versions = latest_requirement_versions_for_task(db, task_id)
    if not versions or not all(is_explicitly_approved_r2_requirement_version(db, task_id, v) for v in versions):
        raise HTTPException(409, "approve the requirement first: checks are part of what is approved")
    try:
        declared = parse_checks(versions[0].formal_spec_json)
    except ValueError as exc:
        raise HTTPException(422, f"the declared checks are malformed: {exc}") from exc
    results = []
    for code, checks in declared.items():
        for check in checks:
            if not isinstance(check, CommandCheck):
                continue
            try:
                out = execute_coding_agent_tool(ToolExecutionRequest(
                    task_id=task_id, user_id=principal.user_id, tool_name=check.tool_name,
                    arguments=check.arguments), db)
                output = out.get("output") if isinstance(out, dict) else None
                exit_code = output.get("exit_code") if isinstance(output, dict) else None
                results.append({"criterion_code": code, "tool_name": check.tool_name, "arguments": check.arguments,
                                "status": out.get("status") if isinstance(out, dict) else None,
                                "exit_code": exit_code, "error": None})
            except HTTPException as exc:
                results.append({"criterion_code": code, "tool_name": check.tool_name, "arguments": check.arguments,
                                "status": "REFUSED", "exit_code": None, "error": str(exc.detail)})
    if not results:
        raise HTTPException(409, "no command checks are declared on the approved requirement")
    return {"task_id": task_id, "results": results}


@app.get("/api/tasks/{task_id}/tool-operations")
def list_tool_operations(task_id: str, user_id: str, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(404, "task not found")
    project = db.get(Project, task.project_id)
    if not project or not _may_act(db, project.project_id, user_id, task.user_id):
        raise HTTPException(403, "user does not own the task project")
    operations = db.scalars(
        select(ToolOperationAudit).where(
            ToolOperationAudit.task_id == task_id
        ).order_by(ToolOperationAudit.created_at.asc())
    ).all()
    return operations




@app.post("/api/projects", response_model=ProjectOut, status_code=201)
def create_project(payload: ProjectCreate, db: Session = Depends(get_db)):
    if not db.get(UserAccount, payload.owner_user_id):
        raise HTTPException(404, "user not found")
    from .identity import may_create_project

    if not may_create_project(db, payload.owner_user_id):
        raise HTTPException(403, {"code": "ORG_OWNER_ONLY",
                                  "message": "only the organization owner creates projects; ask them to add you"})
    repository_path = payload.repository_path
    if payload.repository_url:
        if not payload.is_authorized:
            raise HTTPException(403, "authorize repository access before connecting the URL")
        repository_path = _clone_public_repository(payload.repository_url)
    else:
        try:
            resolved = Path(repository_path or "").expanduser().resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise HTTPException(422, "local repository path does not exist or cannot be resolved") from exc
        if not resolved.is_dir():
            raise HTTPException(422, "local repository path must be a directory")
        repository_path = str(resolved)
    project = Project(
        owner_user_id=payload.owner_user_id,
        name=payload.name.strip(),
        repository_path=repository_path,
        is_authorized=payload.is_authorized,
    )
    db.add(project)
    db.flush()
    add_owner_membership(db, project, payload.owner_user_id)  # creator is OWNER, same transaction
    db.commit()
    db.refresh(project)
    return project


def _clone_public_repository(repository_url: str) -> str:
    """Clone an explicitly authorized public HTTPS repository into an app-owned folder."""
    try:
        parsed = urlsplit(repository_url.strip())
        parsed_port = parsed.port
    except ValueError as exc:
        raise HTTPException(422, "repository URL is malformed") from exc
    allowed_hosts = {"github.com", "gitlab.com", "bitbucket.org"}
    if (
        parsed.scheme != "https"
        or parsed.hostname not in allowed_hosts
        or parsed.username is not None
        or parsed.password is not None
        or parsed_port is not None
        or parsed.query
        or parsed.fragment
    ):
        raise HTTPException(422, "use a public HTTPS GitHub, GitLab, or Bitbucket repository URL without credentials")
    segments = [part for part in parsed.path.strip("/").split("/") if part]
    if len(segments) < 2 or any(part in {".", ".."} for part in segments):
        raise HTTPException(422, "repository URL must include its owner/group and repository name")
    if parsed.hostname in {"github.com", "bitbucket.org"} and len(segments) != 2:
        raise HTTPException(422, "use the repository root URL, not a branch, file, or subdirectory link")
    remote = urlunsplit(("https", parsed.hostname, "/" + "/".join(segments), "", ""))
    safe_slug = re.sub(r"[^A-Za-z0-9._-]+", "-", "-".join(segments)).strip("-.")[:80] or "repository"
    project_root = Path(__file__).resolve().parents[2]
    repository_root = Path(os.getenv("ST_REPOSITORY_ROOT", str(project_root / ".st_repositories"))).expanduser().resolve()
    destination = (repository_root / f"{safe_slug}-{hashlib.sha256(remote.encode()).hexdigest()[:12]}").resolve()
    if not destination.is_relative_to(repository_root):
        raise HTTPException(422, "repository destination is outside the configured checkout directory")
    if destination.exists():
        state = git_repository_state(destination)
        if (state.get("remote_url") or "").rstrip("/").removesuffix(".git") != remote.rstrip("/").removesuffix(".git"):
            raise HTTPException(409, "the managed checkout folder for this URL holds a different or broken repository; "
                                     f"delete {destination} and try again")
        return str(destination)
    try:
        repository_root.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            ["git", "clone", "--depth", "1", remote, str(destination)],
            capture_output=True, text=True, timeout=300, check=False,
        )
    except FileNotFoundError as exc:
        raise HTTPException(503, "Git is not installed or is unavailable to the application") from exc
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(504, "repository checkout timed out; check the URL and network connection") from exc
    except OSError as exc:
        raise HTTPException(422, f"repository checkout folder is not usable: {exc.strerror or exc}") from exc
    if result.returncode != 0:
        safe_error = (result.stderr or result.stdout or "Git clone failed").strip()[-1200:]
        raise HTTPException(422, f"repository checkout failed: {safe_error}")
    return str(destination)


@app.get("/api/projects", response_model=list[ProjectOut])
def list_projects(principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    return db.scalars(select(Project).where(Project.project_id.in_(visible_project_ids(db, principal)))).all()


@app.post("/api/tasks", response_model=TaskOut, status_code=201)
def create_task(payload: TaskCreate, db: Session = Depends(get_db)):
    project = db.get(Project, payload.project_id)
    if not project:
        raise HTTPException(404, "project not found")
    user = db.get(UserAccount, payload.user_id)
    if not user:
        raise HTTPException(404, "user not found")
    if not _may_act(db, project.project_id, payload.user_id):
        raise HTTPException(403, "user does not own the project")
    if not project.is_authorized:
        raise HTTPException(403, "connect and authorize the repository before submitting a task")
    # Prepare the source snapshot before writing the task. A missing repository path
    # is tolerated: snapshot_directory records an empty "missing" snapshot so the task
    # and review can still be generated from the prompt alone.
    task = Task(task_id=str(uuid4()), **payload.model_dump())
    source_snapshot = build_requirement_source_snapshot(task, project)
    db.add(task)
    db.flush()
    db.add(source_snapshot)
    db.commit()
    db.refresh(task)
    return task


@app.get("/api/tasks", response_model=list[TaskOut])
def list_tasks(principal: Principal = Depends(current_principal), db: Session = Depends(get_db)):
    return db.scalars(select(Task).where(Task.project_id.in_(visible_project_ids(db, principal)))
                      .order_by(Task.created_at.desc())).all()


class ConversationIn(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    task_id: str | None = None


@app.post("/api/v1/projects/{project_id}/conversation")
async def workspace_conversation(project_id: str, payload: ConversationIn, db: Session = Depends(get_db)):
    """Casual messages and questions get a chat reply; work requests answer {"mode": "task"} and go to intake."""
    from . import conversation
    from .intent import is_conversational

    if db.get(Project, project_id) is None:
        raise HTTPException(404, "project not found")
    if not is_conversational(payload.message):
        return {"mode": "task"}
    return await conversation.respond(db, project_id=project_id, message=payload.message, task_id=payload.task_id)


@app.get("/api/tasks/{task_id}/documents")
def list_project_documents(task_id: str, actor_user_id: str, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    project = db.get(Project, task.project_id) if task else None
    if not task or not project:
        raise HTTPException(404, "task not found")
    assert task is not None and project is not None
    if not _may_act(db, project.project_id, actor_user_id, task.user_id):
        raise HTTPException(403, "actor does not own this task")
    review = db.scalars(select(RequirementsReview).where(RequirementsReview.task_id == task_id,
        RequirementsReview.state == "ACCEPTED").order_by(RequirementsReview.version_no.desc())).first()
    if not review:
        return []
    return db.scalars(select(ProjectDocument).where(ProjectDocument.review_id == review.review_id)
                      .order_by(ProjectDocument.created_at.asc())).all()


@app.get("/api/tasks/{task_id}/harness/handoff")
def get_harness_handoff(task_id: str, actor_user_id: str, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    project = db.get(Project, task.project_id) if task else None
    if not task or not project:
        raise HTTPException(404, "task not found")
    assert task is not None and project is not None
    if not _may_act(db, project.project_id, actor_user_id, task.user_id):
        raise HTTPException(403, "actor does not own this task")
    handoff = db.scalars(select(HarnessHandoff).where(HarnessHandoff.task_id == task_id)
                         .order_by(HarnessHandoff.created_at.desc())).first()
    if not handoff:
        return None
    return {"handoff_id": handoff.handoff_id, "status": handoff.status,
            "package_sha256": handoff.package_sha256, "created_at": handoff.created_at}


@app.post("/api/tasks/{task_id}/requirements", response_model=RequirementVersionOut)
def create_requirement(task_id: str, payload: RequirementDraft, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(404, "task not found")
    requirement = db.scalars(
        select(Requirement).where(Requirement.task_id == task_id)
    ).first()
    if requirement is None:
        requirement = Requirement(
            task_id=task_id,
            stable_identifier=f"REQ-{task_id[:8].upper()}",
            title=payload.title,
        )
        db.add(requirement)
        db.flush()
    else:
        latest = db.scalars(
            select(RequirementVersion).where(
                RequirementVersion.requirement_id == requirement.requirement_id
            ).order_by(RequirementVersion.version_no.desc())
        ).first()
        if latest and latest.approval_state == "APPROVED":
            raise HTTPException(409, "use the successor-version endpoint to modify an approved requirement")
    existing = db.scalars(
        select(RequirementVersion).where(RequirementVersion.requirement_id == requirement.requirement_id)
    ).all()
    version_no = len(existing) + 1
    priority = "M"
    criteria_json = payload.acceptance_criteria
    requirement_hash = canonical_requirement_hash(
        payload.title,
        payload.description,
        priority,
        payload.formal_spec_json,
        payload.assumptions_json,
        criteria_json,
    )
    version = RequirementVersion(
        requirement_id=requirement.requirement_id,
        version_no=version_no,
        readiness_state=payload.readiness_state,
        approval_state="PENDING",
        description=payload.description,
        formal_spec_json=payload.formal_spec_json,
        assumptions_json=payload.assumptions_json,
        requirement_hash=requirement_hash,
    )
    db.add(version)
    db.flush()
    for finding_data in analyze_requirement_text(
        payload.description,
        payload.formal_spec_json,
        criteria_json,
    ):
        finding = RequirementFinding(
            requirement_version_id=version.requirement_version_id,
            **finding_data,
        )
        db.add(finding)
        db.flush()
        if not finding.resolved:
            db.add(ClarificationQuestion(
                requirement_version_id=version.requirement_version_id,
                finding_id=finding.finding_id,
                question=f"Please clarify: {finding.description}",
                status="OPEN",
            ))
    db.flush()
    for index, criterion in enumerate(criteria_json, start=1):
        db.add(
            AcceptanceCriterion(
                requirement_version_id=version.requirement_version_id,
                criterion_code=criterion.get("criterion_code", f"AC-{index}"),
                description=criterion.get("description", ""),
                criticality=criterion.get("criticality", "MANDATORY"),
            )
        )
    db.flush()
    version.readiness_state = assess_readiness(db, version.requirement_version_id)
    task.state = "ANALYZING"
    db.commit()
    db.refresh(version)
    return version


@app.post("/api/requirements/{version_id}/findings")
def add_requirement_finding(
    version_id: str,
    payload: RequirementFindingCreate,
    db: Session = Depends(get_db),
):
    version = db.get(RequirementVersion, version_id)
    if not version:
        raise HTTPException(404, "requirement version not found")
    assert version is not None
    if version.approval_state == "APPROVED":
        raise HTTPException(409, "approved requirement versions are immutable")
    finding = RequirementFinding(
        requirement_version_id=version_id,
        finding_type=payload.finding_type,
        category=payload.category,
        description=payload.description,
        source_span=payload.source_span,
        resolved=payload.resolved,
        evidence_json=payload.evidence_json,
    )
    db.add(finding)
    db.flush()
    version.readiness_state = assess_readiness(db, version_id)
    db.commit()
    db.refresh(finding)
    return finding


@app.post("/api/requirements/{version_id}/questions")
def add_clarification_question(
    version_id: str,
    payload: ClarificationQuestionCreate,
    db: Session = Depends(get_db),
):
    version = db.get(RequirementVersion, version_id)
    if not version:
        raise HTTPException(404, "requirement version not found")
    assert version is not None
    actor = db.get(UserAccount, payload.actor_user_id)
    if not actor:
        raise HTTPException(404, "clarifying user not found")
    requirement = db.get_one(Requirement, version.requirement_id)
    task = db.get_one(Task, requirement.task_id)
    project = db.get_one(Project, task.project_id)
    if not _may_act(db, project.project_id, payload.actor_user_id, task.user_id):
        raise HTTPException(403, "clarifying user does not own the task project")
    if version.approval_state == "APPROVED":
        raise HTTPException(409, "approved requirement versions are immutable")
    if payload.finding_id:
        finding = db.get(RequirementFinding, payload.finding_id)
        if not finding or finding.requirement_version_id != version_id:
            raise HTTPException(409, "finding does not belong to this requirement version")
    question = ClarificationQuestion(
        requirement_version_id=version_id,
        finding_id=payload.finding_id,
        question=payload.question,
        status="OPEN",
    )
    db.add(question)
    db.flush()
    prior_state = version.readiness_state
    version.readiness_state = "R0"
    db.add(RequirementTransition(
        requirement_version_id=version_id,
        transition_type="CLARIFICATION",
        actor_user_id=payload.actor_user_id,
        prior_state=prior_state,
        resulting_state="R0",
    ))
    db.commit()
    db.refresh(question)
    return question


@app.post("/api/requirements/questions/{question_id}/answers")
def answer_clarification_question(
    question_id: str,
    payload: ClarificationAnswerCreate,
    db: Session = Depends(get_db),
):
    question = db.get(ClarificationQuestion, question_id)
    if not question:
        raise HTTPException(404, "clarification question not found")
    user = db.get(UserAccount, payload.answered_by)
    if not user:
        raise HTTPException(404, "answering user not found")
    version = db.get_one(RequirementVersion, question.requirement_version_id)
    require_version_owner(db, version, payload.answered_by, "answering user")
    if version.approval_state == "APPROVED":
        raise HTTPException(409, "approved requirement versions are immutable")
    prior_readiness = version.readiness_state
    answer = ClarificationAnswer(
        question_id=question_id,
        answer_text=payload.answer_text,
        answered_by_user_id=payload.answered_by,
    )
    db.add(answer)
    question.status = "ANSWERED"
    if question.finding_id:
        finding = db.get(RequirementFinding, question.finding_id)
        if finding:
            finding.resolved = True
    db.flush()
    version.readiness_state = assess_readiness(db, version.requirement_version_id)
    db.add(RequirementTransition(
        requirement_version_id=version.requirement_version_id,
        transition_type="CLARIFICATION",
        actor_user_id=payload.answered_by,
        prior_state=prior_readiness,
        resulting_state=version.readiness_state,
        reason=payload.answer_text,
    ))
    db.commit()
    db.refresh(answer)
    return answer


@app.get("/api/requirements/{version_id}/findings")
def list_requirement_findings(version_id: str, db: Session = Depends(get_db)):
    return db.scalars(
        select(RequirementFinding).where(
            RequirementFinding.requirement_version_id == version_id
        ).order_by(RequirementFinding.created_at.asc())
    ).all()


@app.get("/api/requirements/{version_id}/questions")
def list_clarification_questions(version_id: str, db: Session = Depends(get_db)):
    return db.scalars(
        select(ClarificationQuestion).where(
            ClarificationQuestion.requirement_version_id == version_id
        ).order_by(ClarificationQuestion.created_at.asc())
    ).all()


@app.get("/api/requirements/questions/{question_id}/answers")
def list_clarification_answers(question_id: str, db: Session = Depends(get_db)):
    return db.scalars(
        select(ClarificationAnswer).where(
            ClarificationAnswer.question_id == question_id
        ).order_by(ClarificationAnswer.answered_at.asc())
    ).all()


@app.get("/api/tasks/{task_id}/requirement-versions")
def list_requirement_versions(task_id: str, db: Session = Depends(get_db)):
    requirement = db.scalars(
        select(Requirement).where(Requirement.task_id == task_id)
    ).first()
    if not requirement:
        raise HTTPException(404, "requirement not found")
    return db.scalars(
        select(RequirementVersion).where(
            RequirementVersion.requirement_id == requirement.requirement_id
        ).order_by(RequirementVersion.version_no.asc())
    ).all()


@app.post("/api/requirements/{version_id}/reject", response_model=RequirementVersionOut)
def reject_requirement(
    version_id: str,
    payload: RejectionCreate,
    db: Session = Depends(get_db),
):
    version = db.get(RequirementVersion, version_id)
    if not version:
        raise HTTPException(404, "requirement version not found")
    assert version is not None
    if version.approval_state == "APPROVED":
        raise HTTPException(409, "approved requirement versions are immutable")
    user = db.get(UserAccount, payload.rejected_by)
    if not user:
        raise HTTPException(404, "rejecting user not found")
    rejected_task = db.get_one(Task, db.get_one(Requirement, version.requirement_id).task_id)
    if not _may_review(db, rejected_task.project_id, payload.rejected_by, rejected_task.user_id):
        raise HTTPException(403, "rejecting user may not review this task")
    prior = version.approval_state
    version.approval_state = "REJECTED"
    version.rejected_at = datetime.now(UTC)
    version.rejected_by_user_id = payload.rejected_by
    version.rejection_reason = payload.reason
    db.add(RequirementTransition(
        requirement_version_id=version_id,
        transition_type="REJECTION",
        actor_user_id=payload.rejected_by,
        reason=payload.reason,
        prior_state=prior,
        resulting_state="REJECTED",
    ))
    db.commit()
    db.refresh(version)
    return version


@app.post("/api/requirements/{version_id}/successor", response_model=RequirementVersionOut)
def create_successor_version(
    version_id: str,
    payload: SuccessorVersionCreate,
    db: Session = Depends(get_db),
):
    source = db.get(RequirementVersion, version_id)
    if not source:
        raise HTTPException(404, "requirement version not found")
    actor = db.get(UserAccount, payload.actor_user_id)
    if not actor:
        raise HTTPException(404, "actor user not found")
    if source.approval_state not in {"APPROVED", "REJECTED", "PENDING"}:
        raise HTTPException(409, "invalid source approval state")
    requirement = db.get_one(Requirement, source.requirement_id)
    task = db.get_one(Task, requirement.task_id)
    project = db.get_one(Project, task.project_id)
    if not _may_act(db, project.project_id, payload.actor_user_id, task.user_id):
        raise HTTPException(403, "actor does not own the task project")
    previous_versions = db.scalars(
        select(RequirementVersion).where(
            RequirementVersion.requirement_id == source.requirement_id
        ).order_by(RequirementVersion.version_no.desc())
    ).all()
    successor = RequirementVersion(
        requirement_id=source.requirement_id,
        version_no=(previous_versions[0].version_no + 1),
        readiness_state=payload.readiness_state,
        approval_state="PENDING",
        description=payload.description,
        formal_spec_json=payload.formal_spec_json,
        assumptions_json=payload.assumptions_json,
        requirement_hash=canonical_requirement_hash(
            payload.title,
            payload.description,
            "M",
            payload.formal_spec_json,
            payload.assumptions_json,
            payload.acceptance_criteria,
        ),
        supersedes_version_id=source.requirement_version_id,
    )
    db.add(successor)
    db.flush()
    for index, criterion in enumerate(payload.acceptance_criteria, start=1):
        db.add(AcceptanceCriterion(
            requirement_version_id=successor.requirement_version_id,
            criterion_code=criterion.get("criterion_code", f"AC-{index}"),
            description=criterion.get("description", ""),
            criticality=criterion.get("criticality", "MANDATORY"),
        ))
    db.add(RequirementTransition(
        requirement_version_id=source.requirement_version_id,
        transition_type="SUCCESSOR",
        actor_user_id=payload.actor_user_id,
        reason=payload.reason,
        prior_state=source.approval_state,
        resulting_state="PENDING",
    ))
    db.flush()
    successor.readiness_state = assess_readiness(db, successor.requirement_version_id)
    db.commit()
    db.refresh(successor)
    return successor


@app.post("/api/requirements/{version_id}/approve", response_model=RequirementVersionOut)
def approve_requirement(version_id: str, payload: ApprovalRequest, db: Session = Depends(get_db)):
    version = db.get(RequirementVersion, version_id)
    if not version:
        raise HTTPException(404, "requirement version not found")
    approver = db.get(UserAccount, payload.approved_by)
    if not approver:
        raise HTTPException(404, "approving user not found")
    requirement = db.get_one(Requirement, version.requirement_id)
    task = db.get_one(Task, requirement.task_id)
    project = db.get_one(Project, task.project_id)
    if not _may_review(db, project.project_id, payload.approved_by, task.user_id):
        raise HTTPException(403, "approver may not review this task")
    if version.readiness_state != "R2":
        raise HTTPException(409, "requirement approval requires readiness R2")
    if version.approval_state == "APPROVED":
        raise HTTPException(409, "requirement version is already approved")
    if version.approval_state == "REJECTED":
        raise HTTPException(409, "rejected requirement versions cannot be approved")
    version.approval_state = "APPROVED"
    version.approved_by_user_id = payload.approved_by
    version.approved_at = datetime.now(UTC)
    requirement = db.get_one(Requirement, version.requirement_id)
    task = db.get_one(Task, requirement.task_id)
    task.state = "READY_FOR_EXECUTION"
    db.commit()
    db.refresh(version)
    return version


@app.post("/api/tasks/{task_id}/snapshot", response_model=ContextSnapshotOut)
def create_snapshot(task_id: str, db: Session = Depends(get_db)):
    task = db.get(Task, task_id, with_for_update=True)  # serialize repeated clicks
    if not task:
        raise HTTPException(404, "task not found")
    assert task is not None
    project = db.get(Project, task.project_id)
    if not project or not project.is_authorized:
        raise HTTPException(403, "project is not authorized")
    requirement_versions = latest_requirement_versions_for_task(db, task_id)
    if not requirement_versions:
        raise HTTPException(409, "execution blocked: requirement version is missing")
    if not all(
        is_explicitly_approved_r2_requirement_version(db, task_id, version)
        for version in requirement_versions
    ):
        raise HTTPException(409, "execution blocked: requirement is not approved R2")
    version = requirement_versions[0]
    root_hash, items = snapshot_directory(Path(project.repository_path), project.project_id)
    # Idempotent: the same tree for the same requirement is the same snapshot - one decision, not a stack.
    open_pre = db.scalars(select(ProjectSnapshot).where(
        ProjectSnapshot.task_id == task_id, ProjectSnapshot.snapshot_kind == "PRE",
        ProjectSnapshot.status.in_(("CAPTURED", "AWAITING_APPROVAL", "APPROVED")))).all()
    for existing in open_pre:
        bound = ((existing.manifest_json or {}).get("requirement_document") or {}).get("requirement_version_id")
        if existing.snapshot_hash == root_hash and bound == version.requirement_version_id:
            reused = db.scalar(select(ContextSnapshot).where(
                ContextSnapshot.project_id == project.project_id, ContextSnapshot.root_hash == root_hash)
                .order_by(ContextSnapshot.captured_at.desc()).limit(1))
            if reused is not None:
                db.commit()
                return reused
    for existing in open_pre:
        if existing.status != "APPROVED":
            existing.status, existing.status_reason = "STALE", "superseded by a newer capture"
    git_state = git_repository_state(Path(project.repository_path))
    snapshot = ContextSnapshot(
        project_id=project.project_id,
        root_hash=root_hash,
        git_head=git_state["git_head"],
    )
    db.add(snapshot)
    db.flush()
    for item in items:
        db.add(ContextSnapshotItem(
            context_snapshot_id=snapshot.context_snapshot_id,
            file_path=item["path"],
            sha256=item["sha256"],
            state=item["classification"],
            classification=item["classification"],
            source_uri=str((Path(project.repository_path) / item["path"]).resolve()),
            observed_revision=git_state["git_head"],
            redacted=item["redacted"],
            reason=item["reason"],
        ))
        db.add(ProjectContextItem(
            project_id=project.project_id,
            file_path=item["path"],
            sha256=item["sha256"],
            freshness_state=item["classification"],
            metadata_json={"git_head": git_state["git_head"]},
            classification=item["classification"],
            source_uri=str((Path(project.repository_path) / item["path"]).resolve()),
            source_timestamp=datetime.now(UTC),
            observed_revision=git_state["git_head"],
            redacted=item["redacted"],
            reason=item["reason"],
        ))
    pre = ProjectSnapshot(
        task_id=task_id,
        snapshot_kind="PRE",
        snapshot_hash=root_hash,
        manifest_json={"items": items, "requirement_document": {
            "requirement_version_id": version.requirement_version_id,
            "description": version.description,
            "formal_spec_json": version.formal_spec_json,
            "assumptions_json": version.assumptions_json,
            "acceptance_criteria": [{"criterion_code": criterion.criterion_code,
                                     "description": criterion.description,
                                     "criticality": criterion.criticality}
                                    for criterion in db.scalars(select(AcceptanceCriterion).where(
                                        AcceptanceCriterion.requirement_version_id == version.requirement_version_id
                                    )).all()],
        }},
        git_head=git_state["git_head"],
        git_dirty=git_state["git_dirty"],
        status="AWAITING_APPROVAL",
    )
    pre.manifest_hash = snapshot_manifest_hash(pre.manifest_json)
    db.add(pre)
    db.flush()
    execution = WorkflowExecution(
        task_id=task_id,
        requirement_version_id=version.requirement_version_id,
        pre_snapshot_id=pre.project_snapshot_id,
        state="CONTEXT_VALIDATION",
    )
    db.add(execution)
    task.state = "CONTEXT_RETRIEVAL"
    db.commit()
    db.refresh(snapshot)
    return snapshot


logger = logging.getLogger(__name__)


def _automatic_task_evaluation(db: Session, task_id: str, pre_snapshot_id: str) -> dict:
    execution = db.scalars(select(WorkflowExecution).where(
        WorkflowExecution.task_id == task_id,
        WorkflowExecution.pre_snapshot_id == pre_snapshot_id,
    ).order_by(WorkflowExecution.started_at.desc())).first()
    if execution is None:
        return {"status": "NOT_ASSESSED", "reason": "No execution is linked to the pre-execution snapshot.",
                "criteria": []}
    try:
        # A savepoint keeps the snapshot and manifest if evaluation itself fails.
        with db.begin_nested():
            ctx = ModelContext(project_id=db.get_one(Task, task_id).project_id, task_id=task_id,
                               execution_id=execution.execution_id)
            return evaluate_execution(db, execution,
                                      model_evaluator=functools.partial(evaluate_task_with_ollama, ctx=ctx))
    except (SQLAlchemyError, KeyError, TypeError, ValueError) as exc:
        logger.exception("task evaluation failed for task %s", task_id)
        return {"status": "INCONCLUSIVE", "error": f"Evaluation failed: {type(exc).__name__}", "criteria": []}


@app.post("/api/tasks/{task_id}/snapshots/post")
def create_post_snapshot(task_id: str, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(404, "task not found")
    assert task is not None
    project = db.get(Project, task.project_id)
    if not project or not project.is_authorized:
        raise HTTPException(403, "project is not authorized")
    handoff = db.scalars(select(HarnessHandoff).where(
        HarnessHandoff.task_id == task_id, HarnessHandoff.status == "READY"
    ).order_by(HarnessHandoff.created_at.desc())).first()
    review_exists = db.scalar(select(RequirementsReview.review_id).where(RequirementsReview.task_id == task_id))
    if review_exists and not handoff:
        raise HTTPException(409, "accepted harness handoff is required before post-snapshot capture")
    pre = db.scalars(
        select(ProjectSnapshot).where(
            ProjectSnapshot.task_id == task_id,
            ProjectSnapshot.snapshot_kind == "PRE",
        ).order_by(ProjectSnapshot.captured_at.desc())
    ).first()
    if not pre:
        raise HTTPException(409, "pre-change snapshot is missing")
    root_hash, current_items = snapshot_directory(Path(project.repository_path), project.project_id)
    git_state = git_repository_state(Path(project.repository_path))
    after = ProjectSnapshot(
        task_id=task_id,
        parent_snapshot_id=pre.project_snapshot_id,
        snapshot_kind="POST",
        snapshot_hash=root_hash,
        manifest_json={"items": current_items},
        git_head=git_state["git_head"],
        git_dirty=git_state["git_dirty"],
    )
    db.add(after)
    db.flush()
    before_items = {
        item["path"]: item["sha256"]
        for item in pre.manifest_json.get("items", [])
    }
    after_items = {
        item["path"]: item["sha256"]
        for item in current_items
    }
    entries: list[dict] = []
    for path in sorted(set(before_items) | set(after_items)):
        before_hash = before_items.get(path)
        after_hash = after_items.get(path)
        if before_hash is None:
            change_type = "ADDED"
        elif after_hash is None:
            change_type = "DELETED"
        elif before_hash == after_hash:
            change_type = "UNCHANGED"
        else:
            change_type = "MODIFIED"
        entries.append({
            "file_path": path,
            "change_type": change_type,
            "before_sha256": before_hash,
            "after_sha256": after_hash,
            "symlink_escape": any(
                item.get("path") == path and item.get("symlink_escape", False)
                for item in current_items
            ),
        })
    manifest = ChangeManifest(
        task_id=task_id,
        before_snapshot_id=pre.project_snapshot_id,
        after_snapshot_id=after.project_snapshot_id,
        manifest_hash=manifest_hash(entries),
        metadata_json={"git_head": git_state["git_head"], "git_dirty": git_state["git_dirty"]},
    )
    db.add(manifest)
    db.flush()
    for entry in entries:
        db.add(ChangeManifestEntry(
            manifest_id=manifest.manifest_id,
            file_path=entry["file_path"],
            change_type=entry["change_type"],
            before_sha256=entry["before_sha256"],
            after_sha256=entry["after_sha256"],
            symlink_escape=entry["symlink_escape"],
        ))
    auto_evaluation = _automatic_task_evaluation(db, task_id, pre.project_snapshot_id)
    output_record = {"manifest_id": manifest.manifest_id, "manifest_hash": manifest.manifest_hash,
                     "after_snapshot_id": after.project_snapshot_id,
                     "changed_entries": [entry for entry in entries if entry["change_type"] != "UNCHANGED"],
                     "automatic_evaluation": auto_evaluation}
    output_hash = canonical_json_hash(output_record)
    db.add(RequirementPostSnapshot(handoff_id=handoff.handoff_id if handoff else None, output_json=output_record,
        output_sha256=output_hash, evaluation_json=auto_evaluation))
    db.commit()
    db.refresh(manifest)
    mutations = db.scalars(
        select(ToolMutation).where(ToolMutation.task_id == task_id).order_by(ToolMutation.recorded_at.asc())
    ).all()
    return {
        "tool_mutations": [
            {
                "execution_id": mutation.execution_id,
                "tool_name": mutation.tool_name,
                "file_path": mutation.file_path,
                "change_type": mutation.change_type,
                "before_sha256": mutation.before_sha256,
                "after_sha256": mutation.after_sha256,
            }
            for mutation in mutations
        ],
        "manifest_id": manifest.manifest_id,
        "manifest_hash": manifest.manifest_hash,
        "before_snapshot_id": pre.project_snapshot_id,
        "after_snapshot_id": after.project_snapshot_id,
        "entries": entries,
        "automatic_evaluation": auto_evaluation,
    }


@app.get("/api/tasks/{task_id}/snapshots")
def list_task_snapshots(task_id: str, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(404, "task not found")
    assert task is not None
    snapshots = db.scalars(
        select(ProjectSnapshot).where(
            ProjectSnapshot.task_id == task_id
        ).order_by(ProjectSnapshot.captured_at.asc())
    ).all()
    return snapshots


@app.post("/api/projects/{project_id}/memory")
def add_project_memory(project_id: str, content: str, actor_user_id: str, db: Session = Depends(get_db)):
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(404, "project not found")
    if not _may_act(db, project.project_id, actor_user_id):
        raise HTTPException(403, "actor does not own the project")
    memory = MemoryEntry(
        project_id=project_id,
        content=content,
        selection_status="ACTIVE",
    )
    db.add(memory)
    db.commit()
    db.refresh(memory)
    return memory


@app.post("/api/projects/{project_id}/memory/{memory_id}/conflict")
def conflict_project_memory(
    project_id: str,
    memory_id: str,
    reason: str,
    db: Session = Depends(get_db),
):
    memory = db.get(MemoryEntry, memory_id)
    if not memory or memory.project_id != project_id:
        raise HTTPException(404, "memory entry not found")
    memory.conflict_status = "CONFLICTING"
    memory.conflict_reason = reason
    memory.selection_status = "REJECTED_CONFLICT"
    db.commit()
    db.refresh(memory)
    return memory


@app.post("/api/context-items/{item_id}/classification")
def classify_context_item(
    item_id: str,
    payload: ContextClassificationUpdate,
    db: Session = Depends(get_db),
):
    item = db.get(ProjectContextItem, item_id)
    if not item:
        raise HTTPException(404, "context item not found")
    item.classification = payload.classification
    item.reason = payload.reason
    item.source_uri = payload.source_uri
    item.observed_revision = payload.observed_revision
    item.redacted = payload.redacted
    item.source_timestamp = datetime.now(UTC)
    item.metadata_json = {
        "classification": payload.classification,
        "reason": payload.reason,
        "redacted": payload.redacted,
    }
    db.commit()
    db.refresh(item)
    return item


@app.get("/api/tasks/{task_id}/context-reconstruction")
def reconstruct_task_context(task_id: str, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(404, "task not found")
    assert task is not None
    project = db.get_one(Project, task.project_id)
    snapshots = db.scalars(
        select(ProjectSnapshot).where(ProjectSnapshot.task_id == task_id).order_by(ProjectSnapshot.captured_at.asc())
    ).all()
    requirement = db.scalars(select(Requirement).where(Requirement.task_id == task_id)).first()
    approved = None
    if requirement:
        approved = db.scalars(
            select(RequirementVersion).where(
                RequirementVersion.requirement_id == requirement.requirement_id,
                RequirementVersion.approval_state == "APPROVED",
                RequirementVersion.readiness_state == "R2",
            ).order_by(RequirementVersion.version_no.desc())
        ).first()
    conflicts = db.scalars(
        select(MemoryEntry).where(
            MemoryEntry.project_id == project.project_id,
            MemoryEntry.conflict_status.in_(["CONFLICTING", "REJECTED_CONFLICT"]),
        )
    ).all()
    return {
        "approved_requirement": approved,
        "snapshots": snapshots,
        "historical_memory": [
            {
                "memory_id": memory.memory_id,
                "content": memory.content,
                "conflict_status": memory.conflict_status,
                "conflict_reason": memory.conflict_reason,
                "precedence": "REJECTED" if memory.selection_status == "REJECTED_CONFLICT" else "SUBORDINATE",
            }
            for memory in conflicts
        ],
        "precedence_rule": "APPROVED_REQUIREMENT_V1_R2_FIRST",
    }


@app.post("/api/routing/decide", response_model=RoutingOut)
def decide_route(payload: RoutingRequest):
    return fixed_route(payload.policy, payload.task_features)


@app.post("/api/evaluations")
def evaluate(payload: EvaluationRequest, db: Session = Depends(get_db)):
    task = db.get(Task, payload.task_id)
    if not task:
        raise HTTPException(404, "task not found")
    assert task is not None
    execution = db.get(WorkflowExecution, payload.execution_id)
    if not execution:
        raise HTTPException(404, "workflow execution not found")
    if execution.task_id != payload.task_id:
        raise HTTPException(409, "execution does not belong to the requested task")
    if execution.requirement_version_id is None:
        raise HTTPException(409, "execution has no approved requirement version")
    requirement_version = db.get(RequirementVersion, execution.requirement_version_id)
    if (
        requirement_version is None
        or requirement_version.approval_state != "APPROVED"
        or requirement_version.readiness_state != "R2"
    ):
        raise HTTPException(409, "execution requirement is not approved R2")
    for criterion_id in payload.results:
        criterion = db.get(AcceptanceCriterion, criterion_id)
        if criterion is None:
            raise HTTPException(404, "criterion not found")
        if criterion.requirement_version_id != requirement_version.requirement_version_id:
            raise HTTPException(409, "criterion does not belong to the approved requirement version")
    result = evaluate_execution(db, execution, submitted=dict(payload.results))
    db.commit()
    return result


@app.get("/api/tasks/{task_id}/evaluations")
def list_task_evaluations(task_id: str, user_id: str, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(404, "task not found")
    if task.user_id != user_id:
        raise HTTPException(403, "user does not own the task")
    runs = db.scalars(select(EvaluationRun).join(
        WorkflowExecution, WorkflowExecution.execution_id == EvaluationRun.execution_id
    ).where(WorkflowExecution.task_id == task_id).order_by(EvaluationRun.created_at.desc())).all()
    return [{
        "evaluation_run_id": run.evaluation_run_id,
        "execution_id": run.execution_id,
        "status": run.status,
        "created_at": run.created_at,
        "criteria": [
            {"criterion_id": row.criterion_id, "result_status": row.result_status, **(row.evidence_json or {})}
            for row in db.scalars(select(CriterionEvaluation).where(
                CriterionEvaluation.evaluation_run_id == run.evaluation_run_id))
        ],
    } for run in runs]




@app.get("/api/claims/{claim_id}", response_model=ClaimOut)
def get_claim(claim_id: str, db: Session = Depends(get_db)):
    claim = db.get(Claim, claim_id)
    if not claim:
        raise HTTPException(404, "claim not found")
    assert claim is not None
    return claim


@app.get("/api/claims", response_model=list[ClaimOut])
def list_claims(user_id: str | None = None, db: Session = Depends(get_db)):
    query = select(Claim).order_by(Claim.created_at.desc())
    if user_id:
        query = query.where(Claim.user_id == user_id)
    return db.scalars(query).all()


@app.get("/api/claims/{claim_id}/evaluations", response_model=list[ClaimEvaluationOut])
def list_claim_evaluations(claim_id: str, db: Session = Depends(get_db)):
    if not db.get(Claim, claim_id):
        raise HTTPException(404, "claim not found")
    return db.scalars(select(ClaimEvaluation).where(ClaimEvaluation.claim_id == claim_id)
                      .order_by(ClaimEvaluation.created_at.desc())).all()


@app.get("/api/claims/{claim_id}/interactions")
def list_claim_interactions(claim_id: str, db: Session = Depends(get_db)):
    if not db.get(Claim, claim_id):
        raise HTTPException(404, "claim not found")
    return db.scalars(select(ClaimInteraction).where(ClaimInteraction.claim_id == claim_id)
                      .order_by(ClaimInteraction.occurred_at.asc())).all()


@app.get("/api/claims/{claim_id}/appeals")
def list_claim_appeals(claim_id: str, db: Session = Depends(get_db)):
    if not db.get(Claim, claim_id):
        raise HTTPException(404, "claim not found")
    return db.scalars(select(ClaimAppeal).where(ClaimAppeal.claim_id == claim_id)
                      .order_by(ClaimAppeal.created_at.desc())).all()






@app.get("/api/insurance/pool", response_model=InsurancePoolSummaryOut)
def insurance_pool_summary(db: Session = Depends(get_db)):
    pool = db.scalar(select(InsurancePool))
    if not pool:
        return {"funded": "0", "paid": "0", "available": "0", "payout_count": 0, "simulated": True}
    entries = db.scalars(select(PoolLedgerEntry).where(PoolLedgerEntry.pool_id == pool.pool_id)).all()
    payouts = [entry for entry in entries if entry.entry_type == "CLAIM_PAYOUT"]
    paid = sum((entry.amount for entry in payouts), Decimal(0))
    return {"funded": str(pool.balance + paid), "paid": str(paid), "available": str(pool.balance), "payout_count": len(payouts), "simulated": pool.is_simulated}


def ensure_default_policy(db: Session) -> PolicyVersion:
    """Ensure a simulated default policy exists so claim submission has a resolvable policy name.

    Policy IDs are server-configured and never exposed as DB credentials on the UI.
    """
    policy = db.scalars(select(PolicyVersion).where(
        PolicyVersion.policy_name == "STANDARD",
        PolicyVersion.is_simulated.is_(True),
    ).order_by(PolicyVersion.version_no.desc())).first()
    if policy:
        return policy
    policy = PolicyVersion(
        policy_name="STANDARD",
        version_no=1,
        config_json={
            "coverage_limit": "1000000",
            "deductible": "0",
            "compensation_factor": "1",
            "appeal_window_hours": int(os.getenv("INSURANCE_APPEAL_WINDOW_HOURS", "72")),
            "source": "simulated_prototype_policy",
        },
        is_simulated=True,
    )
    db.add(policy)
    db.flush()
    return policy


@app.get("/api/insurance/dashboard", response_model=InsuranceDashboardOut)
def insurance_dashboard(db: Session = Depends(get_db)):
    ensure_default_policy(db)
    pool = db.scalar(select(InsurancePool))
    claims = db.scalars(select(Claim)).all()
    ledger = db.scalars(select(PoolLedgerEntry)).all()
    payouts = [entry for entry in ledger if entry.entry_type == "CLAIM_PAYOUT"]
    paid = sum((entry.amount for entry in payouts), Decimal(0))
    available = pool.balance if pool else Decimal(0)
    return {
        "funded": available + paid,
        "paid": paid,
        "available": available,
        "payout_count": len(payouts),
        "claims_count": len(claims),
        "pending_review_count": sum(1 for claim in claims if claim.status in {"SUBMITTED", "MANUAL_REVIEW", "INVESTIGATING", "APPROVED_PENDING_SETTLEMENT"}),
        "open_investigations": len(db.scalars(select(Investigation).where(Investigation.status == "OPEN")).all()),
        "pending_appeals": db.scalar(select(func.count(ClaimAppeal.appeal_id)).where(
            ClaimAppeal.status == "PENDING_REVIEW"
        )) or 0,
        "evaluation_count": db.scalar(select(func.count(ClaimEvaluation.evaluation_id))) or 0,
        "evaluator_tokens": sum((item.input_tokens or 0) + (item.output_tokens or 0)
                                 for item in db.scalars(select(ClaimEvaluation)).all()),
        "simulated": True,
    }


@app.get("/api/insurance/policies")
def list_insurance_policies(db: Session = Depends(get_db)):
    """List simulated policy names the UI may offer in the claims drawer policy selector.

    Policy IDs are server-configured; DB credentials are never returned.
    """
    ensure_default_policy(db)
    db.commit()

    policies = db.scalars(select(PolicyVersion).where(
        PolicyVersion.is_simulated.is_(True),
    ).order_by(PolicyVersion.policy_name.asc(), PolicyVersion.version_no.desc())).all()
    return [
        {
            "policy_name": p.policy_name,
            "version_no": p.version_no,
            "config_json": p.config_json,
            "is_simulated": p.is_simulated,
        }
        for p in policies
    ]




@app.get("/api/tasks/{task_id}/evidence-hash")
def task_evidence_hash(task_id: str, db: Session = Depends(get_db)):
    """Return the Core evidence hash for a task so the claim form can pre-fill it."""
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(404, "task not found")
    requirement = db.scalars(select(Requirement).where(Requirement.task_id == task.task_id)).first()
    requirement_version = None
    if requirement:
        requirement_version = db.scalars(
            select(RequirementVersion).where(
                RequirementVersion.requirement_id == requirement.requirement_id,
                RequirementVersion.approval_state == "APPROVED",
                RequirementVersion.readiness_state == "R2",
            ).order_by(RequirementVersion.version_no.desc())
        ).first()
    pre_snapshot = db.scalars(
        select(ProjectSnapshot).where(
            ProjectSnapshot.task_id == task.task_id,
            ProjectSnapshot.snapshot_kind == "PRE",
        )
    ).first()
    return {"task_id": task_id, "evidence_hash": core_evidence_hash(task, requirement_version, pre_snapshot)}


@app.get("/api/insurance/investigations")
def list_insurance_investigations(status: str | None = None, db: Session = Depends(get_db)):
    query = select(Investigation).order_by(Investigation.created_at.desc())
    if status:
        query = query.where(Investigation.status == status.upper())
    investigations = db.scalars(query).all()
    return [{"investigation_id": item.investigation_id, "claim_id": item.claim_id,
             "status": item.status, "is_simulated": item.is_simulated,
             "findings": [{"finding_id": f.finding_id, "code": f.finding_code,
                           "attribution_status": f.attribution_status,
                           "evidence_refs": f.evidence_hashes_json, "confidence": str(f.confidence)}
                          for f in db.scalars(select(Finding).where(
                              Finding.investigation_id == item.investigation_id
                          )).all()],
             "created_at": item.created_at} for item in investigations]


@app.get("/api/insurance/dashboard/records")
def insurance_dashboard_records(db: Session = Depends(get_db)):
    """Dashboard detail feed: claim metadata, latest Qwen evaluations, and investigation evidence."""
    claims = db.scalars(select(Claim).order_by(Claim.created_at.desc())).all()
    claim_rows = []
    for claim in claims:
        latest_evaluation = db.scalars(select(ClaimEvaluation).where(
            ClaimEvaluation.claim_id == claim.claim_id
        ).order_by(ClaimEvaluation.created_at.desc())).first()
        claim_rows.append({
            "claim_id": claim.claim_id, "user_id": claim.user_id, "task_id": claim.task_id,
            "policy_id": claim.policy_id, "reason": claim.reason, "status": claim.status,
            "coverage_limit": str(claim.coverage_limit), "deductible": str(claim.deductible),
            "evidence_hash": claim.evidence_hash, "decision_reason": claim.decision_reason,
            "created_at": claim.created_at,
            "latest_evaluation": ({"evaluation_status": latest_evaluation.evaluation_status,
                                   "recommendation": latest_evaluation.recommendation,
                                   "confidence": str(latest_evaluation.confidence) if latest_evaluation.confidence is not None else None,
                                   "model": latest_evaluation.model, "model_version": latest_evaluation.model_version,
                                   "created_at": latest_evaluation.created_at,
                                   "output_json": latest_evaluation.output_json}
                                  if latest_evaluation else None),
        })
    investigation_rows = list_insurance_investigations(db=db)
    return {"claims": claim_rows, "investigations": investigation_rows}


@app.get("/api/insurance/pricing")
def list_insurance_pricing(db: Session = Depends(get_db)):
    rates = db.scalars(select(PricingRate).order_by(PricingRate.rate_id)).all()
    return [{"rate_id": rate.rate_id, "schedule_id": rate.schedule_id,
             "schedule_name": (db.get_one(PricingSchedule, rate.schedule_id).schedule_name
                               if db.get(PricingSchedule, rate.schedule_id) else None),
             "provider_id": rate.provider_id, "model_id": rate.model_id,
             "rate_per_million": str(rate.rate_per_million), "simulated": rate.is_simulated}
            for rate in rates]










@app.get("/api/insurance/wallet/{user_id}")
def insurance_wallet(user_id: str, db: Session = Depends(get_db)):
    wallet = db.scalar(select(Wallet).where(Wallet.user_id == user_id))
    if wallet is None:
        return {"user_id": user_id, "balance": "0", "simulated": True, "entries": []}
    entries = db.scalars(select(WalletLedgerEntry).where(WalletLedgerEntry.wallet_id == wallet.wallet_id)
                          .order_by(WalletLedgerEntry.occurred_at.desc())).all()
    return {"user_id": user_id, "balance": str(wallet.balance), "simulated": wallet.is_simulated,
            "entries": entries}


@app.get("/api/insurance/settlements/ledger")
def insurance_settlement_ledger(db: Session = Depends(get_db)):
    return db.scalars(select(PoolLedgerEntry).order_by(PoolLedgerEntry.occurred_at.desc())).all()




@app.post("/api/tasks/{task_id}/analyze-review")
def analyze_and_generate_review(task_id: str, allow_no_repo: bool = False, db: Session = Depends(get_db)):
    import logging

    from sqlalchemy.exc import SQLAlchemyError

    logger = logging.getLogger("st_app.review")
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(404, "task not found")
    project = db.get(Project, task.project_id)
    if not project or not project.is_authorized:
        raise HTTPException(403, "project repository is not authorized")

    from .cancellation import attach_task

    attach_task(task_id)
    repo_path_str = project.repository_path
    raw_request = task.raw_request
    project_id = project.project_id
    task_user_id = task.user_id
    db.rollback()  # Release read transaction before slow filesystem/LLM operations.

    def _record_failure_state(failed_state: str, primary_error: str) -> None:
        db.rollback()
        try:
            t = db.get(Task, task_id)
            if t is not None:
                t.state = failed_state
                db.commit()
        except SQLAlchemyError as db_exc:
            db.rollback()
            logger.warning(
                "Failed to persist %s for task %s after primary error (%s): %s",
                failed_state,
                task_id,
                primary_error,
                db_exc,
            )

    try:
        repo_context = analyze_repository(Path(repo_path_str))
    except RepoAnalysisError as exc:
        if not allow_no_repo:
            _record_failure_state("ANALYSIS_FAILED", str(exc))
            raise HTTPException(422, str(exc)) from exc
        repo_context = {
            "repository_path": None,
            "branch": None,
            "commit": None,
            "git_dirty": None,
            "tree_hash": sha256_bytes(b"no-repo"),
            "snapshot_items": [],
            "extracted_files": [],
            "skipped_files": [],
            "is_empty": True,
        }

    try:
        from .input_text import task_attachments_text
        from .workspace_routes import tagged_paths

        repo_context = {**repo_context, "attachments": task_attachments_text(db, task_id, task_user_id)}
        analysis = spec_service.analyze(db, project_id=project_id, task_id=task_id, raw_request=raw_request,
                                        repo_context=repo_context, actor_id=task_user_id,
                                        explicit_paths=tagged_paths(db, task_id))
        db.commit()  # index and research rows
    except spec_service.SpecGenerationError as exc:
        _record_failure_state("REVIEW_FAILED", str(exc))
        raise HTTPException(502, f"the model could not write the spec: {exc}") from exc
    review_markdown = analysis.markdown

    # Short atomic write transaction after slow operations complete.
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(404, "task not found")
    task.task_kind = analysis.kind
    task.intent_confidence = analysis.intent.confidence
    task.intent_evidence = analysis.intent.as_json()
    if not analysis.intent.executable:
        # RESEARCH / QUESTION: answered, nothing to approve, snapshot or plan.
        task.state = "ANSWERED"
        db.commit()
        return {"task_id": task_id, "state": task.state, "kind": analysis.kind, "executable": False,
                "intent": analysis.intent.as_json(), "markdown": review_markdown, "workflow": [],
                "review_version": None, "requirement_version_id": None, "approval_state": None,
                "skipped_files": repo_context["skipped_files"], "is_empty": repo_context["is_empty"]}

    # Use the same hashing rules as the POST snapshot so the change manifest is accurate.
    if repo_context["repository_path"]:
        tree_hash, snapshot_items = snapshot_directory(Path(repo_path_str), task.project_id)
    else:
        tree_hash, snapshot_items = repo_context["tree_hash"], []
    pre = db.scalar(select(ProjectSnapshot).where(
        ProjectSnapshot.task_id == task_id, ProjectSnapshot.snapshot_kind == "PRE",
        ProjectSnapshot.snapshot_hash == tree_hash,
        ProjectSnapshot.status.in_(("CAPTURED", "AWAITING_APPROVAL", "APPROVED")))
        .order_by(ProjectSnapshot.captured_at.desc()).limit(1))
    if pre is None:  # re-analysing an unchanged tree reuses its snapshot instead of stacking another
        pre = ProjectSnapshot(
            task_id=task_id,
            snapshot_kind="PRE",
            snapshot_hash=tree_hash,
            manifest_json={"items": snapshot_items},
            git_head=repo_context["commit"],
            git_dirty=repo_context["git_dirty"],
        )
        db.add(pre)
        db.flush()

    requirement = db.scalars(select(Requirement).where(Requirement.task_id == task_id)).first()
    if requirement is None:
        requirement = Requirement(
            task_id=task_id,
            stable_identifier=f"REQ-{task_id[:8].upper()}",
            title=task.raw_request[:120],
        )
        db.add(requirement)
        db.flush()

    existing_versions = db.scalars(
        select(RequirementVersion).where(
            RequirementVersion.requirement_id == requirement.requirement_id
        ).order_by(RequirementVersion.version_no.asc())
    ).all()
    version_no = len(existing_versions) + 1
    review_version_label = f"1.{version_no - 1}"
    criteria = [{"criterion_code": code, "description": text, "criticality": level}
                for code, text, level in analysis.criteria()]
    formal_spec = {
        **analysis.formal_spec(),
        "acceptance_criteria": criteria,
        "review_version": review_version_label,
        "branch": repo_context["branch"],
        "extracted_file_count": len(repo_context["extracted_files"]),
        "skipped_files": repo_context["skipped_files"],
        "is_empty": repo_context["is_empty"],
    }
    req_hash = canonical_requirement_hash(
        requirement.title,
        review_markdown,
        "M",
        formal_spec,
        [],
        criteria,
    )
    version = RequirementVersion(
        requirement_id=requirement.requirement_id,
        version_no=version_no,
        readiness_state="R2",
        approval_state="PENDING",
        description=review_markdown,
        formal_spec_json=formal_spec,
        assumptions_json=[],
        requirement_hash=req_hash,
        supersedes_version_id=existing_versions[-1].requirement_version_id if existing_versions else None,
    )
    db.add(version)
    db.flush()
    for item in criteria:
        db.add(AcceptanceCriterion(requirement_version_id=version.requirement_version_id, **item))
    execution = WorkflowExecution(
        task_id=task_id,
        requirement_version_id=version.requirement_version_id,
        pre_snapshot_id=pre.project_snapshot_id,
        state="REVIEW_PENDING",
    )
    db.add(execution)
    task.state = "REVIEW_PENDING"
    db.commit()
    db.refresh(version)
    return {
        "task_id": task_id,
        "state": task.state,
        "review_version": review_version_label,
        "requirement_version_id": version.requirement_version_id,
        "requirement_hash": version.requirement_hash,
        "approval_state": version.approval_state,
        "markdown": version.description,
        "kind": analysis.kind,
        "executable": True,
        "intent": analysis.intent.as_json(),
        "workflow": analysis.workflow,
        "located_code": analysis.located,
        "skipped_files": repo_context["skipped_files"],
        "is_empty": repo_context["is_empty"],
    }


@app.post("/api/tasks/{task_id}/review/reevaluate", response_model=RequirementVersionOut)
def reevaluate_review(
    task_id: str,
    payload: ReviewReevaluateRequest,
    db: Session = Depends(get_db),
):
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(404, "task not found")
    project = db.get(Project, task.project_id)
    if not project or not _may_act(db, project.project_id, payload.actor_user_id, task.user_id):
        raise HTTPException(403, "actor does not own the task project")
    requirement = db.scalars(select(Requirement).where(Requirement.task_id == task_id)).first()
    if not requirement:
        raise HTTPException(404, "requirement not found")
    previous_versions = db.scalars(
        select(RequirementVersion).where(
            RequirementVersion.requirement_id == requirement.requirement_id
        ).order_by(RequirementVersion.version_no.desc())
    ).all()
    if not previous_versions:
        raise HTTPException(404, "no prior review version found")
    latest = previous_versions[0]
    next_version_no = latest.version_no + 1
    next_label = f"1.{next_version_no - 1}"
    previous_spec = dict(latest.formal_spec_json or {})
    kind = task.task_kind or previous_spec.get("task_kind")
    answers = [{"question": q.question, "answer": a.answer_text} for q, a in db.execute(
        select(ClarificationQuestion, ClarificationAnswer)
        .join(ClarificationAnswer, ClarificationAnswer.question_id == ClarificationQuestion.question_id)
        .where(ClarificationQuestion.requirement_version_id == latest.requirement_version_id)).all()]
    revision = {"previous_label": previous_spec.get("review_version"), "previous_markdown": latest.description,
                "edited_markdown": payload.markdown, "answers": answers}
    repo_path_str, raw_request, project_id = project.repository_path, task.raw_request, project.project_id
    from .cancellation import attach_task

    attach_task(task_id)
    db.rollback()  # release the read transaction before the slow repository read and model call

    # Go through the repository context again and have the model rewrite the spec from the edits.
    try:
        repo_context = analyze_repository(Path(repo_path_str))
    except RepoAnalysisError:
        repo_context = {"repository_path": None, "branch": None, "commit": None, "extracted_files": [],
                        "skipped_files": [], "is_empty": True}
    try:
        from .input_text import task_attachments_text
        from .workspace_routes import tagged_paths

        repo_context = {**repo_context, "attachments": task_attachments_text(db, task_id, payload.actor_user_id)}
        analysis = spec_service.analyze(db, project_id=project_id, task_id=task_id, raw_request=raw_request,
                                        repo_context=repo_context, actor_id=payload.actor_user_id,
                                        explicit_paths=tagged_paths(db, task_id), revision=revision,
                                        kind=kind if kind in ("FIX", "CHANGE", "BUILD") else None)
        db.commit()
    except spec_service.SpecGenerationError as exc:
        db.rollback()
        raise HTTPException(502, f"the model could not rewrite the spec: {exc}") from exc
    # Lock the task, then take the newest version again: a second click while the model ran must not collide.
    task = db.scalar(select(Task).where(Task.task_id == task_id).with_for_update())
    requirement = db.get(Requirement, requirement.requirement_id)
    if task is None or requirement is None:
        raise HTTPException(404, "task not found")
    latest = db.scalars(select(RequirementVersion).where(
        RequirementVersion.requirement_id == requirement.requirement_id)
        .order_by(RequirementVersion.version_no.desc()).limit(1)).one()
    next_version_no = latest.version_no + 1
    next_label = f"1.{next_version_no - 1}"
    criteria = [{"criterion_code": code, "description": text, "criticality": level}
                for code, text, level in analysis.criteria()]
    formal_spec = {
        **analysis.formal_spec(),
        "acceptance_criteria": criteria,
        "review_version": next_label,
        "revised_from": latest.requirement_version_id,
        "branch": repo_context.get("branch"),
        "extracted_file_count": len(repo_context.get("extracted_files") or []),
        "skipped_files": repo_context.get("skipped_files") or [],
        "is_empty": repo_context.get("is_empty"),
    }
    previous_checks = previous_spec.get("evaluation_checks")
    if payload.evaluation_checks is not None:
        unknown = sorted(set(payload.evaluation_checks) - {c["criterion_code"] for c in criteria})
        if unknown:
            codes = ", ".join(c["criterion_code"] for c in criteria)
            raise HTTPException(422, f"unknown criterion code(s) {', '.join(unknown)}; this version has {codes}")
        if payload.evaluation_checks:
            formal_spec["evaluation_checks"] = payload.evaluation_checks
    elif previous_checks:
        kept = {code: checks for code, checks in previous_checks.items()
                if code in {c["criterion_code"] for c in criteria}}
        if kept:
            formal_spec["evaluation_checks"] = kept
    review_markdown = analysis.markdown
    payload.markdown = review_markdown  # the successor stores the rewritten spec, not the reviewer's draft
    req_hash = canonical_requirement_hash(
        requirement.title,
        review_markdown,
        "M",
        formal_spec,
        [],
        criteria,
    )
    successor = RequirementVersion(
        requirement_id=requirement.requirement_id,
        version_no=next_version_no,
        readiness_state="R2",
        approval_state="PENDING",
        description=payload.markdown,
        formal_spec_json=formal_spec,
        assumptions_json=[],
        requirement_hash=req_hash,
        supersedes_version_id=latest.requirement_version_id,
    )
    db.add(successor)
    db.flush()
    for item in criteria:
        db.add(AcceptanceCriterion(requirement_version_id=successor.requirement_version_id, **item))
    db.add(
        RequirementTransition(
            requirement_version_id=latest.requirement_version_id,
            transition_type="SUCCESSOR",
            actor_user_id=payload.actor_user_id,
            reason=f"Review edited and reevaluated as v{next_label}",
            prior_state=latest.approval_state,
            resulting_state="PENDING",
        )
    )
    task.state = "REVIEW_PENDING"
    db.commit()
    db.refresh(successor)
    return successor


_GENERATING: set[str] = set()
_GENERATING_LOCK = threading.Lock()


@app.post("/api/tasks/{task_id}/generate-documents")
def generate_task_documents(task_id: str, db: Session = Depends(get_db)):
    """One generation per task at a time: a double click or a second tab gets 409 instead of paying twice."""
    with _GENERATING_LOCK:
        if task_id in _GENERATING:
            raise HTTPException(409, "documents are already being generated for this task; wait for them to finish")
        _GENERATING.add(task_id)
    try:
        return _generate_task_documents(task_id, db)
    finally:
        with _GENERATING_LOCK:
            _GENERATING.discard(task_id)


def _generate_task_documents(task_id: str, db: Session):
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(404, "task not found")
    requirement = db.scalars(select(Requirement).where(Requirement.task_id == task_id)).first()
    if not requirement:
        raise HTTPException(409, "document generation blocked: requirements review is missing")
    latest = db.scalars(
        select(RequirementVersion).where(
            RequirementVersion.requirement_id == requirement.requirement_id
        ).order_by(RequirementVersion.version_no.desc())
    ).first()
    if not latest or latest.approval_state != "APPROVED" or latest.readiness_state != "R2":
        raise HTTPException(409, "document generation blocked: current requirements review version must be approved at R2")

    review = db.scalars(select(RequirementsReview).where(
        RequirementsReview.task_id == task_id, RequirementsReview.state == "ACCEPTED",
    ).order_by(RequirementsReview.version_no.desc())).first()
    spec = dict(latest.formal_spec_json or {})
    kind = spec.get("task_kind") or "BUILD"
    if kind in ("QUESTION", "RESEARCH"):
        raise HTTPException(409, "no documents: questions and research are answered in the thread")
    project_id = task.project_id

    def write(prompt: str, task_class: str, max_tokens: int, validator) -> str:
        return spec_service._call(project_id, task_id, prompt=prompt, stage="ARTIFACT_GENERATION",
                                  task_class=task_class, role="REQUIREMENT_ANALYST", template="task-document/v1",
                                  max_tokens=max_tokens, validator=validator)

    written = doc_service.generate(kind=kind, title=requirement.title, spec_markdown=latest.description or "",
                                   spec=spec, source=f"Based on approved requirement v1.{latest.version_no - 1}.",
                                   write=write)
    docs_payload: dict[str, str] = {}
    meta: dict[str, dict] = {}
    rows: list[ProjectDocument] = []
    for dtype, doc in written.items():
        content = doc["markdown"]
        docs_payload[dtype.lower()] = content
        meta[dtype.lower()] = {"written_by_model": doc["written_by_model"], "error": doc["error"],
                               "sha256": sha256_bytes(content.encode("utf-8"))}
        if review is not None:
            rows.append(ProjectDocument(review_id=review.review_id, document_type=dtype,
                content_markdown=content, content_sha256=meta[dtype.lower()]["sha256"], state="DRAFT"))
    db.add_all(rows)
    spec["generated_documents"] = docs_payload
    spec["generated_documents_meta"] = meta
    spec["documents_accepted"] = False
    latest.formal_spec_json = spec
    task.state = "DOCUMENTS_GENERATED"
    db.commit()
    return {"task_id": task_id, "requirement_version_id": latest.requirement_version_id, "documents": docs_payload}


@app.post("/api/tasks/{task_id}/handoff")
def accept_documents_and_handoff(task_id: str, db: Session = Depends(get_db)):
    # Row lock: a double-click must not race two handoffs into the same version numbers.
    task = db.get(Task, task_id, with_for_update=True)
    if not task:
        raise HTTPException(404, "task not found")
    requirement = db.scalars(select(Requirement).where(Requirement.task_id == task_id)).first()
    if not requirement:
        raise HTTPException(409, "handoff blocked: requirements review is missing")
    latest = db.scalars(
        select(RequirementVersion).where(
            RequirementVersion.requirement_id == requirement.requirement_id
        ).order_by(RequirementVersion.version_no.desc())
    ).first()
    if not latest or latest.approval_state != "APPROVED" or latest.readiness_state != "R2":
        raise HTTPException(409, "handoff blocked: requirements review must be approved at R2")
    spec = dict(latest.formal_spec_json or {})
    if not spec.get("generated_documents"):
        raise HTTPException(409, "handoff blocked: generate the spec documents first")
    if spec.get("documents_accepted"):
        raise HTTPException(409, "handoff already completed for this requirements review version")

    def latest_pre() -> ProjectSnapshot | None:
        return db.scalars(select(ProjectSnapshot).where(
            ProjectSnapshot.task_id == task_id, ProjectSnapshot.snapshot_kind == "PRE",
            ProjectSnapshot.status != "STALE",
        ).order_by(ProjectSnapshot.captured_at.desc())).first()

    pre_snap = latest_pre()
    if not pre_snap:
        # No usable PRE snapshot (never captured, or every capture went stale): capture one now, so the handoff
        # is one step. Approving it is still a separate, human decision on the Approvals page.
        create_snapshot(task_id, db)
        task = db.get_one(Task, task_id, with_for_update=True)
        latest = db.get_one(RequirementVersion, latest.requirement_version_id)
        spec = dict(latest.formal_spec_json or {})
        if spec.get("documents_accepted"):
            raise HTTPException(409, "handoff already completed for this requirements review version")
        pre_snap = latest_pre()
        if not pre_snap:
            raise HTTPException(409, "handoff blocked: the pre-execution snapshot could not be captured")
    spec["documents_accepted"] = True
    latest.formal_spec_json = spec
    # Source snapshots and reviews have their own per-task version sequences.
    source_version_no = (db.scalar(select(func.max(RequirementSourceSnapshot.version_no)).where(
        RequirementSourceSnapshot.task_id == task_id)) or 0) + 1
    review_version_no = (db.scalar(select(func.max(RequirementsReview.version_no)).where(
        RequirementsReview.task_id == task_id)) or 0) + 1
    src_snap = db.scalars(select(RequirementSourceSnapshot).where(
        RequirementSourceSnapshot.task_id == task_id,
        RequirementSourceSnapshot.snapshot_sha256 == pre_snap.snapshot_hash)).first() or RequirementSourceSnapshot(
        task_id=task_id,
        version_no=source_version_no,
        raw_input=task.raw_request,
        raw_input_sha256=sha256_bytes(task.raw_request.encode("utf-8")),
        repository_json={"git_head": pre_snap.git_head, "git_dirty": pre_snap.git_dirty},
        source_items_json=pre_snap.manifest_json.get("items", []),
        snapshot_sha256=pre_snap.snapshot_hash,
    )
    db.add(src_snap)
    db.flush()
    review_row = RequirementsReview(
        task_id=task_id,
        source_snapshot_id=src_snap.source_snapshot_id,
        version_no=review_version_no,
        review_json=spec,
        document_markdown=latest.description,
        document_sha256=latest.requirement_hash,
        review_sha256=latest.requirement_hash,
        state="ACCEPTED",
        model_id=local_model_key(),
    )
    db.add(review_row)
    db.flush()
    package_sha256 = canonical_json_hash({
        "task_id": task_id,
        "requirement_version_id": latest.requirement_version_id,
        "documents": spec["generated_documents"],
    })
    existing_handoff = db.scalars(select(HarnessHandoff).where(
        HarnessHandoff.task_id == task_id,
        HarnessHandoff.package_sha256 == package_sha256,
    )).first()
    if existing_handoff:
        raise HTTPException(409, "handoff already completed for this requirements review version")
    db.add(
        HarnessHandoff(
            task_id=task_id,
            review_id=review_row.review_id,
            package_json=spec["generated_documents"],
            package_sha256=package_sha256,
            status="READY",
        )
    )
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "handoff already completed for this requirements review version")

    execution = db.scalars(select(WorkflowExecution).where(
        WorkflowExecution.task_id == task_id,
        WorkflowExecution.requirement_version_id == latest.requirement_version_id,
        WorkflowExecution.pre_snapshot_id == pre_snap.project_snapshot_id,
    )).first()
    if execution is None:
        db.add(WorkflowExecution(
            task_id=task_id,
            requirement_version_id=latest.requirement_version_id,
            pre_snapshot_id=pre_snap.project_snapshot_id,
            state="CONTEXT_VALIDATION",
            started_at=pre_snap.captured_at,
        ))
        db.flush()

    post_res = create_post_snapshot(task_id, db)
    evaluation = post_res["automatic_evaluation"]
    task.state = "COMPLETED"
    task.final_outcome = evaluation["status"]
    db.commit()
    return {
        "task_id": task_id,
        "status": "HANDOFF_COMPLETED",
        "manifest_id": post_res["manifest_id"],
        "evaluation_run_id": evaluation.get("evaluation_run_id"),
        "evaluation_status": evaluation["status"],
        "criteria": evaluation["criteria"],
    }


@app.get("/api/policy/status")
def get_policy_status():
    from .policy_registry import (
        CLAIM_WINDOW_HOURS,
        CONFIDENCE_AUTOMATION_THRESHOLD,
        CONTROLLED_VOCABULARIES,
        UNAPPROVED_POLICY_PARAMETERS,
    )

    return {
        "confidence_automation_threshold": str(CONFIDENCE_AUTOMATION_THRESHOLD),
        "claim_window_hours": CLAIM_WINDOW_HOURS,
        "controlled_vocabularies": CONTROLLED_VOCABULARIES,
        "unapproved_parameters": UNAPPROVED_POLICY_PARAMETERS,
    }


@app.get("/api/reconciliation/summary")
def get_reconciliation_summary(db: Session = Depends(get_db)):
    from .claim_engine import reconcile_ledger

    pool_rows = [
        {"claim_id": e.claim_id, "amount": e.amount}
        for e in db.scalars(select(PoolLedgerEntry)).all()
    ]
    wallet_rows = [
        {"claim_id": e.claim_id, "amount": e.amount}
        for e in db.scalars(select(WalletLedgerEntry)).all()
    ]
    return reconcile_ledger(pool_rows, wallet_rows)
