"""Model-written task documents (only those the kind needs), downloads as Markdown/PDF, reports, uploads read."""
from __future__ import annotations

import io
import re
import zipfile

import pytest

from src.st_app import doc_service, main, spec_service
from src.st_app.input_text import extract
from tests.support import ActorClient

client = ActorClient(main.app)


def approved_task(tmp_path, kind="BUILD", request="Add a CSV export"):
    user = client.post("/api/users", params={"display_name": "Docs"}).json()["user_id"]
    project = client.post("/api/projects", json={"owner_user_id": user, "name": "docs", "repository_path": str(tmp_path),
                                                 "is_authorized": True}).json()["project_id"]
    task = client.post("/api/tasks", json={"project_id": project, "user_id": user, "raw_request": request}).json()["task_id"]
    version = client.post(f"/api/tasks/{task}/requirements", json={
        "title": request, "description": "Export daily totals as CSV.", "formal_spec_json": {"task_kind": kind},
        "acceptance_criteria": [{"criterion_code": "AC-01", "description": "CSV has a header row"}],
    }).json()["requirement_version_id"]
    assert client.post(f"/api/requirements/{version}/approve", json={"approved_by": user}).status_code == 200
    return user, project, task


def written(prompt: str, *_args, **_kwargs) -> str:
    title = re.search(r"starts with '# ([^']+)'", prompt).group(1)
    sections = re.findall(r"^## (.+)$", prompt, re.MULTILINE)
    return f"# {title}\n\n" + "\n\n".join(f"## {s}\n\nCovered; see AC-01." for s in sections)


def test_build_gets_three_model_written_documents(tmp_path, monkeypatch):
    def model(_p, _t, *, prompt, validator, **_k):
        text = written(prompt)
        assert validator(text), "the stub writes what the validator demands"
        return text

    monkeypatch.setattr(spec_service, "_call", model)
    _, _, task = approved_task(tmp_path)
    docs = client.post(f"/api/tasks/{task}/generate-documents").json()["documents"]
    assert set(docs) == {"prd", "architecture", "sdd"}
    assert all("Template draft" not in body and "AC-01" in body for body in docs.values())
    assert "## Data flow" in docs["architecture"]


def test_fix_gets_one_spec_and_no_model_means_a_labelled_template(tmp_path, monkeypatch):
    def unreachable(*_a, **_k):
        raise spec_service.SpecGenerationError("no model")

    monkeypatch.setattr(spec_service, "_call", unreachable)
    _, _, task = approved_task(tmp_path, kind="FIX", request="Fix BOM handling")
    docs = client.post(f"/api/tasks/{task}/generate-documents").json()["documents"]
    assert list(docs) == ["spec"]
    assert "Template draft: no model was reachable" in docs["spec"]


def test_questions_get_no_documents(tmp_path):
    _, _, task = approved_task(tmp_path, kind="QUESTION", request="Where is the price formatted?")
    assert client.post(f"/api/tasks/{task}/generate-documents").status_code == 409


def test_validator_requires_sections_and_every_criterion():
    kind = doc_service.KINDS["SPEC"]
    good = "# x\n\n" + "\n\n".join(f"## {s}\n\nAC-01 ok" for s in kind.sections)
    assert doc_service.valid(good, kind, ["AC-01"])
    assert not doc_service.valid(good, kind, ["AC-01", "AC-02"])
    assert not doc_service.valid(good.replace("## Rollback\n\nAC-01 ok", "## Rollback\n\n"), kind, ["AC-01"])


def test_documents_and_reports_download_as_markdown_and_pdf(tmp_path, monkeypatch):
    monkeypatch.setattr(spec_service, "_call", lambda _p, _t, *, prompt, **_k: written(prompt))
    _, _project, task = approved_task(tmp_path)
    client.post(f"/api/tasks/{task}/generate-documents")
    md = client.get(f"/api/tasks/{task}/documents/prd/download", params={"format": "md"})
    assert md.status_code == 200 and md.headers["content-type"].startswith("text/markdown")
    assert "attachment" in md.headers["content-disposition"] and b"Product Requirements" in md.content
    pdf = client.get(f"/api/tasks/{task}/documents/PRD/download", params={"format": "pdf"})
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert client.get(f"/api/tasks/{task}/documents/nope/download").status_code == 404
    assert client.get(f"/api/tasks/{task}/documents/prd/download", params={"format": "exe"}).status_code == 422
    report = client.get(f"/api/tasks/{task}/report", params={"format": "pdf"})
    assert report.status_code == 200 and report.content.startswith(b"%PDF")
    assert b"Task report" in client.get(f"/api/tasks/{task}/report").content


