"""Uploads, @-tagged files, file search, explicit agent runs and feedback."""
from __future__ import annotations

import io
import zipfile

import pytest

from src.st_app.context_service import index_repository
from src.st_app.database import SessionLocal
from src.st_app.main import app
from src.st_app.workspace_routes import InputRejected, classify_upload
from tests.integration.test_identity_rbac import (
    enroll_totp_and_reauth,
    invite_and_join,
    new_project,
)
from tests.support import user_client


@pytest.fixture
def ws(tmp_path):
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop" / "cart.py").write_text("def total(items):\n    return sum(items)\n", encoding="utf-8")
    owner = user_client(app, "Ws Owner")
    enroll_totp_and_reauth(owner)
    project_id = new_project(owner, tmp_path)
    with SessionLocal() as db:
        index_repository(db, project_id, actor_type="USER", actor_id=owner.user_id, root=tmp_path)
        db.commit()
    viewer = invite_and_join(owner, project_id, "VIEWER", "Ws Viewer")
    task = owner.post("/api/tasks", json={"project_id": project_id, "user_id": owner.user_id,
                                          "raw_request": "fix total in cart"}).json()
    return {"owner": owner, "viewer": viewer, "project_id": project_id, "task_id": task["task_id"]}


def _zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


@pytest.mark.parametrize("name,data,problem", [
    ("notes.exe", b"MZ", "not accepted"),
    ("big.txt", b"x" * (25 * 1024 * 1024 + 1), "25 MB"),
    ("secret.env.txt", b"api_key = 'abcdefghijklmnop1234'", "secret"),
    ("fake.png", b"not a png", "does not match"),
    ("evil.zip", None, "traversal"),
    ("bad.txt", b"\xff\xfe\x00", "UTF-8"),
])
def test_uploads_are_rejected_with_a_reason(name, data, problem):
    if name == "evil.zip":
        data = _zip({"../escape.txt": b"x"})
    with pytest.raises(InputRejected, match=problem):
        classify_upload(name, data)


def test_allowed_files_are_classified():
    assert classify_upload("readme.md", b"# hi")[1] == "FILE"
    assert classify_upload("shot.png", b"\x89PNG\r\n\x1a\n....")[1] == "IMAGE"
    assert classify_upload("bundle.zip", _zip({"a/b.txt": b"ok"}))[1] == "ARCHIVE"


def test_upload_route_stores_accepted_and_records_rejected(ws):
    owner, task_id = ws["owner"], ws["task_id"]
    response = owner.post(f"/api/v1/tasks/{task_id}/inputs", files=[
        ("files", ("spec.md", b"# Spec\nMake total handle tax.", "text/markdown")),
        ("files", ("tool.exe", b"MZ..", "application/octet-stream")),
    ])
    assert response.status_code == 201, response.text
    rows = response.json()
    assert [r["status"] for r in rows] == ["ACCEPTED", "REJECTED"] and rows[0]["sha256"]
    listed = ws["viewer"].get(f"/api/v1/tasks/{task_id}/inputs").json()
    assert len(listed) == 2
    assert ws["viewer"].post(f"/api/v1/tasks/{task_id}/inputs",
                             files=[("files", ("a.md", b"x", "text/markdown"))]).status_code == 403


def test_file_search_and_tagging(ws):
    owner, project_id, task_id = ws["owner"], ws["project_id"], ws["task_id"]
    found = owner.get(f"/api/v1/projects/{project_id}/files", params={"q": "cart"}).json()
    assert "shop/cart.py" in found["files"]
    assert any(s["name"] == "total" for s in owner.get(f"/api/v1/projects/{project_id}/files",
                                                        params={"q": "tot"}).json()["symbols"])
    tagged = owner.post(f"/api/v1/tasks/{task_id}/inputs/tagged", json={"paths": ["shop/cart.py", "nope.py"]}).json()
    assert [t["status"] for t in tagged] == ["ACCEPTED", "REJECTED"]
    from src.st_app.workspace_routes import tagged_paths

    with SessionLocal() as db:
        assert tagged_paths(db, task_id) == ["shop/cart.py"]


def test_agent_run_needs_an_approved_baseline(ws):
    response = ws["owner"].post(f"/api/v1/tasks/{ws['task_id']}/agent-runs",
                                json={"role": "REVIEWER", "instruction": "review the cart module"})
    assert response.status_code == 409


def test_every_member_can_flag_output_and_owner_resolves(ws):
    viewer, owner, project_id, task_id = ws["viewer"], ws["owner"], ws["project_id"], ws["task_id"]
    given = viewer.post(f"/api/v1/tasks/{task_id}/feedback", json={
        "target_type": "SPEC", "category": "INCOMPLETE", "reason": "It ignores tax rounding."})
    assert given.status_code == 201, given.text
    assert viewer.post(f"/api/v1/tasks/{task_id}/feedback", json={
        "target_type": "SPEC", "category": "INCOMPLETE", "reason": ""}).status_code == 422
    mine = viewer.get(f"/api/v1/projects/{project_id}/feedback").json()
    assert len(mine) == 1
    fid = given.json()["feedback_id"]
    assert viewer.post(f"/api/v1/projects/{project_id}/feedback/{fid}/resolve",
                       json={"disposition": "FIXED"}).status_code == 403
    resolved = owner.post(f"/api/v1/projects/{project_id}/feedback/{fid}/resolve", json={"disposition": "ACCEPTED"})
    assert resolved.status_code == 200 and resolved.json()["disposition"] == "ACCEPTED"
