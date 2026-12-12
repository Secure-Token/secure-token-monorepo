import subprocess

from src.st_app import git_ops


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


def test_agent_changes_are_committed_on_a_task_branch(tmp_path, monkeypatch):
    monkeypatch.setenv("ST_GIT_AUTOCOMMIT", "true")
    _git(tmp_path, "init", "-q")
    (tmp_path / "app.py").write_text("x = 1\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
    branch = git_ops.prepare_branch(tmp_path, "abcdef1234")
    assert branch == "st/task-abcdef12"
    (tmp_path / "app.py").write_text("x = 2\n")
    result = git_ops.commit(tmp_path, ["app.py"], "Patch the defect")
    assert result and result["branch"] == "st/task-abcdef12"
    assert _git(tmp_path, "log", "-1", "--format=%s") == "Patch the defect"


def test_dirty_tree_is_never_switched(tmp_path, monkeypatch):
    monkeypatch.setenv("ST_GIT_AUTOCOMMIT", "true")
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "a.txt").write_text("1")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
    (tmp_path / "a.txt").write_text("user edit")
    assert git_ops.prepare_branch(tmp_path, "abcdef1234") == "main"


def test_disabled_under_pytest_by_default(monkeypatch):
    monkeypatch.delenv("ST_GIT_AUTOCOMMIT", raising=False)
    assert git_ops.enabled() is False
