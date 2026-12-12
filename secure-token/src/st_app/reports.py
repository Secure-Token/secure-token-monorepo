"""Downloads: a task's generated documents, a task report and a project report, as Markdown or PDF.

Every role that can open the task or project may download (VIEWER included: reading and reports is what a viewer
does). Task routes are scoped by the authorization middleware; the project report checks membership itself.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .authz import Principal, require_project_role
from .database import get_db
from .harness_models import ExecutionPlan, PlanTask
from .metrics import usage_report
from .models import Project, Requirement, RequirementVersion, Task

router = APIRouter()
FORMATS = ("md", "pdf")


# ----------------------------------------------------------------------------------------------- rendering
def _latin(text: str) -> str:
    """The PDF core fonts are Latin-1: map common typography, drop what cannot be shown."""
    table = {"—": "-", "–": "-", "‘": "'", "’": "'", "“": '"', "”": '"',
             "…": "...", "•": "-", " ": " ", "→": "->", "←": "<-", "✓": "v",
             "·": "-"}
    return "".join(table.get(ch, ch) for ch in text).encode("latin-1", "replace").decode("latin-1")


def markdown_to_pdf(markdown: str, title: str) -> bytes:
    from fpdf import FPDF  # imported lazily: only downloads need it

    pdf = FPDF(format="A4")
    pdf.set_title(_latin(title))
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()
    width = pdf.w - pdf.l_margin - pdf.r_margin
    in_code = False
    for raw in markdown.splitlines():
        line = raw.rstrip()
        if line.startswith("```"):
            in_code = not in_code
            continue
        pdf.set_x(pdf.l_margin)
        if in_code:
            pdf.set_font("Courier", size=8)
            pdf.multi_cell(width, 4, _latin(line) or " ")
            continue
        heading = re.match(r"^(#{1,4})\s+(.*)$", line)
        if heading:
            size = {1: 16, 2: 13, 3: 11, 4: 10}[len(heading.group(1))]
            pdf.ln(2)
            pdf.set_font("Helvetica", "B", size)
            pdf.multi_cell(width, size * 0.5, _latin(_plain(heading.group(2))))
            continue
        if not line.strip():
            pdf.ln(2)
            continue
        if re.fullmatch(r"\|?\s*:?-{2,}.*", line):  # table separator row
            continue
        pdf.set_font("Helvetica", size=10)
        bullet = re.match(r"^(\s*)[-*]\s+(.*)$", line)
        text = _plain(line)
        if bullet:
            text = "- " + _plain(bullet.group(2))
            pdf.set_x(pdf.l_margin + 4 + min(len(bullet.group(1)), 8) * 2)
            pdf.multi_cell(width - 4, 5, _latin(text))
        else:
            pdf.multi_cell(width, 5, _latin(text.replace("|", "  ")))
    return bytes(pdf.output())


def _plain(text: str) -> str:
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    return text.lstrip("> ").strip()


def _respond(markdown: str, filename: str, fmt: str) -> Response:
    if fmt not in FORMATS:
        raise HTTPException(422, "format must be md or pdf")
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", filename).strip("-")[:80] or "document"
    if fmt == "pdf":
        return Response(markdown_to_pdf(markdown, filename), media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="{safe}.pdf"'})
    return Response(markdown.encode("utf-8"), media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{safe}.md"'})


# ----------------------------------------------------------------------------------------------- data
def _latest_version(db: Session, task_id: str) -> RequirementVersion | None:
    requirement = db.scalars(select(Requirement).where(Requirement.task_id == task_id)).first()
    if requirement is None:
        return None
    return db.scalars(select(RequirementVersion).where(RequirementVersion.requirement_id == requirement.requirement_id)
                      .order_by(RequirementVersion.version_no.desc())).first()


def _task(db: Session, task_id: str) -> Task:
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(404, "task not found")
    return task


def _tokens(report: dict) -> int:
    return int((report.get("central") or {}).get("total_tokens", 0)) + int((report.get("local") or {}).get("total_tokens", 0))


def task_report_markdown(db: Session, task: Task) -> str:
    version = _latest_version(db, task.task_id)
    spec = (version.formal_spec_json or {}) if version else {}
    docs: dict = spec.get("generated_documents") or {}
    lines = [f"# Task report - {task.raw_request.splitlines()[0][:120]}", "",
             f"- Kind: {spec.get('task_kind', 'unknown')}", f"- State: {task.state}",
             f"- Outcome: {task.final_outcome or 'not finished'}",
             f"- Created: {task.created_at:%Y-%m-%d %H:%M} UTC",
             f"- Report generated: {datetime.now(UTC):%Y-%m-%d %H:%M} UTC", "",
             "## Request", "", task.raw_request, ""]
    if version is not None:
        lines += [f"## Approved requirement (v1.{version.version_no - 1}, {version.approval_state})", "",
                  version.description or "", ""]
    plans = db.scalars(select(ExecutionPlan).where(ExecutionPlan.task_id == task.task_id)
                       .order_by(ExecutionPlan.created_at.desc())).all()
    if plans:
        steps = db.scalars(select(PlanTask).where(PlanTask.plan_id == plans[0].plan_id)).all()
        lines += ["## Execution plan", "", "| Step | Agent | State |", "|---|---|---|"]
        lines += [f"| {s.title} | {s.role} | {s.state} |" for s in steps]
        lines.append("")
    usage = usage_report(db, task.project_id, task_ids={task.task_id})
    lines += ["## Token usage (provider-reported)", "", f"- Total tokens: {_tokens(usage):,}",
              f"- Calls by status: {dict(usage.get('call_status_counts') or {})}", ""]
    for body in docs.values():
        lines += ["", "---", "", body]
    return "\n".join(lines)


def project_report_markdown(db: Session, project: Project) -> str:
    tasks = db.scalars(select(Task).where(Task.project_id == project.project_id)
                       .order_by(Task.created_at.desc())).all()
    states = Counter(t.state for t in tasks)
    usage = usage_report(db, project.project_id)
    lines = [f"# Project report - {project.name}", "",
             f"- Report generated: {datetime.now(UTC):%Y-%m-%d %H:%M} UTC",
             f"- Tasks: {len(tasks)}", f"- Total tokens (provider-reported): {_tokens(usage):,}", "",
             "## Tasks by state", ""] + [f"- {s}: {n}" for s, n in states.most_common()] + [
             "", "## Tasks", "", "| Created | Request | State | Outcome |", "|---|---|---|---|"]
    for t in tasks[:500]:
        request = t.raw_request.splitlines()[0][:90].replace("|", "/")
        lines.append(f"| {t.created_at:%Y-%m-%d} | {request} | {t.state} | {t.final_outcome or '-'} |")
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------------------------------------- routes
@router.get("/api/tasks/{task_id}/documents/{name}/download")
def download_document(task_id: str, name: str, format: str = "md", db: Session = Depends(get_db)):
    task = _task(db, task_id)
    version = _latest_version(db, task_id)
    docs: dict = ((version.formal_spec_json or {}) if version else {}).get("generated_documents") or {}
    body = docs.get(name.lower())
    if body is None:
        raise HTTPException(404, "no such document for this task; generate the documents first")
    return _respond(body, f"{name.upper()}-{task.raw_request[:40]}", format)


@router.get("/api/tasks/{task_id}/report")
def download_task_report(task_id: str, format: str = "md", db: Session = Depends(get_db)):
    task = _task(db, task_id)
    return _respond(task_report_markdown(db, task), f"task-report-{task.raw_request[:40]}", format)


@router.get("/api/v1/projects/{project_id}/report")
def download_project_report(project_id: str, format: str = "md",
                            principal: Principal = Depends(require_project_role("OWNER", "ADMIN", "REVIEWER",
                                                                                "MEMBER", "VIEWER")),
                            db: Session = Depends(get_db)):
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(404, "project not found")
    return _respond(project_report_markdown(db, project), f"project-report-{project.name}", format)