def test_pdf_survives_unicode_and_tables():
    from src.st_app.reports import markdown_to_pdf

    data = markdown_to_pdf("# Título — ✓ 漢字\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n```\ncode\n```\n- bullet", "t")
    assert data.startswith(b"%PDF")


def _docx(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", f"<w:document><w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>")
    return buf.getvalue()


def _pdf(text: str) -> bytes:
    from fpdf import FPDF

    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.cell(0, 10, text)
    return bytes(pdf.output())


def test_uploaded_documents_are_read():
    assert "Export the totals" in extract("req.docx", _docx("Export the totals"))
    assert "Daily totals spec" in extract("spec.pdf", _pdf("Daily totals spec"))
    assert extract("notes.md", b"# Notes\nhello") == "# Notes\nhello"
    assert extract("bad.pdf", b"%PDF-garbage") == ""
    assert "[secret withheld]" in extract("cfg.txt", b"api_key = sk_live_1234567890abcdef")
    assert extract("image.png", b"\x89PNG") == ""


def test_handoff_captures_the_missing_pre_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(spec_service, "_call", lambda _p, _t, *, prompt, **_k: written(prompt))
    (tmp_path / "app.py").write_text("print('hi')\n", encoding="utf-8")
    _, _, task = approved_task(tmp_path)
    assert client.get(f"/api/tasks/{task}/snapshots").json() == []
    client.post(f"/api/tasks/{task}/generate-documents")
    handoff = client.post(f"/api/tasks/{task}/handoff")
    assert handoff.status_code == 200, handoff.text
    assert [s["snapshot_kind"] for s in client.get(f"/api/tasks/{task}/snapshots").json()].count("PRE") == 1
    assert client.post(f"/api/tasks/{task}/handoff").status_code == 409  # still once only


def test_declared_command_checks_can_be_run(tmp_path):
    from src.st_app.evaluation import CHECKS_KEY

    user = client.post("/api/users", params={"display_name": "Checker"}).json()["user_id"]
    project = client.post("/api/projects", json={"owner_user_id": user, "name": "chk", "repository_path": str(tmp_path),
                                                 "is_authorized": True}).json()["project_id"]
    task = client.post("/api/tasks", json={"project_id": project, "user_id": user, "raw_request": "x"}).json()["task_id"]
    assert client.post(f"/api/tasks/{task}/checks/run").status_code == 409  # nothing approved yet
    created = client.post(f"/api/tasks/{task}/requirements", json={
        "title": "x", "description": "x", "formal_spec_json": {CHECKS_KEY: {"AC-01": [
            {"type": "command", "tool_name": "run_command", "arguments": {"executable": "python", "arguments": ["-c", "pass"]}},
            {"type": "file_exists", "path": "README.md"}]}},
        "acceptance_criteria": [{"criterion_code": "AC-01", "description": "runs"}],
    })
    assert created.status_code in (200, 201), created.text
    version = created.json()["requirement_version_id"]
    client.post(f"/api/requirements/{version}/approve", json={"approved_by": user})
    ran = client.post(f"/api/tasks/{task}/checks/run")
    assert ran.status_code == 200, ran.text
    results = ran.json()["results"]
    assert len(results) == 1 and results[0]["criterion_code"] == "AC-01"  # file checks need no run


def test_a_second_generation_while_one_runs_is_refused(monkeypatch):
    """Regression (adversarial e2e): double clicks used to start several paid generations for one task."""
    from fastapi import HTTPException

    from src.st_app import main as main_module

    main_module._GENERATING.add("busy-task")
    try:
        with pytest.raises(HTTPException) as exc:
            main_module.generate_task_documents("busy-task", None)  # type: ignore[arg-type]
        assert exc.value.status_code == 409
    finally:
        main_module._GENERATING.discard("busy-task")
    assert "busy-task" not in main_module._GENERATING
