"""Start and stop a project's local services (a dev server, a docs preview) from the workspace.

Safety rules:
- Off unless the operator sets ST_ALLOW_LOCAL_SERVICES=true: these are real processes on this machine.
- Only OWNER and ADMIN register, start or stop a service; everyone in the project sees its status.
- The command is fixed when it is registered and checked like an agent command: an allowlisted program, no shell,
  no inline code, no package installs. Agents cannot register or start services.
- The process runs inside the project's repository with a minimal environment: none of the server's API keys,
  database URL or other secrets are passed on. Output goes to a log file whose tail is shown with secrets redacted.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .authz import Principal, require_project_role
from .database import get_db
from .evaluation import redact
from .identity import audit
from .models import Project, utcnow
from .service_models import ProjectService
from .tools import ToolError, check_command

router = APIRouter(prefix="/api/v1", tags=["services"])
SERVICE_EXECUTABLES = {"python", "node", "npm"}
SERVICE_PYTHON_MODULES = {"http.server", "uvicorn", "flask", "streamlit", "mkdocs"}
SAFE_ENV = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE", "LANG", "PATHEXT", "COMSPEC")
LOG_TAIL_BYTES = 16_000
_running: dict[str, subprocess.Popen] = {}
_lock = threading.Lock()


def enabled() -> bool:
    return os.getenv("ST_ALLOW_LOCAL_SERVICES", "false").lower() == "true"


def log_root() -> Path:
    return Path(os.getenv("ST_SERVICE_LOG_ROOT") or Path.cwd() / ".st_services")


def check_service_command(command: list[str]) -> None:
    """Allowlisted program; npm only `run <script>`/`start`; python a file in the repo or a known server module."""
    if not command or not command[0].strip():
        raise ToolError("The command is empty")
    program = Path(command[0]).name.lower().removesuffix(".exe")
    if program != command[0].lower().removesuffix(".exe") or program not in SERVICE_EXECUTABLES:
        raise ToolError(f"A service runs one of: {', '.join(sorted(SERVICE_EXECUTABLES))} (by name, no path)")
    args = command[1:]
    # No shell syntax; and no quote, percent or caret, which Windows batch launchers (npm.cmd) would interpret.
    if any(a in {"|", "&", ";", "&&", "||", ">", "<"} or any(c in a for c in '`$"%^') for a in args):
        raise ToolError("Shell syntax is not allowed")
    if program == "npm":
        if not args or args[0] not in ("run", "start") or (args[0] == "run" and len(args) < 2):
            raise ToolError("npm services are limited to `npm start` and `npm run <script>`")
        return
    if program == "python" and args[:1] == ["-m"] and (len(args) < 2 or args[1] not in SERVICE_PYTHON_MODULES):
        raise ToolError(f"python -m is limited to: {', '.join(sorted(SERVICE_PYTHON_MODULES))}")
    check_command(program, args)


def _inside(root: Path, relative: str) -> Path:
    target = (root / relative).resolve()
    if target != root and root not in target.parents:
        raise HTTPException(422, "WORKING_DIR_OUTSIDE_REPOSITORY")
    if not target.is_dir():
        raise HTTPException(422, "WORKING_DIR_NOT_FOUND")
    return target


def _repo(db: Session, project_id: str) -> Path:
    project = db.get(Project, project_id)
    if project is None or not project.repository_path or not project.is_authorized:
        raise HTTPException(409, "PROJECT_HAS_NO_AUTHORIZED_REPOSITORY")
    return Path(project.repository_path).resolve()


def _refresh(service: ProjectService) -> ProjectService:
    """Reconcile the stored status with the process (also after a server restart, when the handle is gone)."""
    process = _running.get(service.service_id)
    if service.status == "RUNNING":
        if process is None:
            service.status, service.pid, service.stopped_at = "STOPPED", None, utcnow()
        elif process.poll() is not None:
            service.status, service.exit_code, service.stopped_at = "EXITED", process.returncode, utcnow()
            _running.pop(service.service_id, None)
    return service


def _view(service: ProjectService) -> dict:
    return {"service_id": service.service_id, "name": service.name, "command": " ".join(service.command),
            "working_dir": service.working_dir, "port": service.port, "status": service.status,
            "exit_code": service.exit_code, "started_at": service.started_at, "stopped_at": service.stopped_at,
            "url": f"http://127.0.0.1:{service.port}" if service.port and service.status == "RUNNING" else None}


def _get(db: Session, project_id: str, name: str, *, lock: bool = False) -> ProjectService:
    stmt = select(ProjectService).where(ProjectService.project_id == project_id, ProjectService.name == name)
    service = db.scalar(stmt.with_for_update() if lock else stmt)
    if service is None:
        raise HTTPException(404, "SERVICE_NOT_FOUND")
    return service


class ServiceIn(BaseModel):
    name: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]*$")
    command: list[str] = Field(min_length=1, max_length=20)
    working_dir: str = Field(default=".", max_length=512)
    port: int | None = Field(default=None, ge=1024, le=65535)


VIEWERS = ("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")


@router.get("/projects/{project_id}/services")
def list_services(project_id: str, principal: Principal = Depends(require_project_role(*VIEWERS)),
                  db: Session = Depends(get_db)):
    rows = db.scalars(select(ProjectService).where(ProjectService.project_id == project_id)
                      .order_by(ProjectService.name)).all()
    views = [_view(_refresh(s)) for s in rows]
    db.commit()
    return {"enabled": enabled(), "can_manage": principal.project_role in ("OWNER", "ADMIN"), "services": views}


@router.post("/projects/{project_id}/services", status_code=201)
def register_service(project_id: str, payload: ServiceIn,
                     principal: Principal = Depends(require_project_role("OWNER", "ADMIN")),
                     db: Session = Depends(get_db)):
    try:
        check_service_command(payload.command)
    except ToolError as exc:
        raise HTTPException(422, f"COMMAND_NOT_ALLOWED: {exc}") from exc
    _inside(_repo(db, project_id), payload.working_dir)
    service = ProjectService(project_id=project_id, name=payload.name, command=payload.command,
                             working_dir=payload.working_dir, port=payload.port,
                             created_by_user_id=principal.user_id)
    db.add(service)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "SERVICE_NAME_TAKEN") from exc
    audit(db, "SERVICE_REGISTERED", "project_service", service.service_id, actor_id=principal.user_id,
          project_id=project_id, metadata={"name": payload.name, "command": payload.command})
    db.commit()
    return _view(service)


@router.post("/projects/{project_id}/services/{name}/start")
def start_service(project_id: str, name: str, principal: Principal = Depends(require_project_role("OWNER", "ADMIN")),
                  db: Session = Depends(get_db)):
    if not enabled():
        raise HTTPException(403, "LOCAL_SERVICES_DISABLED: set ST_ALLOW_LOCAL_SERVICES=true on this machine to allow it")
    service = _refresh(_get(db, project_id, name, lock=True))
    if service.status == "RUNNING":
        return _view(service)
    try:
        check_service_command(service.command)  # re-checked: the allowlist may have tightened since registration
    except ToolError as exc:
        raise HTTPException(422, f"COMMAND_NOT_ALLOWED: {exc}") from exc
    cwd = _inside(_repo(db, project_id), service.working_dir)
    env = {key: os.environ[key] for key in SAFE_ENV if key in os.environ}
    if service.port:
        env["PORT"] = str(service.port)
    log = log_root() / project_id / f"{service.name}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    executable = service.command[0].lower().removesuffix(".exe")
    program = sys.executable if executable == "python" else shutil.which(executable)
    if program is None:
        raise HTTPException(422, f"SERVICE_START_FAILED: {executable} is not installed on this machine")
    with _lock, log.open("ab") as out:
        try:
            process = subprocess.Popen([program, *service.command[1:]], cwd=cwd, env=env, stdout=out,
                                       stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, shell=False)
        except OSError as exc:
            raise HTTPException(422, f"SERVICE_START_FAILED: {exc.strerror or exc}") from exc
        _running[service.service_id] = process
    service.status, service.pid, service.exit_code = "RUNNING", process.pid, None
    service.started_at, service.stopped_at = utcnow(), None
    audit(db, "SERVICE_STARTED", "project_service", service.service_id, actor_id=principal.user_id,
          project_id=project_id, metadata={"name": name})
    db.commit()
    return _view(service)


@router.post("/projects/{project_id}/services/{name}/stop")
def stop_service(project_id: str, name: str, principal: Principal = Depends(require_project_role("OWNER", "ADMIN")),
                 db: Session = Depends(get_db)):
    service = _get(db, project_id, name, lock=True)
    with _lock:
        process = _running.pop(service.service_id, None)
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    service.status, service.pid, service.stopped_at = "STOPPED", None, utcnow()
    service.exit_code = process.returncode if process is not None else service.exit_code
    audit(db, "SERVICE_STOPPED", "project_service", service.service_id, actor_id=principal.user_id,
          project_id=project_id, metadata={"name": name})
    db.commit()
    return _view(service)


@router.get("/projects/{project_id}/services/{name}/logs")
def service_logs(project_id: str, name: str,
                 principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "MEMBER")),
                 db: Session = Depends(get_db)):
    service = _get(db, project_id, name)
    log = log_root() / project_id / f"{service.name}.log"
    if not log.exists():
        return {"name": name, "lines": []}
    with log.open("rb") as handle:
        handle.seek(max(0, log.stat().st_size - LOG_TAIL_BYTES))
        text = handle.read().decode("utf-8", errors="replace")
    return {"name": name, "lines": redact(text).splitlines()[-200:]}


@router.delete("/projects/{project_id}/services/{name}", status_code=204)
def remove_service(project_id: str, name: str, principal: Principal = Depends(require_project_role("OWNER", "ADMIN")),
                   db: Session = Depends(get_db)):
    service = _refresh(_get(db, project_id, name, lock=True))
    if service.status == "RUNNING":
        raise HTTPException(409, "SERVICE_RUNNING: stop it first")
    audit(db, "SERVICE_REMOVED", "project_service", service.service_id, actor_id=principal.user_id,
          project_id=project_id, metadata={"name": name})
    db.delete(service)
    db.commit()


def stop_all() -> None:
    """On shutdown: no orphaned processes."""
    with _lock:
        for process in list(_running.values()):
            if process.poll() is None:
                process.terminate()
        _running.clear()
