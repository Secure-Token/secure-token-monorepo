"""Local service control: owners/admins register and run an allowlisted command inside the repository, with a
minimal environment; off unless the operator allows it; members only watch."""
from __future__ import annotations

import os
import time
from uuid import uuid4

import pytest

from src.st_app import services_control
from src.st_app.database import SessionLocal
from src.st_app.identity_models import ProjectMembership
from src.st_app.main import app
from src.st_app.models import Project
from src.st_app.tools import ToolError
from tests.support import user_client


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("ST_SERVICE_LOG_ROOT", str(tmp_path / "logs"))
    repo = tmp_path / "repo"
    (repo / "web").mkdir(parents=True)
    (repo / "web" / "serve.py").write_text(
        "import os, time\nprint('serving on', os.environ.get('PORT'), flush=True)\n"
        "print('secret visible:', 'ST_SECRET_PROBE' in os.environ, flush=True)\ntime.sleep(60)\n", encoding="utf-8")
    owner, member = user_client(app, "Svc owner"), user_client(app, "Svc member")
    project_id = owner.post("/api/v1/projects", json={"name": f"svc-{uuid4().hex[:6]}"}).json()["project_id"]
    with SessionLocal() as db:
        row = db.get_one(Project, project_id)
        row.repository_path, row.is_authorized = str(repo), True
        db.add(ProjectMembership(project_id=project_id, user_id=member.user_id, role="MEMBER",
                                 membership_status="ACTIVE"))
        db.commit()
    yield {"owner": owner, "member": member, "id": project_id}
    services_control.stop_all()


@pytest.mark.parametrize("command", [
    ["bash", "-c", "rm -rf /"], ["python", "-c", "import os; os.system('x')"], ["npm", "install", "left-pad"],
    ["python", "-m", "pip", "install", "x"], ["node", "-e", "require('child_process')"],
    ["/usr/bin/python", "app.py"], ["python", "app.py", "&&", "curl", "evil"], ["npm", "run", "dev%PATH%"],
])
def test_dangerous_service_commands_are_refused(command):
    with pytest.raises(ToolError):
        services_control.check_service_command(command)


def test_owner_runs_a_service_with_a_clean_environment_and_members_only_watch(project, monkeypatch):
    owner, member, project_id = project["owner"], project["member"], project["id"]
    base = f"/api/v1/projects/{project_id}/services"
    spec = {"name": "web", "command": ["python", "serve.py"], "working_dir": "web", "port": 8765}
    assert member.post(base, json=spec).status_code == 403
    assert owner.post(base, json={**spec, "working_dir": "../.."}).status_code == 422
    assert owner.post(base, json={**spec, "name": "bad", "command": ["python", "-c", "print(1)"]}).status_code == 422
    assert owner.post(base, json=spec).status_code == 201
    assert owner.post(base, json=spec).status_code == 409  # one name per project

    monkeypatch.delenv("ST_ALLOW_LOCAL_SERVICES", raising=False)
    off = owner.post(f"{base}/web/start")
    assert off.status_code == 403 and "LOCAL_SERVICES_DISABLED" in off.text

    monkeypatch.setenv("ST_ALLOW_LOCAL_SERVICES", "true")
    monkeypatch.setenv("ST_SECRET_PROBE", "should-not-leak")
    assert member.post(f"{base}/web/start").status_code == 403
    started = owner.post(f"{base}/web/start")
    assert started.status_code == 200 and started.json()["status"] == "RUNNING"
    assert started.json()["url"] == "http://127.0.0.1:8765"
    listed = member.get(base).json()
    assert listed["can_manage"] is False and listed["services"][0]["status"] == "RUNNING"

    deadline = time.time() + 15
    lines: list[str] = []
    while time.time() < deadline and not any("secret visible" in line for line in lines):
        time.sleep(0.3)
        lines = member.get(f"{base}/web/logs").json()["lines"]
    assert "serving on 8765" in lines and "secret visible: False" in lines  # the server's secrets stay behind
    assert owner.delete(f"{base}/web").status_code == 409  # stop it first
    stopped = owner.post(f"{base}/web/stop")
    assert stopped.status_code == 200 and stopped.json()["status"] == "STOPPED"
    assert owner.delete(f"{base}/web").status_code == 204
    assert os.environ.get("ST_SECRET_PROBE") == "should-not-leak"
