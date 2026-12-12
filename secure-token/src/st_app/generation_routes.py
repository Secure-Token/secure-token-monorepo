"""Routes: design/image generation and plan templates."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .authz import Principal, require_project_role, task_in_scope
from .context_models import ArtifactRegistry
from .context_service import read_artifact_bytes
from .database import get_db
from .generation import DESIGN_KINDS, GenerationError, generate_design
from .generation_models import PlanTemplate
from .harness_models import ExecutionPlan, PlanTask, PlanTaskDependency
from .identity import audit

router = APIRouter(prefix="/api/v1", tags=["generation"])
ANY_ROLE = ("OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER")
CREATORS = ("OWNER", "ADMIN", "MEMBER")
HEX_COLOUR = r"^#[0-9A-Fa-f]{3,8}$"


# ===================================================================== designs
class DesignIn(BaseModel):
    kind: str = Field(pattern="^(" + "|".join(DESIGN_KINDS) + ")$")
    brief: str = Field(min_length=5, max_length=4000)
    task_id: str | None = Field(default=None, max_length=36)
    width: int = Field(default=800, ge=16, le=4096)
    height: int = Field(default=600, ge=16, le=4096)
    palette: list[str] | None = Field(default=None, max_length=8)
    raster: bool = False


@router.post("/projects/{project_id}/designs", status_code=201)
async def create_design(project_id: str, body: DesignIn,
                        principal: Principal = Depends(require_project_role(*CREATORS)),
                        db: Session = Depends(get_db)):
    """Generate a diagram, icon, logo, illustration, chart or UI mockup as sanitized SVG (PNG only on request
    with an image provider configured)."""
    import re
    if body.palette and not all(re.match(HEX_COLOUR, c) for c in body.palette):
        raise HTTPException(422, "INVALID_PALETTE: colours must be hex, e.g. #1f6feb")
    if body.task_id:
        task_in_scope(db, principal, body.task_id)
    try:
        result = await generate_design(db, project_id=project_id, user_id=principal.user_id, kind=body.kind,
                                       brief=body.brief, task_id=body.task_id, width=body.width, height=body.height,
                                       palette=body.palette, raster=body.raster)
    except GenerationError as exc:
        db.rollback()
        raise HTTPException(exc.status, f"{exc.code}: {exc.message}") from exc
    except ValueError as exc:  # every configured model failed
        db.rollback()
        raise HTTPException(503, f"MODEL_UNAVAILABLE: {exc}") from exc
    db.commit()
    return result


@router.get("/projects/{project_id}/designs")
def list_designs(project_id: str, _principal: Principal = Depends(require_project_role(*ANY_ROLE)),
                 db: Session = Depends(get_db)):
    rows = db.scalars(select(ArtifactRegistry).where(ArtifactRegistry.project_id == project_id,
                                                     ArtifactRegistry.artifact_kind.like("DESIGN_%"),
                                                     ArtifactRegistry.lifecycle_state == "ACTIVE")
                      .order_by(ArtifactRegistry.created_at.desc()).limit(200))
    return [{"artifact_id": a.artifact_id, "kind": a.artifact_kind.removeprefix("DESIGN_"), "mime_type": a.mime_type,
             "byte_size": a.byte_size, "task_id": a.task_id, "created_at": a.created_at,
             "brief": (a.source_ref or {}).get("brief"), "format": (a.source_ref or {}).get("format"),
             "fallback_reason": (a.source_ref or {}).get("fallback_reason")} for a in rows]


@router.get("/projects/{project_id}/designs/{artifact_id}/content")
def design_content(project_id: str, artifact_id: str, principal: Principal = Depends(require_project_role(*ANY_ROLE)),
                   db: Session = Depends(get_db)):
    artifact = db.get(ArtifactRegistry, artifact_id)
    if artifact is None or artifact.project_id != project_id or not artifact.artifact_kind.startswith("DESIGN_"):
        raise HTTPException(404, "NOT_FOUND")
    data = read_artifact_bytes(db, artifact_id, actor_type="USER", actor_id=principal.user_id, purpose="design-view")
    db.commit()
    # Sanitized at generation, and served so a browser can never run anything in it even if opened directly.
    return Response(data, media_type=artifact.mime_type, headers={
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox",
        "X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600"})


# ===================================================================== plan templates
class SaveTemplateIn(BaseModel):
    name: str = Field(min_length=3, max_length=120)
    description: str | None = Field(default=None, max_length=2000)


class UseTemplateIn(BaseModel):
    template_id: str = Field(min_length=1, max_length=36)
    write_paths: dict[str, list[str]] = Field(default_factory=dict)  # task_key -> paths for this use


def _template_view(t: PlanTemplate) -> dict:
    return {"template_id": t.template_id, "name": t.name, "description": t.description, "tasks": t.tasks,
            "task_count": len(t.tasks), "source_plan_id": t.source_plan_id, "created_by": t.created_by,
            "use_count": t.use_count, "created_at": t.created_at}


@router.post("/tasks/{task_id}/plans/{plan_id}/template", status_code=201)
def save_template(task_id: str, plan_id: str, body: SaveTemplateIn,
                  principal: Principal = Depends(require_project_role(*CREATORS)), db: Session = Depends(get_db)):
    """Save a fully successful plan's structure (roles, objectives, tools, checks, dependencies) as a template."""
    task_in_scope(db, principal, task_id)
    plan = db.get(ExecutionPlan, plan_id)
    if plan is None or plan.task_id != task_id:
        raise HTTPException(404, "NOT_FOUND")
    rows = list(db.scalars(select(PlanTask).where(PlanTask.plan_id == plan_id,
                                                  PlanTask.task_type != "CONFLICT_RESOLUTION")))
    if not rows or any(r.state != "SUCCEEDED" for r in rows):
        raise HTTPException(409, "PLAN_NOT_SUCCEEDED: only a plan whose every task succeeded can become a template")
    key_of = {r.plan_task_id: r.task_key for r in rows}
    deps: dict[str, list[str]] = {r.task_key: [] for r in rows}
    for dep in db.scalars(select(PlanTaskDependency).where(PlanTaskDependency.plan_task_id.in_(list(key_of)))):
        if dep.depends_on_plan_task_id in key_of:
            deps[key_of[dep.plan_task_id]].append(key_of[dep.depends_on_plan_task_id])
    tasks = [{"task_key": r.task_key, "title": r.title, "task_type": r.task_type, "role": r.role,
              "objective": r.objective, "owner_type": r.owner_type, "depends_on": sorted(deps[r.task_key]),
              "write_paths": list(r.write_paths or []), "allowed_tools": list(r.allowed_tools or []),
              "verification": r.verification or None, "priority": r.priority, "retry_cap": r.retry_cap}
             for r in sorted(rows, key=lambda r: (r.priority, r.task_key))]
    template = PlanTemplate(project_id=plan.project_id, name=body.name, description=body.description, tasks=tasks,
                            source_plan_id=plan_id, created_by=principal.user_id)
    db.add(template)
    db.flush()
    audit(db, "PLAN_TEMPLATE_SAVED", "plan_template", template.template_id, actor_id=principal.user_id,
          project_id=plan.project_id, metadata={"source_plan_id": plan_id, "tasks": len(tasks)})
    db.commit()
    return _template_view(template)


