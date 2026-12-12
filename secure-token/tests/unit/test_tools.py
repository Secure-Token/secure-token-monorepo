import subprocess

import pytest

from src.st_app.sandbox import run_sandbox
from src.st_app.tools import (
    TOOL_REGISTRY,
    ToolError,
    resolve_workspace_path,
)


def test_registry_contains_all_required_tools():
    assert set(TOOL_REGISTRY) == {
        "read_file",
        "list_directory",
        "search_code",
        "create_file",
        "modify_file",
        "edit_file",
        "apply_patch",
        "delete_file",
        "move_file",
        "make_directory",
        "inspect_diff",
        "run_command",
        "run_tests",
        # shared memory and code-index tools (agent_knowledge.py)
        "remember",
        "recall",
        "find_symbol",
        "find_references",
        "index_search",
    }


def test_rejects_parent_traversal(tmp_path):
    with pytest.raises(ToolError, match="traversal"):
        resolve_workspace_path(tmp_path, "../outside.txt")


def test_rejects_absolute_outside_workspace(tmp_path):
    outside = tmp_path.parent / f"outside-{tmp_path.name}.txt"
    with pytest.raises(ToolError, match="outside"):
        resolve_workspace_path(tmp_path, str(outside))


def test_rejects_symlink_escape(tmp_path):
    outside = tmp_path.parent / f"outside-{tmp_path.name}.txt"
    outside.write_text("outside", encoding="utf-8")
    link = tmp_path / "escape.txt"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("Symlink creation is not permitted")
    with pytest.raises(ToolError, match="Symbolic"):
        resolve_workspace_path(tmp_path, "escape.txt")


def test_sandbox_timeout_is_explicit(monkeypatch, tmp_path):
    def timeout_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="python", timeout=1)

    monkeypatch.setattr(subprocess, "run", timeout_run)
    monkeypatch.setenv("ST_ALLOW_UNSANDBOXED", "true")
    result = run_sandbox(["python", "-V"], tmp_path, timeout=1)
    assert result["returncode"] is None
    assert "timed out" in result["stderr"].lower()


def test_tool_execution_read_list_search_diff_and_command(
    tmp_path, monkeypatch, postgres_engine
):
    monkeypatch.setenv("ST_ALLOW_UNSANDBOXED", "true")
    from sqlalchemy.orm import sessionmaker

    from src.st_app.database import Base
    from src.st_app.models import Project, Task, ToolOperationAudit, UserAccount
    from src.st_app.tools import execute_tool

    Base.metadata.create_all(postgres_engine)
    Session = sessionmaker(bind=postgres_engine)
    db = Session()

    user = UserAccount(display_name="Tool Unit User")
    db.add(user)
    db.flush()
    project = Project(
        owner_user_id=user.user_id,
        name="Unit Tool Project",
        repository_path=str(tmp_path),
        is_authorized=True,
    )
    db.add(project)
    db.flush()
    from src.st_app.identity_models import ProjectMembership

    # Tools are authorized by project membership (tools.may_use_task_tools), so the user must belong to it.
    db.add(ProjectMembership(project_id=project.project_id, user_id=user.user_id, role="OWNER",
                             membership_status="ACTIVE"))
    task = Task(project_id=project.project_id, user_id=user.user_id, raw_request="Test tools")
    db.add(task)
    db.commit()

    created = execute_tool(db, task.task_id, user.user_id, "create_file", {"path": "sample.py", "content": "x = 1\ny = 2\n"})
    assert created["status"] == "SUCCESS"

    read = execute_tool(db, task.task_id, user.user_id, "read_file", {"path": "sample.py"})
    assert read["status"] == "SUCCESS"
    assert "x = 1" in read["output"]["content"]

    listed = execute_tool(db, task.task_id, user.user_id, "list_directory", {"path": "."})
    assert listed["status"] == "SUCCESS"
    assert any(entry["name"] == "sample.py" for entry in listed["output"]["entries"])

    searched = execute_tool(db, task.task_id, user.user_id, "search_code", {"path": ".", "pattern": "y = 2"})
    assert searched["status"] == "SUCCESS"
    assert len(searched["output"]["matches"]) == 1

    diff = execute_tool(db, task.task_id, user.user_id, "inspect_diff", {"path": "sample.py", "before": "x = 0\ny = 2\n"})
    assert diff["status"] == "SUCCESS"
    assert "-x = 0" in diff["output"]["diff"]

    # Inline code (python -c "...") is refused by check_command; an allowed invocation runs.
    cmd = execute_tool(db, task.task_id, user.user_id, "run_command", {"executable": "python", "arguments": ["-V"]})
    assert cmd["status"] == "SUCCESS"
    assert cmd["output"]["exit_code"] == 0
    assert "Python 3" in cmd["output"]["stdout"] + cmd["output"].get("stderr", "")

    metachar = execute_tool(db, task.task_id, user.user_id, "run_command", {"executable": "python", "arguments": ["a && b"]})
    assert metachar["status"] == "FAILED"
    assert "metacharacters" in metachar["output"]["error"]["message"]

    audits = db.query(ToolOperationAudit).filter(ToolOperationAudit.task_id == task.task_id).all()
    assert len(audits) == 7
    db.close()
