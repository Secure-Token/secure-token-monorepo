"""create_file may create missing directories, but only inside the workspace and never in excluded/.git paths."""
import os

import pytest

from src.st_app.tools import ToolError, validate_parent


def test_missing_parents_are_created_inside_the_workspace(tmp_path):
    path, parent = validate_parent(tmp_path, "todo/cli/app.py", create_parents=True)
    assert parent.is_dir() and path == (tmp_path / "todo" / "cli" / "app.py").resolve()


def test_without_the_flag_a_missing_parent_is_still_refused(tmp_path):
    with pytest.raises(ToolError, match="Parent directory does not exist"):
        validate_parent(tmp_path, "new/app.py")


@pytest.mark.parametrize("requested", ["../escape/x.py", ".git/hooks/pre-commit", "node_modules/pkg/x.js",
                                       "a/__pycache__/x.py"])
def test_traversal_git_and_excluded_directories_are_never_created(tmp_path, requested):
    with pytest.raises(ToolError):
        validate_parent(tmp_path, requested, create_parents=True)
    assert not any(p.is_dir() for p in tmp_path.iterdir())


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs elevated rights on Windows")
def test_symlinked_ancestor_pointing_outside_is_refused(tmp_path):
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (tmp_path / "link").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ToolError):
        validate_parent(tmp_path, "link/new/x.py", create_parents=True)
    assert not (outside / "new").exists()
