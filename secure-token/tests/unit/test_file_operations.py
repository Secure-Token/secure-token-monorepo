"""Agent file operations: every tool really changes the workspace, verifies the effect, and records it."""
from __future__ import annotations

import hashlib

import pytest
from sqlalchemy.orm import sessionmaker

from src.st_app.database import Base
from src.st_app.identity_models import ProjectMembership
from src.st_app.models import Project, Task, ToolMutation, UserAccount
from src.st_app.tool_names import MUTATING_TOOLS, mutated_paths
from src.st_app.tools import TOOL_REGISTRY, execute_tool


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def ws(tmp_path, postgres_engine):
    Base.metadata.create_all(postgres_engine)
    db = sessionmaker(bind=postgres_engine)()
    user = UserAccount(display_name="File ops")
    db.add(user)
    db.flush()
    project = Project(owner_user_id=user.user_id, name="File ops", repository_path=str(tmp_path), is_authorized=True)
    db.add(project)
    db.flush()
    db.add(ProjectMembership(project_id=project.project_id, user_id=user.user_id, role="OWNER",
                             membership_status="ACTIVE"))
    task = Task(project_id=project.project_id, user_id=user.user_id, raw_request="file ops")
    db.add(task)
    db.commit()

    def run(tool: str, **arguments):
        return execute_tool(db, task.task_id, user.user_id, tool, arguments)

    yield {"db": db, "root": tmp_path, "task": task, "run": run}
    db.close()


def _mutations(ws) -> list[tuple[str, str]]:
    rows = ws["db"].query(ToolMutation).filter(ToolMutation.task_id == ws["task"].task_id) \
        .order_by(ToolMutation.recorded_at).all()
    return [(m.file_path, m.change_type) for m in rows]


def test_new_tools_are_registered_as_mutations():
    for name in ("edit_file", "delete_file", "move_file", "make_directory"):
        assert TOOL_REGISTRY[name]["allowed_operation"] == "MUTATE"
        assert name in MUTATING_TOOLS
    assert mutated_paths("move_file", {"source": "a", "destination": "b"}) == ["a", "b"]


def test_full_lifecycle_changes_disk_and_records_each_step(ws):
    run, root = ws["run"], ws["root"]
    assert run("make_directory", path="pkg/sub")["output"]["operation"] == "CREATED"
    assert (root / "pkg" / "sub").is_dir()

    created = run("create_file", path="pkg/sub/calc.py", content="def total(a, b):\n    return a - b\n")
    assert created["status"] == "SUCCESS"

    edited = run("edit_file", path="pkg/sub/calc.py", old_text="return a - b", new_text="return a + b")
    assert edited["status"] == "SUCCESS" and edited["output"]["replacements"] == 1
    assert (root / "pkg/sub/calc.py").read_text() == "def total(a, b):\n    return a + b\n"

    moved = run("move_file", source="pkg/sub/calc.py", destination="pkg/calc.py")
    assert moved["status"] == "SUCCESS"
    assert not (root / "pkg/sub/calc.py").exists() and (root / "pkg/calc.py").is_file()
    assert moved["output"]["sha256"] == _sha((root / "pkg/calc.py").read_bytes())

    deleted = run("delete_file", path="pkg/calc.py")
    assert deleted["status"] == "SUCCESS" and not (root / "pkg/calc.py").exists()

    assert _mutations(ws) == [("pkg/sub/calc.py", "ADDED"), ("pkg/sub/calc.py", "MODIFIED"),
                              ("pkg/sub/calc.py", "DELETED"), ("pkg/calc.py", "ADDED"), ("pkg/calc.py", "DELETED")]


def test_edit_requires_exact_and_unique_text(ws):
    run, root = ws["run"], ws["root"]
    (root / "a.txt").write_text("x\nx\n")
    missing = run("edit_file", path="a.txt", old_text="y", new_text="z")
    assert missing["status"] == "FAILED" and "not found" in missing["output"]["error"]["message"]
    ambiguous = run("edit_file", path="a.txt", old_text="x", new_text="z")
    assert ambiguous["status"] == "FAILED" and "occurs 2 times" in ambiguous["output"]["error"]["message"]
    both = run("edit_file", path="a.txt", old_text="x", new_text="z", expected_occurrences=2)
    assert both["status"] == "SUCCESS" and (root / "a.txt").read_text() == "z\nz\n"


def test_hash_guard_refuses_stale_overwrite_and_delete(ws):
    run, root = ws["run"], ws["root"]
    (root / "cfg.json").write_text('{"v": 1}')
    stale = _sha(b'{"v": 0}')
    assert run("modify_file", path="cfg.json", content="{}", expected_sha256=stale)["status"] == "FAILED"
    assert run("delete_file", path="cfg.json", expected_sha256=stale)["status"] == "FAILED"
    assert (root / "cfg.json").read_text() == '{"v": 1}'  # untouched
    fresh = _sha(b'{"v": 1}')
    assert run("modify_file", path="cfg.json", content='{"v": 2}', expected_sha256=fresh)["status"] == "SUCCESS"


def test_move_refuses_overwrite_unless_asked(ws):
    run, root = ws["run"], ws["root"]
    (root / "a.py").write_text("a")
    (root / "b.py").write_text("b")
    assert run("move_file", source="a.py", destination="b.py")["status"] == "FAILED"
    assert (root / "a.py").exists()
    replaced = run("move_file", source="a.py", destination="b.py", overwrite=True)
    assert replaced["status"] == "SUCCESS" and (root / "b.py").read_text() == "a"
    assert replaced["output"]["replaced_sha256"] == _sha(b"b")


@pytest.mark.parametrize("tool, arguments", [
    ("delete_file", {"path": "../outside.txt"}),
    ("move_file", {"source": "keep.txt", "destination": "../escaped.txt"}),
    ("move_file", {"source": "keep.txt", "destination": ".git/hooks/pre-commit"}),
    ("make_directory", {"path": ".git/evil"}),
    ("make_directory", {"path": "node_modules/x"}),
    ("edit_file", {"path": "node_modules/lib.js", "old_text": "a", "new_text": "b"}),
])
def test_paths_outside_scope_are_refused(ws, tool, arguments):
    root = ws["root"]
    (root / "keep.txt").write_text("keep")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "lib.js").write_text("a")
    result = ws["run"](tool, **arguments)
    assert result["status"] == "FAILED"
    assert (root / "keep.txt").read_text() == "keep"
    assert not (root.parent / "escaped.txt").exists()
