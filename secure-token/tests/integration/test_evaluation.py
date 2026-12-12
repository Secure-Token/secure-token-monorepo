from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient  # noqa: F401

from src.st_app import main
from src.st_app.database import SessionLocal
from src.st_app.models import (
    AcceptanceCriterion,
    CriterionEvaluation,
    EvaluationRun,
    ExecutionEvent,
    ProjectSnapshot,
    RequirementVersion,
    Task,
    WorkflowExecution,
)
from src.st_app.providers import OllamaAdapter
from src.st_app.services import hard_gate
from tests.support import ActorClient, fake_infer

client = ActorClient(main.app)

RUN_TESTS = {"type": "command", "tool_name": "run_tests", "arguments": {"arguments": ["-q"]}}


def setup_task(workspace, checks=None, criteria=(("M", "MANDATORY"),)):
    user = client.post("/api/users", params={"display_name": "Eval"}).json()["user_id"]
    project = client.post("/api/projects", json={
        "owner_user_id": user, "name": "p", "repository_path": str(workspace), "is_authorized": True,
    }).json()["project_id"]
    task = client.post("/api/tasks", json={
        "project_id": project, "user_id": user, "raw_request": "r",
    }).json()["task_id"]
    spec = {"language": "python"}
    if checks is not None:
        spec["evaluation_checks"] = checks
    version = client.post(f"/api/tasks/{task}/requirements", json={
        "title": "t", "description": "Add a file.", "formal_spec_json": spec,
        "acceptance_criteria": [
            {"criterion_code": code, "description": code, "criticality": level} for code, level in criteria
        ],
    }).json()["requirement_version_id"]
    assert client.post(f"/api/requirements/{version}/approve", json={"approved_by": user}).status_code == 200
    assert client.post(f"/api/tasks/{task}/snapshot").status_code == 200
    with SessionLocal() as db:
        execution = db.query(WorkflowExecution).filter_by(task_id=task).one().execution_id
        ids = {c.criterion_code: c.criterion_id
               for c in db.query(AcceptanceCriterion).filter_by(requirement_version_id=version)}
    return {"user": user, "task": task, "version": version, "execution": execution, "criteria": ids}


def tool(ctx, name, arguments):
    response = client.post("/api/tools/execute", json={
        "task_id": ctx["task"], "user_id": ctx["user"], "tool_name": name,
        "arguments": arguments, "execution_id": ctx["execution"],
    })
    assert response.status_code == 200, response.text


def sandbox_returns(monkeypatch, returncode, stdout="", stderr=""):
    monkeypatch.setattr("src.st_app.tools.run_sandbox", lambda *_a, **_k: {
        "returncode": returncode, "stdout": stdout, "stderr": stderr, "isolation_level": "CONTAINER_ISOLATED",
    })


def model_returns(monkeypatch, results):
    async def evaluator(*_args, **_kwargs):
        return {"model": "stub", "usage": {"prompt_tokens": 7, "completion_tokens": 3}, "results": results}

    monkeypatch.setattr(main, "evaluate_task_with_ollama", evaluator)


def opinion(code="M", status="PASS", paths=(), reason="The change satisfies the criterion."):
    return {"criterion_code": code, "status": status, "reason": reason, "evidence_paths": list(paths)}


def post_snapshot(ctx):
    response = client.post(f"/api/tasks/{ctx['task']}/snapshots/post")
    assert response.status_code == 200, response.text
    return response.json()["automatic_evaluation"]


@pytest.mark.parametrize(("returncode", "stdout", "stderr", "criterion", "overall"), [
    (0, "2 passed in 0.10s", "", "PASS", "PASS"),
    (1, "1 failed, 1 passed in 0.10s", "", "FAIL", "FAIL"),
    (0, "1 failed, 1 passed in 0.10s", "", "CONFLICTING", "INCONCLUSIVE"),
    (5, "no tests ran in 0.01s", "", "INCONCLUSIVE", "INCONCLUSIVE"),
    (1, "", "No module named pytest", "INCONCLUSIVE", "INCONCLUSIVE"),
    (None, "", "Sandbox execution timed out", "INCONCLUSIVE", "INCONCLUSIVE"),
])
def test_command_results_decide_the_criterion(tmp_path, monkeypatch, returncode, stdout, stderr, criterion, overall):
    ctx = setup_task(tmp_path, {"M": [RUN_TESTS]})
    sandbox_returns(monkeypatch, returncode, stdout, stderr)
    tool(ctx, "run_tests", {"arguments": ["-q"]})
    result = post_snapshot(ctx)
    assert (result["criteria"][0]["result_status"], result["status"]) == (criterion, overall)