@router.get("/projects/{project_id}/templates")
def list_templates(project_id: str, _principal: Principal = Depends(require_project_role(*ANY_ROLE)),
                   db: Session = Depends(get_db)):
    rows = db.scalars(select(PlanTemplate).where(PlanTemplate.project_id == project_id)
                      .order_by(PlanTemplate.use_count.desc(), PlanTemplate.created_at.desc()))
    return [_template_view(t) for t in rows]


@router.delete("/projects/{project_id}/templates/{template_id}")
def delete_template(project_id: str, template_id: str, principal: Principal = Depends(require_project_role(*CREATORS)),
                    db: Session = Depends(get_db)):
    template = db.get(PlanTemplate, template_id)
    if template is None or template.project_id != project_id:
        raise HTTPException(404, "NOT_FOUND")
    if principal.project_role not in ("OWNER", "ADMIN") and template.created_by != principal.user_id:
        raise HTTPException(403, "FORBIDDEN: only its author or an admin may delete a template")
    db.delete(template)
    audit(db, "PLAN_TEMPLATE_DELETED", "plan_template", template_id, actor_id=principal.user_id, project_id=project_id)
    db.commit()
    return {"deleted": template_id}


@router.post("/tasks/{task_id}/plans/from-template", status_code=201)
def plan_from_template(task_id: str, body: UseTemplateIn,
                       principal: Principal = Depends(require_project_role(*CREATORS)), db: Session = Depends(get_db)):
    """A new plan from a template: no planning model call. Agents are chosen for each role in this project; the
    same gates as any plan apply (approved requirement, approved snapshot, accepted artifacts)."""
    from .agent_catalog import select_agent
    from .harness import HarnessError, TaskSpec, create_plan
    from .harness_routes import _plan_view

    task = task_in_scope(db, principal, task_id)
    template = db.get(PlanTemplate, body.template_id)
    if template is None or template.project_id != task.project_id:
        raise HTTPException(404, "NOT_FOUND")
    specs = []
    for t in template.tasks:
        owner_id = principal.user_id
        if t["owner_type"] == "AGENT":
            owner_id = select_agent(db, task.project_id, t["role"], principal.user_id)
        specs.append(TaskSpec(task_key=t["task_key"], title=t["title"], task_type=t["task_type"], role=t["role"],
                              objective=t["objective"], owner_type=t["owner_type"], owner_id=owner_id,
                              depends_on=tuple(t["depends_on"]),
                              write_paths=tuple(body.write_paths.get(t["task_key"], t["write_paths"])),
                              allowed_tools=tuple(t["allowed_tools"]), verification=t.get("verification"),
                              priority=t.get("priority", 0), retry_cap=t.get("retry_cap", 2)))
    try:
        plan = create_plan(db, task_id, specs, created_by_user_id=principal.user_id,
                           actor_role=principal.project_role or "MEMBER")
    except HarnessError as error:
        db.rollback()
        raise HTTPException(error.status, f"{error.code}: {error}") from error
    from .planner import grant_plan_agents

    grant_plan_agents(db, plan, specs, principal.user_id)  # same least-privilege, task-scoped grants as auto plans
    template.use_count += 1
    audit(db, "PLAN_FROM_TEMPLATE", "plan_template", template.template_id, actor_id=principal.user_id,
          project_id=task.project_id, metadata={"plan_id": plan.plan_id})
    db.commit()
    return {**_plan_view(db, plan), "template_id": template.template_id}
