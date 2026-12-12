"""Local git bookkeeping for agent merges: the agents' verified changes land in the project's local clone like an
editor's would, and are committed on a per-task branch (``st/task-<id>``) so the user gets normal git history,
diffs and the option to merge, rebase or discard. Never pushes. Set ST_GIT_AUTOCOMMIT=false to leave the working
tree uncommitted.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

logger = logging.getLogger(__name__)


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=60, check=False)


def enabled() -> bool:
    """On by default; off under pytest unless a test opts in, so test runs never touch a developer's checkout."""
    setting = os.getenv("ST_GIT_AUTOCOMMIT")
    if setting is not None:
        return setting.lower() != "false"
    return "pytest" not in sys.modules


def is_repo(root: Path) -> bool:
    try:
        return _git(root, "rev-parse", "--is-inside-work-tree").stdout.strip() == "true"
    except (OSError, subprocess.TimeoutExpired):
        return False


def task_branch(task_id: str) -> str:
    return f"st/task-{task_id[:8]}"


def prepare_branch(root: Path, task_id: str) -> str | None:
    """Switch to the task branch before agent changes are written. Stays on the current branch (and returns it)
    when the user has uncommitted work, so their changes are never carried onto or lost by a checkout."""
    if not enabled() or not is_repo(root):
        return None
    branch = task_branch(task_id)
    current = _git(root, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if current == branch:
        return branch
    if _git(root, "status", "--porcelain").stdout.strip():
        logger.warning("working tree at %s has uncommitted changes; agent commit stays on %s", root, current)
        return current or None
    exists = _git(root, "rev-parse", "--verify", "--quiet", branch).returncode == 0
    result = _git(root, "checkout", branch) if exists else _git(root, "checkout", "-b", branch)
    return branch if result.returncode == 0 else (current or None)


def commit(root: Path, paths: list[str], message: str) -> dict | None:
    """Commit exactly the merged paths. Returns {branch, commit} or None when git is unavailable or disabled."""
    if not enabled() or not paths or not is_repo(root):
        return None
    _git(root, "add", "-A", "--", *paths)
    result = _git(root, "-c", "user.name=Secure Token Agents", "-c", "user.email=agents@securetoken.local",
                  "commit", "--no-verify", "-m", message, "--", *paths)
    if result.returncode != 0:
        logger.warning("agent commit skipped: %s", (result.stderr or result.stdout).strip()[-300:])
        return None
    return {"branch": _git(root, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(),
            "commit": _git(root, "rev-parse", "HEAD").stdout.strip()}