def test_unrun_or_different_command_is_not_evidence(tmp_path, monkeypatch):
    ctx = setup_task(tmp_path, {"M": [RUN_TESTS]})
    sandbox_returns(monkeypatch, 0)
    tool(ctx, "run_tests", {"arguments": ["--collect-only"]})
    result = post_snapshot(ctx)
    assert (result["criteria"][0]["result_status"], result["status"]) == ("NOT_ASSESSED", "INCONCLUSIVE")


@pytest.mark.parametrize("through_tools", [True, False])
def test_changes_after_the_test_run_make_it_stale(tmp_path, monkeypatch, through_tools):
    ctx = setup_task(tmp_path, {"M": [RUN_TESTS]})
    sandbox_returns(monkeypatch, 0)
    tool(ctx, "run_tests", {"arguments": ["-q"]})
    if through_tools:
        tool(ctx, "create_file", {"path": "late.py", "content": "x = 1"})
    else:
        (tmp_path / "late.py").write_text("x = 1", encoding="utf-8")
    assert post_snapshot(ctx)["status"] == "INCONCLUSIVE"


@pytest.mark.parametrize(("returncode", "advice", "expected"), [(1, "PASS", "FAIL"), (0, "FAIL", "PASS")])
def test_executable_evidence_outranks_the_model(tmp_path, monkeypatch, returncode, advice, expected):
    ctx = setup_task(tmp_path, {"M": [RUN_TESTS]})
    sandbox_returns(monkeypatch, returncode)
    tool(ctx, "run_tests", {"arguments": ["-q"]})
    model_returns(monkeypatch, [opinion(status=advice)])
    result = post_snapshot(ctx)
    assert result["status"] == expected
    assert "disagreed" in result["criteria"][0]["reason"]


def test_model_advice_alone_never_passes(tmp_path, monkeypatch):
    ctx = setup_task(tmp_path)
    tool(ctx, "create_file", {"path": "a.py", "content": "x = 1"})
    model_returns(monkeypatch, [opinion(paths=["a.py"])])
    result = post_snapshot(ctx)
    assert result["status"] == "INCONCLUSIVE"
    assert result["criteria"][0]["advisory"]["status"] == "PASS"


@pytest.mark.parametrize("results", [
    [],
    [opinion(status="MAYBE")],
    [opinion(), opinion()],
    [opinion("OTHER")],
    [opinion(reason="ok")],
    [opinion() | {"extra": 1}],
], ids=["omitted", "bad-status", "duplicate", "unknown-code", "no-reason", "extra-property"])
def test_unusable_model_output_is_rejected_whole(tmp_path, monkeypatch, results):
    ctx = setup_task(tmp_path)
    model_returns(monkeypatch, results)
    result = post_snapshot(ctx)
    assert result["status"] == "INCONCLUSIVE"
    assert result["error"]
    assert result["criteria"][0]["advisory"] is None


