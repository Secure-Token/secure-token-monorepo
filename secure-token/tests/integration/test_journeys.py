"""User journeys UC1-UC6 (UC7, the Pool, is tests/integration/test_pool_e2e.py), end to end through the HTTP API and the real worker.

The model is a deterministic ScriptedEngineer that behaves like a capable coding model: it only sees the prompt the
worker builds (task objective, handed-off findings, redacted tool output) and answers with tool actions. Everything
else is the real product: invitations and RBAC, snapshot approval, artifact gate, auto-planner, agent grants, tool
sandbox, verification, independent review, merge and evaluation. Live-model runs are in scripts/capability_run.py.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from src.st_app import core_llm
from src.st_app.context_service import index_repository
from src.st_app.database import SessionLocal
from src.st_app.gateway import ProviderGateway, register_model
from src.st_app.harness_models import AgentHandoff, PlanTask
from src.st_app.main import app
from src.st_app.models import (
    AcceptanceCriterion,
    ProjectSnapshot,
    Requirement,
    RequirementVersion,
    Task,
    utcnow,
)
from src.st_app.services import snapshot_directory
from src.st_app.snapshots import manifest_hash
from src.st_app.worker import run_once
from tests.integration.test_context_retrieval import accept_selected_artifacts
from tests.integration.test_gateway import openai_ok
from tests.integration.test_identity_rbac import enroll_totp_and_reauth, invite_and_join
from tests.support import user_client

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
VERIFY = "python -m unittest discover -s tests -t ."
AGENT_TOOLS = {
    "CONTEXT_CURATOR": ["read_file", "list_directory", "search_code"],
    "PLANNER": ["read_file", "list_directory", "search_code"],
    "IMPLEMENTER": ["read_file", "list_directory", "search_code", "create_file", "modify_file", "apply_patch"],
    "TESTER": ["read_file", "list_directory", "search_code", "run_tests"],
}


# ------------------------------------------------------------------ scripted model
def _section(prompt: str, start: str, end: str) -> str:
    match = re.search(re.escape(start) + r"(.*?)" + re.escape(end), prompt, flags=re.DOTALL)
    return match.group(1) if match else ""


TODO_APP = '''"""Command-line todo list persisted to a JSON file."""
import argparse
import json
from pathlib import Path


def load(path):
    path = Path(path)
    return json.loads(path.read_text()) if path.exists() else []


def save(path, items):
    Path(path).write_text(json.dumps(items))


def add(path, title):
    items = load(path)
    items.append({"id": len(items) + 1, "title": title, "done": False})
    save(path, items)
    return items[-1]


def list_items(path):
    return load(path)


def done(path, item_id):
    items = load(path)
    for item in items:
        if item["id"] == item_id:
            item["done"] = True
            save(path, items)
            return item
    raise KeyError(item_id)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="todo")
    parser.add_argument("--file", default="todo.json")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("add").add_argument("title")
    sub.add_parser("list")
    sub.add_parser("done").add_argument("item_id", type=int)
    args = parser.parse_args(argv)
    if args.command == "add":
        print(add(args.file, args.title)["id"])
    elif args.command == "list":
        for item in list_items(args.file):
            print(f"{item['id']} [{'x' if item['done'] else ' '}] {item['title']}")
    else:
        done(args.file, args.item_id)


if __name__ == "__main__":
    main()
'''

TODO_TESTS = '''import tempfile
import unittest
from pathlib import Path

from todo.app import add, done, list_items


class TodoTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "todo.json"

    def test_add_then_list(self):
        add(self.path, "write tests")
        self.assertEqual([i["title"] for i in list_items(self.path)], ["write tests"])

    def test_done_marks_item(self):
        item = add(self.path, "ship")
        done(self.path, item["id"])
        self.assertTrue(list_items(self.path)[0]["done"])

    def test_done_unknown_item_raises(self):
        with self.assertRaises(KeyError):
            done(self.path, 99)
'''


class ScriptedEngineer:
    """Answers each agent step from what the prompt shows, like a model would. `wrong_first_fix` makes the first
    patch attempt subtly wrong so the verification-failure -> bounded-retry path is exercised."""

    def __init__(self, wrong_first_fix: bool = False):
        self.prompts: list[str] = []
        self.fix_attempts = 0
        self.wrong_first_fix = wrong_first_fix

    def infer(self, prompt, model, timeout_seconds=30.0, max_output_tokens=None, response_schema=None,
              temperature=None):
        self.prompts.append(prompt)
        return openai_ok(text_out=json.dumps(self.decide(prompt)))

    def decide(self, prompt: str) -> dict:
        if prompt.startswith("# You are the reviewer"):  # lean review: one call over the merged diff
            files = re.findall(r"^\+\+\+ b/(\S+)", prompt, flags=re.MULTILINE)
            return {"summary": f"change confined to {', '.join(files) or 'nothing'}; matches the request",
                    "approve": True, "unmapped_changes": [], "criteria_without_evidence": [], "concerns": []}
        objective = _section(prompt, "# Task\n", "\nAllowed tools")
        latest = _section(prompt, "Latest tool output (redacted, truncated):\n", "\nReply with JSON")
        if "Reproduce the reported defect" in objective:
            if "[read_file]" not in latest:
                return {"actions": [{"tool": "search_code", "arguments": {"pattern": "def page_count"}},
                                    {"tool": "read_file", "arguments": {"path": "src/pager.py"}}],
                        "summary": "locating page_count", "done": False}
            cause = "floor division `total // per_page` drops the partial last page" \
                if "total // per_page" in latest else "unclear"
            return {"actions": [], "summary": f"Root cause in src/pager.py page_count: {cause}.", "done": True}
        if "Apply the minimal fix" in objective:
            if "[read_file]" not in latest or latest.rfind("[verification]") > latest.rfind("[read_file]"):
                return {"actions": [{"tool": "read_file", "arguments": {"path": "src/pager.py"}}],
                        "summary": "reading the file to patch", "done": False}
            line = re.search(r"return [^\n]*per_page[^\n]*", latest.split("def page_count", 1)[-1])
            self.fix_attempts += 1
            after = "return total // per_page + 1" if self.wrong_first_fix and self.fix_attempts == 1 \
                else "return (total + per_page - 1) // per_page"
            return {"actions": [{"tool": "apply_patch", "arguments": {"path": "src/pager.py", "hunks": [
                {"before": line.group(0) if line else "return total // per_page", "after": after}]}}],
                    "summary": f"ceiling division ({after})", "done": True}
        if objective.startswith("Implement module todo"):
            return {"actions": [{"tool": "create_file", "arguments": {"path": "todo/__init__.py", "content": ""}},
                                {"tool": "create_file", "arguments": {"path": "todo/app.py", "content": TODO_APP}}],
                    "summary": "todo package with add/list/done and a CLI", "done": True}
        if objective.startswith("Write automated tests"):
            return {"actions": [{"tool": "create_file", "arguments": {"path": "tests/__init__.py", "content": ""}},
                                {"tool": "create_file", "arguments": {"path": "tests/test_todo.py",
                                                                      "content": TODO_TESTS}}],
                    "summary": "unit tests for add, list and done", "done": True}
        # research, design and the tester: read-only look around, then report
        return {"actions": [{"tool": "list_directory", "arguments": {"path": "."}}],
                "summary": "surveyed repository layout", "done": True}


@pytest.fixture
def engineer(monkeypatch):
    def install(model: ScriptedEngineer) -> ScriptedEngineer:
        monkeypatch.setattr(core_llm, "GATEWAY", ProviderGateway(adapters={"openai": model}, sleep=lambda _s: None,
                                                                 jitter=lambda: 0.5))
        return model

    tag = uuid4().hex[:8]
    with SessionLocal() as db:
        register_model(db, provider="openai", model_key=f"journey-{tag}", version="1", locality="CENTRAL",
                       context_window=128000, max_output_tokens=8192, data_classes=["PROJECT_SHARED"],
                       capabilities=["structured_output"], structured_output=True,
                       benchmark_profile={"CODE": {"quality_gate_passed": True, "critical_recall": 1.0,
                                                   "mandatory_pass_rate": 0.99, "semantic_score": 0.9,
                                                   "expected_central_tokens": 1, "latency_p90_ms": 1,
                                                   "availability": 1.0}})
        db.commit()
    yield install
    with SessionLocal() as db:
        db.execute(text("UPDATE model_registry SET enabled = FALSE WHERE model_key = :k"), {"k": f"journey-{tag}"})
        db.commit()


# ------------------------------------------------------------------ onboarding (UC1)
def onboard(tmp_path, fixture: str) -> dict:
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURES / fixture, repo)
    owner = user_client(app, "Journey Owner")
    enroll_totp_and_reauth(owner)
    created = owner.post("/api/v1/projects", json={"name": f"{fixture} project", "repository_path": str(repo)})
    assert created.status_code == 201, created.text
    project_id = created.json()["project_id"]
    team = {"owner": owner, "project_id": project_id, "repo": repo}
    for role, name in (("ADMIN", "Journey Admin"), ("MEMBER", "Journey Member"), ("VIEWER", "Journey Viewer")):
        team[role.lower()] = invite_and_join(owner, project_id, role, name)
    return team


def seed_task(team: dict, description: str, spec: dict, criteria: list[tuple[str, str]]) -> dict:
    """Intake output (analysis by a model is out of scope here): an approved R2 requirement and a captured PRE
    snapshot of the real repository bytes, bound to that requirement."""
    with SessionLocal() as db:
        task = Task(project_id=team["project_id"], user_id=team["owner"].user_id, raw_request=description,
                    state="CREATED")
        db.add(task)
        db.flush()
        requirement = Requirement(task_id=task.task_id, stable_identifier="REQ-1", title=description[:60])
        db.add(requirement)
        db.flush()
        version = RequirementVersion(requirement_id=requirement.requirement_id, version_no=1, readiness_state="R2",
                                     approval_state="APPROVED", description=description, formal_spec_json=spec,
                                     requirement_hash=uuid4().hex * 2, approved_at=utcnow(),
                                     approved_by_user_id=team["owner"].user_id)
        db.add(version)
        db.flush()
        for code, text_ in criteria:
            db.add(AcceptanceCriterion(requirement_version_id=version.requirement_version_id, criterion_code=code,
                                       description=text_, criticality="MANDATORY"))
        root, items = snapshot_directory(team["repo"], team["project_id"])
        manifest = {"items": items, "requirement_document": {"requirement_version_id": version.requirement_version_id}}
        snapshot = ProjectSnapshot(task_id=task.task_id, snapshot_kind="PRE", snapshot_hash=root,
                                   manifest_json=manifest, manifest_hash=manifest_hash(manifest), status="CAPTURED")
        db.add(snapshot)
        db.commit()
        return {"task_id": task.task_id, "snapshot_id": snapshot.project_snapshot_id, "root": root}


def approve_snapshot_and_artifacts(team: dict, seeded: dict) -> None:
    url = f"/api/v1/tasks/{seeded['task_id']}/snapshots/{seeded['snapshot_id']}/approve"
    assert team["member"].post(url, json={"root_hash": seeded["root"]}).status_code == 403
    wrong = team["admin"].post(url, json={"root_hash": "0" * 64})
    assert wrong.status_code == 422, wrong.text  # approval names the exact captured bytes
    approved = team["admin"].post(url, json={"root_hash": seeded["root"]})
    assert approved.status_code == 200, approved.text
    with SessionLocal() as db:
        accept_selected_artifacts(db, seeded["task_id"], team["owner"].user_id)


def provision_agents(team: dict, roles: list[str], task_id: str) -> dict[str, str]:
    agents = {}
    for role in roles:
        made = team["owner"].post(f"/api/v1/projects/{team['project_id']}/agents",
                                  json={"agent_name": role.lower(), "agent_type": role})
        assert made.status_code == 201, made.text
        agent_id = made.json()["agent_id"]
        granted = team["owner"].post(f"/api/v1/projects/{team['project_id']}/agent-grants", json={
            "agent_id": agent_id, "task_id": task_id, "allowed_tools": AGENT_TOOLS[role], "model_classes": ["CENTRAL", "LOCAL"],
            "expires_in_minutes": 120})
        assert granted.status_code == 201, granted.text
        agents[role] = agent_id
    with SessionLocal() as db:
        index_repository(db, team["project_id"], actor_type="USER", actor_id=team["owner"].user_id)
        db.commit()
    return agents


def review(team: dict, task_id: str, plan_task_id: str, reviewer: str = "member"):
    client = team[reviewer]
    item = client.get(f"/api/v1/tasks/{task_id}/review-items/PLAN_TASK/{plan_task_id}")
    assert item.status_code == 200, item.text
    return client.post(f"/api/v1/tasks/{task_id}/plan-tasks/{plan_task_id}/review", json={
        "approve": True, "notes": "verified evidence reviewed", "object_hash": item.json()["object_hash"],
        "expected_sequence": item.json()["sequence"]})


def drive(team: dict, task_id: str, plan_id: str, *, max_rounds: int = 30) -> dict[str, PlanTask]:
    """The worker executes; an independent human MEMBER reviews whatever reaches REVIEW_REQUIRED."""
    for _ in range(max_rounds):
        run_once("journey-worker", team["project_id"])
        rows = plan_rows(plan_id)
        for row in rows.values():
            if row.state == "REVIEW_REQUIRED":
                reviewed = review(team, task_id, row.plan_task_id)
                assert reviewed.status_code == 200, reviewed.text
        rows = plan_rows(plan_id)
        if all(r.state in ("SUCCEEDED", "FAILED", "BLOCKED", "CANCELLED") for r in rows.values()):
            return rows
    return plan_rows(plan_id)


def plan_rows(plan_id: str) -> dict[str, PlanTask]:
    with SessionLocal() as db:
        rows = db.scalars(select(PlanTask).where(PlanTask.plan_id == plan_id)).all()
        for row in rows:
            db.expunge(row)
        return {r.task_key: r for r in rows}


def auto_plan(team: dict, task_id: str, who: str = "member") -> dict:
    planned = team[who].post(f"/api/v1/tasks/{task_id}/plans/auto", json={})
    assert planned.status_code == 201, planned.text
    body = planned.json()
    activated = team[who].post(f"/api/v1/tasks/{task_id}/plans/{body['plan_id']}/activate")
    assert activated.status_code == 200, activated.text
    return body


def run_unittests(repo: Path) -> int:
    import subprocess
    import sys
    return subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."], cwd=repo,
                          capture_output=True, check=False).returncode


DEBUG_SPEC = {"task_category": "BUGFIX", "verification_command": VERIFY}
DEBUG_REQUEST = "The failing test shows an off-by-one: page_count drops the partial last page. Debug and fix it."


# ------------------------------------------------------------------ UC1 + UC2
def test_uc1_owner_onboards_a_team_and_each_role_gets_its_dashboard(tmp_path):
    team = onboard(tmp_path, "bugfix-repo")
    expected = {"owner": ("OWNER", "owner"), "admin": ("ADMIN", "admin"), "member": ("MEMBER", "work"),
                "viewer": ("VIEWER", "read")}
    for key, (role, path) in expected.items():
        me = team[key].get("/api/v1/me").json()
        entry = next(p for p in me["projects"] if p["project_id"] == team["project_id"])
        assert entry["role"] == role and entry["dashboard_route"].endswith(f"/{path}")
        dashboard = team[key].get(f"/api/v1/projects/{team['project_id']}/dashboard")
        assert dashboard.status_code == 200 and dashboard.json()["role"] == role
    owner_nav = team["owner"].get(f"/api/v1/projects/{team['project_id']}/dashboard").json()["navigation"]
    viewer_nav = team["viewer"].get(f"/api/v1/projects/{team['project_id']}/dashboard").json()["navigation"]
    assert "agents" in owner_nav and "agents" not in viewer_nav and "members" not in viewer_nav


def test_uc2_role_denials_are_enforced_by_the_server(tmp_path):
    team = onboard(tmp_path, "bugfix-repo")
    seeded = seed_task(team, DEBUG_REQUEST, DEBUG_SPEC, [("AC-1", "all pager tests pass")])
    snap = f"/api/v1/tasks/{seeded['task_id']}/snapshots/{seeded['snapshot_id']}/approve"
    assert team["member"].post(snap, json={"root_hash": seeded["root"]}).status_code == 403
    assert team["viewer"].post(snap, json={"root_hash": seeded["root"]}).status_code == 403
    assert team["viewer"].post(f"/api/v1/tasks/{seeded['task_id']}/plans/auto", json={}).status_code == 403
    assert team["member"].post(f"/api/v1/projects/{team['project_id']}/agents",
                               json={"agent_name": "x", "agent_type": "IMPLEMENTER"}).status_code == 403
    assert team["viewer"].get(f"/api/v1/projects/{team['project_id']}/members").status_code == 403
    invite_admin = team["admin"].post(f"/api/v1/projects/{team['project_id']}/invitations",
                                      json={"email": "x@example.test", "role": "ADMIN"})
    assert invite_admin.status_code == 403  # only the OWNER grants ADMIN
    # another project's IDs: indistinguishable from nonexistent
    stranger = user_client(app, "Stranger")
    assert stranger.get(f"/api/v1/tasks/{seeded['task_id']}/plans").status_code == 404
    assert stranger.get(f"/api/v1/projects/{team['project_id']}/dashboard").status_code in (403, 404)


# ------------------------------------------------------------------ UC3: debug a connected repository
def test_uc3_debug_journey_fixes_a_real_failing_test(tmp_path, engineer, monkeypatch):
    """How an agent edits code: tool calls in its own workspace copy (read_file, apply_patch; never a shell),
    tests in the sandbox, an independent review, then a fenced merge into the project's local clone and a git
    commit on its own branch."""
    monkeypatch.setenv("ST_GIT_AUTOCOMMIT", "true")
    model = engineer(ScriptedEngineer())
    team = onboard(tmp_path, "bugfix-repo")
    git = ["git", "-C", str(team["repo"]), "-c", "user.name=ST Test", "-c", "user.email=test@example.invalid"]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    (team["repo"] / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "baseline"], check=True)
    assert run_unittests(team["repo"]) != 0  # the bug is real
    seeded = seed_task(team, DEBUG_REQUEST, DEBUG_SPEC, [("AC-1", "all pager tests pass")])
    approve_snapshot_and_artifacts(team, seeded)
    provision_agents(team, ["CONTEXT_CURATOR", "IMPLEMENTER", "TESTER"], seeded["task_id"])

    plan = auto_plan(team, seeded["task_id"])
    assert plan["mode"] == "DEBUG" and plan["source"] == "TEMPLATE"
    keys = {t["task_key"]: t for t in plan["tasks"]}
    assert set(keys) == {"discover", "fix", "review", "verify"}
    assert keys["fix"]["write_paths"] == ["src/pager.py"]  # localized from the snapshot, not guessed
    assert keys["discover"]["write_paths"] == [] and all(t["owner_type"] == "AGENT" for t in plan["tasks"])

    rows = drive(team, seeded["task_id"], plan["plan_id"])
    assert {k: r.state for k, r in rows.items()} == {"discover": "SUCCEEDED", "fix": "SUCCEEDED", "review": "SUCCEEDED",
                                                     "verify": "SUCCEEDED"}
    assert run_unittests(team["repo"]) == 0  # merged into the project tree; the failing test passes
    assert "(total + per_page - 1) // per_page" in (team["repo"] / "src" / "pager.py").read_text()

    fix_prompts = [p for p in model.prompts if "Apply the minimal fix" in p]
    # Discovery reproduced the failure with the real test command (no model call) and handed over the evidence:
    assert "Reproduce:" in fix_prompts[0] and "test_pager" in fix_prompts[0] and "AssertionError" in fix_prompts[0]
    assert not [p for p in model.prompts if "Reproduce the reported defect" in p]  # no model call for discovery
    with SessionLocal() as db:
        handoffs = db.scalars(select(AgentHandoff).where(AgentHandoff.plan_id == plan["plan_id"])).all()
        assert {h.status for h in handoffs} == {"ACCEPTED"} and len(handoffs) == 3  # discover->fix->review->verify
    # The edit is a commit on the task's branch in the local clone; nothing was pushed.
    branch = subprocess.run([*git, "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    assert branch.startswith("st/task-")
    changed = subprocess.run([*git, "show", "--name-only", "--format=", "HEAD"], capture_output=True, text=True, check=True).stdout
    assert changed.split() == ["src/pager.py"]
    assert subprocess.run([*git, "status", "--porcelain"], capture_output=True, text=True, check=True).stdout.strip() == ""
    # The live feed shows each step's reasoning and its tool calls by target; tool rows never carry file contents.
    # (Only project members, who can already read the code, can open the feed.)
    feed = team["member"].get(f"/api/v1/tasks/{seeded['task_id']}/agent-feed").json()
    actions = [a for item in feed["items"] for a in item.get("actions") or []]
    assert any(a.get("tool") == "apply_patch" and a.get("target") == "src/pager.py" for a in actions)
    assert all("(total + per_page - 1)" not in repr(a) for a in actions)
    assert team["owner"].get(f"/api/v1/tasks/{seeded['task_id']}/agent-feed").status_code == 200
    # Evaluation is internal: owners and admins investigate it; members and viewers never see it.
    quality = team["owner"].get(f"/api/v1/projects/{team['project_id']}/quality")
    assert quality.status_code == 200 and quality.json()["task_success_rate"]["numerator"] == 4
    assert team["viewer"].get(f"/api/v1/projects/{team['project_id']}/quality").status_code == 403
    assert team["member"].get(f"/api/v1/tasks/{seeded['task_id']}/evaluations").status_code == 403
    usage = team["member"].get(f"/api/v1/tasks/{seeded['task_id']}/usage-by-stage")
    assert usage.status_code == 200
    # Proof of execution in the task's own thread: the file, its diff, the check that ran and the commit.
    thread = team["member"].get(f"/api/v1/tasks/{seeded['task_id']}/messages").json()["messages"]
    changed = next(m for m in thread if m["meta"].get("kind") == "changes")
    assert [f["path"] for f in changed["meta"]["files"]] == ["src/pager.py"]
    assert changed["meta"]["files"][0]["added"] >= 1 and "@@" in changed["meta"]["files"][0]["diff"]
    assert changed["meta"]["git"]["branch"].startswith("st/task-")
    assert changed["meta"]["git"]["commit"][:10] in changed["text"]


class SlowEngineer(ScriptedEngineer):
    """Each call outlasts the (shortened) leases, like a local 4B model taking minutes per step."""

    def infer(self, *args, **kwargs):
        time.sleep(2.5)
        return super().infer(*args, **kwargs)


def test_uc3_slow_model_calls_keep_their_leases_alive(tmp_path, engineer, monkeypatch):
    from datetime import timedelta

    from src.st_app import agents, harness, worker
    monkeypatch.setattr(harness, "LEASE", timedelta(seconds=1))
    monkeypatch.setattr(agents, "LEASE", timedelta(seconds=1))
    monkeypatch.setattr(worker, "HEARTBEAT_SECONDS", 0.3)
    engineer(SlowEngineer())
    team = onboard(tmp_path, "bugfix-repo")
    seeded = seed_task(team, DEBUG_REQUEST, DEBUG_SPEC, [("AC-1", "all pager tests pass")])
    approve_snapshot_and_artifacts(team, seeded)
    provision_agents(team, ["CONTEXT_CURATOR", "IMPLEMENTER", "TESTER"], seeded["task_id"])
    plan = auto_plan(team, seeded["task_id"])
    rows = drive(team, seeded["task_id"], plan["plan_id"])
    assert {k: r.state for k, r in rows.items()} == {"discover": "SUCCEEDED", "fix": "SUCCEEDED", "review": "SUCCEEDED", "verify": "SUCCEEDED"}
    assert all(r.attempt_no == 1 for r in rows.values())  # no lease loss, no recovery, no retry
    assert run_unittests(team["repo"]) == 0


class SloppyEngineer(ScriptedEngineer):
    """First step uses wrong argument names, as qwen3:4b did live ({"query": ...} for search_code)."""

    def decide(self, prompt: str) -> dict:
        if "Apply the minimal fix" in prompt and "rejected:" not in prompt and "[read_file]" not in prompt:
            return {"actions": [{"tool": "search_code", "arguments": {"query": "page_count"}}],
                    "summary": "searching", "done": False}
        return super().decide(prompt)


def test_uc3_malformed_tool_arguments_are_fed_back_not_fatal(tmp_path, engineer):
    scripted = engineer(SloppyEngineer())
    team = onboard(tmp_path, "bugfix-repo")
    seeded = seed_task(team, DEBUG_REQUEST, DEBUG_SPEC, [("AC-1", "all pager tests pass")])
    approve_snapshot_and_artifacts(team, seeded)
    provision_agents(team, ["CONTEXT_CURATOR", "IMPLEMENTER", "TESTER"], seeded["task_id"])
    plan = auto_plan(team, seeded["task_id"])
    rows = drive(team, seeded["task_id"], plan["plan_id"])
    assert {k: r.state for k, r in rows.items()} == {"discover": "SUCCEEDED", "fix": "SUCCEEDED", "review": "SUCCEEDED", "verify": "SUCCEEDED"}
    feedback = next(p for p in scripted.prompts if "rejected:" in p)
    assert "pattern: missing" in feedback and "search_code(path?: str, pattern: str" in feedback
    assert "page_count" not in feedback.split("rejected:", 1)[1].split("\n", 1)[0]  # values are never echoed
    assert run_unittests(team["repo"]) == 0


# ------------------------------------------------------------------ UC4: build a new product
def test_uc4_build_journey_researches_designs_builds_tests_and_verifies(tmp_path, engineer):
    engineer(ScriptedEngineer())
    team = onboard(tmp_path, "greenfield")
    seeded = seed_task(team, "Build a command-line todo app with add, list and done, persisted to JSON, with tests.",
                       {"task_category": "NEW_PRODUCT", "modules": ["todo"], "verification_command": VERIFY},
                       [("AC-1", "add/list/done work"), ("AC-2", "automated tests pass")])
    approve_snapshot_and_artifacts(team, seeded)
    provision_agents(team, ["CONTEXT_CURATOR", "PLANNER", "IMPLEMENTER", "TESTER"], seeded["task_id"])

    plan = auto_plan(team, seeded["task_id"], who="owner")
    assert plan["mode"] == "BUILD"
    assert [t["task_key"] for t in sorted(plan["tasks"], key=lambda t: t["task_key"])] == \
        ["design", "impl-todo", "research", "review", "tests", "verify"]

    rows = drive(team, seeded["task_id"], plan["plan_id"])
    assert all(r.state == "SUCCEEDED" for r in rows.values()), {k: (r.state, r.failure_code, r.blocker_type) for k, r in rows.items()}
    assert (team["repo"] / "todo" / "app.py").exists() and (team["repo"] / "tests" / "test_todo.py").exists()
    assert run_unittests(team["repo"]) == 0


class FileOpsEngineer(ScriptedEngineer):
    """Builds the module the long way round, the way an agent that drafts and tidies up would: a directory, a draft
    file, an exact edit, a move into place, and a scratch file it creates and deletes."""

    def decide(self, prompt: str) -> dict:
        if prompt.startswith("# You are the reviewer"):  # lean review: one call over the merged diff
            files = re.findall(r"^\+\+\+ b/(\S+)", prompt, flags=re.MULTILINE)
            return {"summary": f"change confined to {', '.join(files) or 'nothing'}; matches the request",
                    "approve": True, "unmapped_changes": [], "criteria_without_evidence": [], "concerns": []}
        objective = _section(prompt, "# Task\n", "\nAllowed tools")
        if objective.startswith("Implement module todo"):
            draft = TODO_APP.replace('"""Command-line todo list persisted to a JSON file."""', '"""DRAFT"""')
            return {"actions": [
                {"tool": "make_directory", "arguments": {"path": "todo"}},
                {"tool": "create_file", "arguments": {"path": "todo/__init__.py", "content": ""}},
                {"tool": "create_file", "arguments": {"path": "todo/notes.tmp", "content": "scratch"}},
                {"tool": "create_file", "arguments": {"path": "todo/draft_app.py", "content": draft}},
                {"tool": "edit_file", "arguments": {"path": "todo/draft_app.py", "old_text": '"""DRAFT"""',
                                                    "new_text": '"""Command-line todo list persisted to a JSON file."""'}},
                {"tool": "move_file", "arguments": {"source": "todo/draft_app.py", "destination": "todo/app.py"}},
                {"tool": "delete_file", "arguments": {"path": "todo/notes.tmp"}}],
                "summary": "drafted, edited, moved into place and cleaned up", "done": True}
        return super().decide(prompt)


def test_uc4b_agents_create_edit_move_and_delete_files_and_the_merge_reflects_it(tmp_path, engineer):
    engineer(FileOpsEngineer())
    team = onboard(tmp_path, "greenfield")
    seeded = seed_task(team, "Build a command-line todo app with add, list and done, persisted to JSON, with tests.",
                       {"task_category": "NEW_PRODUCT", "modules": ["todo"], "verification_command": VERIFY},
                       [("AC-1", "add/list/done work"), ("AC-2", "automated tests pass")])
    approve_snapshot_and_artifacts(team, seeded)
    provision_agents(team, ["CONTEXT_CURATOR", "PLANNER", "IMPLEMENTER", "TESTER"], seeded["task_id"])
    plan = auto_plan(team, seeded["task_id"], who="owner")
    rows = drive(team, seeded["task_id"], plan["plan_id"])
    assert all(r.state == "SUCCEEDED" for r in rows.values()), {k: (r.state, r.failure_code) for k, r in rows.items()}

    todo = team["repo"] / "todo"
    assert sorted(p.name for p in todo.iterdir() if p.name != "__pycache__") == ["__init__.py", "app.py"]
    assert "DRAFT" not in (todo / "app.py").read_text() and run_unittests(team["repo"]) == 0
    with SessionLocal() as db:
        mutations = db.execute(text(
            "SELECT tool_name, file_path, change_type FROM tool_mutation WHERE task_id = :t ORDER BY recorded_at"),
            {"t": seeded["task_id"]}).all()
        merged = db.execute(text(
            "SELECT changed_files FROM merge_record mr JOIN plan_task pt ON pt.plan_task_id = mr.plan_task_id "
            "WHERE pt.plan_id = :p AND pt.task_key = 'impl-todo' AND mr.status = 'MERGED'"), {"p": plan["plan_id"]}).scalar()
    tools_used = {m[0] for m in mutations}
    assert {"edit_file", "move_file", "delete_file"} <= tools_used
    assert ("move_file", "todo/draft_app.py", "DELETED") in mutations and ("move_file", "todo/app.py", "ADDED") in mutations
    # Only the net effect reaches the project: drafts and scratch files never get merged.
    assert sorted(c["path"] for c in merged) == ["todo/__init__.py", "todo/app.py"]
    feed = team["member"].get(f"/api/v1/tasks/{seeded['task_id']}/agent-feed").json()
    targets = [a.get("target") for item in feed["items"] for a in item.get("actions") or []]
    assert "todo/draft_app.py -> todo/app.py" in targets


# ------------------------------------------------------------------ UC5: failure, retry, correction
def test_uc5_a_wrong_patch_is_caught_by_the_in_loop_check_and_corrected_in_the_same_attempt(tmp_path, engineer):
    """Lean execution: the step's own test command runs right after an edit; a failure is shown to the agent,
    which corrects it without a new attempt (no context rebuilt, nothing wrong ever merged)."""
    model = engineer(ScriptedEngineer(wrong_first_fix=True))
    team = onboard(tmp_path, "bugfix-repo")
    seeded = seed_task(team, DEBUG_REQUEST, DEBUG_SPEC, [("AC-1", "all pager tests pass")])
    approve_snapshot_and_artifacts(team, seeded)
    provision_agents(team, ["CONTEXT_CURATOR", "IMPLEMENTER", "TESTER"], seeded["task_id"])
    plan = auto_plan(team, seeded["task_id"])

    rows = drive(team, seeded["task_id"], plan["plan_id"])
    assert model.fix_attempts == 2
    fix = rows["fix"]
    assert fix.state == "SUCCEEDED" and fix.attempt_no == 1
    assert run_unittests(team["repo"]) == 0
    fix_prompts = [p for p in model.prompts if "Apply the minimal fix" in p]
    assert any("[verification]" in p and "exit 1" in p for p in fix_prompts)  # the failure was shown, with evidence
    with SessionLocal() as db:
        states = db.scalars(text("SELECT to_state FROM task_event WHERE plan_task_id = :t AND to_state IS NOT NULL"),
                            {"t": fix.plan_task_id}).all()
    assert "RETRY_WAIT" not in states


def test_uc5_without_lean_a_wrong_patch_fails_verification_and_the_bounded_retry_recovers(tmp_path, engineer,
                                                                                          monkeypatch):
    monkeypatch.setenv("ST_LEAN_EXECUTION", "false")
    model = engineer(ScriptedEngineer(wrong_first_fix=True))
    team = onboard(tmp_path, "bugfix-repo")
    seeded = seed_task(team, DEBUG_REQUEST, DEBUG_SPEC, [("AC-1", "all pager tests pass")])
    approve_snapshot_and_artifacts(team, seeded)
    provision_agents(team, ["CONTEXT_CURATOR", "IMPLEMENTER", "TESTER"], seeded["task_id"])
    plan = auto_plan(team, seeded["task_id"])

    rows = drive(team, seeded["task_id"], plan["plan_id"])
    assert model.fix_attempts == 2
    fix = rows["fix"]
    assert fix.state == "SUCCEEDED" and fix.attempt_no == 2  # failed once on evidence, never on model say-so
    assert run_unittests(team["repo"]) == 0
    with SessionLocal() as db:
        moves = db.execute(text("SELECT to_state, reason FROM task_event WHERE plan_task_id = :t AND to_state IS NOT NULL "
                                "ORDER BY occurred_at, row_version"), {"t": fix.plan_task_id}).all()
    states = [m[0] for m in moves]
    assert "RETRY_WAIT" in states and states.index("RETRY_WAIT") < len(states) - 1 and states[-1] == "SUCCEEDED"
    assert any(m[0] == "RETRY_WAIT" and "verification failed" in (m[1] or "") for m in moves)


# ------------------------------------------------------------------ UC6: concurrent reviewers
def test_uc6_two_reviewers_at_once_one_wins_the_other_gets_a_stale_conflict(tmp_path):
    team = onboard(tmp_path, "bugfix-repo")
    seeded = seed_task(team, DEBUG_REQUEST, DEBUG_SPEC, [("AC-1", "all pager tests pass")])
    approve_snapshot_and_artifacts(team, seeded)
    with SessionLocal() as db:
        version_id = db.scalar(select(RequirementVersion.requirement_version_id).join(Requirement)
                               .where(Requirement.task_id == seeded["task_id"]))
    item = team["member"].get(f"/api/v1/tasks/{seeded['task_id']}/review-items/REQUIREMENT/{version_id}").json()
    body = {"object_type": "REQUIREMENT", "object_id": version_id, "object_hash": item["object_hash"],
            "decision": "ACCEPT", "expected_sequence": item["sequence"], "reason": "looks right"}
    results: list[int] = []
    barrier = threading.Barrier(2)

    def decide(client):
        barrier.wait()
        results.append(client.post(f"/api/v1/tasks/{seeded['task_id']}/review-decisions", json=body).status_code)

    threads = [threading.Thread(target=decide, args=(team[k],)) for k in ("member", "admin")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [201, 409], results