@pytest.mark.parametrize("error", [
    httpx.ReadTimeout("slow"), httpx.ConnectError("down"), ValueError("not json"),
])
def test_model_failure_is_recorded_and_snapshot_kept(tmp_path, monkeypatch, error):
    async def broken(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(main, "evaluate_task_with_ollama", broken)
    ctx = setup_task(tmp_path)
    result = post_snapshot(ctx)
    assert (result["status"], bool(result["error"])) == ("INCONCLUSIVE", True)
    with SessionLocal() as db:
        assert db.query(ProjectSnapshot).filter_by(task_id=ctx["task"], snapshot_kind="POST").count() == 1


def test_evaluator_crash_keeps_the_snapshot(tmp_path, monkeypatch):
    def crash(*_args, **_kwargs):
        raise KeyError("boom")

    monkeypatch.setattr(main, "evaluate_execution", crash)
    ctx = setup_task(tmp_path)
    assert post_snapshot(ctx)["status"] == "INCONCLUSIVE"
    with SessionLocal() as db:
        assert db.query(ProjectSnapshot).filter_by(task_id=ctx["task"], snapshot_kind="POST").count() == 1


def test_unknown_evidence_paths_are_dropped_but_retained_for_audit(tmp_path, monkeypatch):
    ctx = setup_task(tmp_path)
    model_returns(monkeypatch, [opinion(paths=["../secrets.txt"])])
    criterion = post_snapshot(ctx)["criteria"][0]
    assert criterion["evidence_paths"] == []
    assert criterion["invalid_evidence_paths"] == ["../secrets.txt"]
    assert criterion["advisory"]["status"] == "INCONCLUSIVE"


@pytest.mark.parametrize(("check", "expected"), [
    ({"type": "file_exists", "path": "new.py"}, "PASS"),
    ({"type": "file_exists", "path": "absent.py"}, "FAIL"),
    ({"type": "file_changed", "path": "keep.txt"}, "FAIL"),
    ({"type": "file_unchanged", "path": "keep.txt"}, "PASS"),
    ({"type": "file_unchanged", "path": "new.py"}, "FAIL"),
])
def test_file_checks_use_the_change_manifest(tmp_path, check, expected):
    (tmp_path / "keep.txt").write_text("same", encoding="utf-8")
    ctx = setup_task(tmp_path, {"M": [check]})
    tool(ctx, "create_file", {"path": "new.py", "content": "x = 1"})
    assert post_snapshot(ctx)["status"] == expected


def test_optional_failure_does_not_change_a_pass(tmp_path):
    checks = {"M": [{"type": "file_exists", "path": "new.py"}], "O": [{"type": "file_exists", "path": "no.py"}]}
    ctx = setup_task(tmp_path, checks, (("M", "CRITICAL"), ("O", "OPTIONAL")))
    tool(ctx, "create_file", {"path": "new.py", "content": "x = 1"})
    result = post_snapshot(ctx)
    assert result["status"] == "PASS"
    assert {c["criterion_code"]: c["result_status"] for c in result["criteria"]} == {"M": "PASS", "O": "FAIL"}


def test_no_required_criteria_is_not_assessed(tmp_path):
    ctx = setup_task(tmp_path, {"O": [{"type": "file_exists", "path": "no.py"}]}, (("O", "OPTIONAL"),))
    assert post_snapshot(ctx)["status"] == "NOT_ASSESSED"


@pytest.mark.parametrize(("statuses", "expected"), [
    ([], "NOT_ASSESSED"),
    (["PASS"], "PASS"),
    (["FAIL"], "FAIL"),
    (["NOT_ASSESSED"], "INCONCLUSIVE"),
    (["INCONCLUSIVE"], "INCONCLUSIVE"),
    (["CONFLICTING"], "INCONCLUSIVE"),
    (["PASS", "INCONCLUSIVE"], "INCONCLUSIVE"),
    (["FAIL", "PASS"], "FAIL"),
])
def test_gate_matrix_including_duplicate_rows(tmp_path, statuses, expected):
    ctx = setup_task(tmp_path)
    with SessionLocal() as db:
        run = EvaluationRun(execution_id=ctx["execution"], status="RUNNING")
        db.add(run)
        db.flush()
        for status in statuses:
            db.add(CriterionEvaluation(evaluation_run_id=run.evaluation_run_id,
                                       criterion_id=ctx["criteria"]["M"], result_status=status, evidence_json={}))
        db.flush()
        assert hard_gate(db, run.evaluation_run_id) == expected
        db.rollback()


def manual(ctx, results):
    return client.post("/api/evaluations", json={
        "task_id": ctx["task"], "execution_id": ctx["execution"], "results": results,
    })


def test_manual_reports_can_lower_but_never_raise_a_result(tmp_path):
    ctx = setup_task(tmp_path, {"M": [{"type": "file_exists", "path": "no.py"}]})
    criterion = ctx["criteria"]["M"]
    assert manual(ctx, {criterion: "PASS"}).json()["status"] == "INCONCLUSIVE"
    post_snapshot(ctx)
    assert manual(ctx, {criterion: "PASS"}).json()["status"] == "FAIL"


def test_reevaluation_adds_a_run_and_keeps_history_with_provenance(tmp_path, monkeypatch):
    ctx = setup_task(tmp_path, {"M": [{"type": "file_exists", "path": "no.py"}]})
    model_returns(monkeypatch, [opinion()])
    first = post_snapshot(ctx)
    assert manual(ctx, {}).json()["status"] == "FAIL"
    history = client.get(f"/api/tasks/{ctx['task']}/evaluations", params={"user_id": ctx["user"]}).json()
    assert [run["status"] for run in history] == ["FAIL", "FAIL"]
    assert history[-1]["evaluation_run_id"] == first["evaluation_run_id"]
    with SessionLocal() as db:
        events = db.query(ExecutionEvent).filter_by(execution_id=ctx["execution"]).all()
        audit = next(e.payload_json for e in events
                     if e.payload_json["evaluation_run_id"] == first["evaluation_run_id"])
    assert audit["model"]["usage"] == {"prompt_tokens": 7, "completion_tokens": 3}
    assert audit["snapshot"]["manifest_hash"]


@pytest.mark.parametrize(("field", "value"), [("approval_state", "PENDING"), ("readiness_state", "R1")])
def test_unapproved_requirement_cannot_be_evaluated(tmp_path, field, value):
    ctx = setup_task(tmp_path)
    with SessionLocal() as db:
        setattr(db.get(RequirementVersion, ctx["version"]), field, value)
        db.commit()
    assert manual(ctx, {}).status_code == 409
    assert post_snapshot(ctx)["status"] == "NOT_ASSESSED"


def test_criteria_and_executions_cannot_cross_tasks(tmp_path):
    first, second = setup_task(tmp_path), setup_task(tmp_path)
    # Cross-task references are rejected; across projects they are non-disclosing 404 (child 02).
    assert manual(first, {second["criteria"]["M"]: "FAIL"}).status_code in (404, 409)
    assert manual(first | {"execution": second["execution"]}, {}).status_code in (404, 409)


def test_secrets_are_not_sent_to_the_model(tmp_path, monkeypatch):
    seen = []

    async def capture(requirement, manifest, tools, **_kwargs):
        seen.append(str((requirement, manifest, tools)))
        return {"results": [opinion()]}

    monkeypatch.setattr(main, "evaluate_task_with_ollama", capture)
    ctx = setup_task(tmp_path)
    sandbox_returns(monkeypatch, 0, "password = hunter2\ntoken ghp_abcdefghijklmnopqrstuvwx\nall good")
    tool(ctx, "run_tests", {})
    post_snapshot(ctx)
    assert "all good" in seen[0]
    assert "hunter2" not in seen[0] and "ghp_" not in seen[0]


@pytest.mark.parametrize("checks", [
    {"M": [{"type": "unknown"}]},
    {"M": [{"type": "command", "arguments": {"nope": 1}}]},
    {"M": {"type": "file_exists", "path": "a"}},
])
def test_malformed_checks_are_rejected_before_approval(tmp_path, checks):
    ctx = setup_task(tmp_path)
    response = client.post(f"/api/tasks/{ctx['task']}/requirements", json={
        "title": uuid4().hex, "description": "Add a file.",
        "formal_spec_json": {"evaluation_checks": checks}, "acceptance_criteria": [],
    })
    assert response.status_code == 422


def test_legacy_handoff_reports_evidence_instead_of_assuming_success(tmp_path, monkeypatch):
    monkeypatch.setattr(OllamaAdapter, "infer", fake_infer)
    user = client.post("/api/users", params={"display_name": "Eval"}).json()["user_id"]
    project = client.post("/api/projects", json={
        "owner_user_id": user, "name": "p", "repository_path": str(tmp_path), "is_authorized": True,
    }).json()["project_id"]
    task = client.post("/api/tasks", json={"project_id": project, "user_id": user, "raw_request": "r"}).json()["task_id"]
    version = client.post(f"/api/tasks/{task}/analyze-review").json()["requirement_version_id"]
    client.post(f"/api/requirements/{version}/approve", json={"approved_by": user})
    client.post(f"/api/tasks/{task}/generate-documents")
    handoff = client.post(f"/api/tasks/{task}/handoff").json()
    assert handoff["evaluation_status"] == "INCONCLUSIVE"
    assert handoff["criteria"][0]["missing_evidence"]
    with SessionLocal() as db:
        persisted_task = db.get(Task, task)
        assert persisted_task is not None
        assert persisted_task.final_outcome == "INCONCLUSIVE"
