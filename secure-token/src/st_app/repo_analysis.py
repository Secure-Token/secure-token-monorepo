import hashlib
import json
import subprocess
from pathlib import Path

from .services import SECRET_PATTERN, sha256_bytes

EXCLUDED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "dist",
    "build",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
}

SUPPORTED_EXTENSIONS = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".json",
    ".md",
    ".toml",
    ".yaml",
    ".yml",
    ".sql",
    ".html",
    ".css",
    ".ps1",
    ".sh",
    ".txt",
}


class RepoAnalysisError(ValueError):
    """Raised when a repository cannot be accessed or analyzed."""


def _run_git(workspace: Path, args: list[str]) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(workspace), *args],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        return proc.stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
        return None


def analyze_repository(
    repo_path: Path,
    max_files: int = 80,
    max_file_bytes: int = 32 * 1024,
    max_total_bytes: int = 256 * 1024,
) -> dict:
    """Inspect an authorized local repository, redact secrets, and extract bounded source context."""
    if not repo_path.exists() or not repo_path.is_dir():
        raise RepoAnalysisError(f"Repository path is missing or inaccessible: {repo_path}")

    root = repo_path.resolve()
    branch = _run_git(root, ["rev-parse", "--abbrev-ref", "HEAD"])
    commit = _run_git(root, ["rev-parse", "HEAD"])
    dirty_raw = _run_git(root, ["status", "--porcelain"])
    git_dirty = bool(dirty_raw) if dirty_raw is not None else None

    files_for_snapshot: list[dict] = []
    extracted_files: list[dict] = []
    skipped_files: list[dict] = []
    total_bytes = 0

    for path in sorted(root.rglob("*")):
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            continue

        parts = Path(rel).parts
        if any(part in EXCLUDED_DIRS or part.startswith(".") for part in parts):
            continue

        if path.is_symlink():
            skipped_files.append({"path": rel, "reason": "symlink_excluded"})
            continue

        if not path.is_file():
            continue

        if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            skipped_files.append({"path": rel, "reason": "unsupported_extension"})
            continue

        try:
            raw_bytes = path.read_bytes()
        except OSError as exc:
            skipped_files.append({"path": rel, "reason": f"unreadable: {exc}"})
            continue

        if b"\x00" in raw_bytes[:1024]:
            skipped_files.append({"path": rel, "reason": "binary_file"})
            continue

        text = raw_bytes.decode("utf-8", errors="replace")
        redacted = SECRET_PATTERN.search(text) is not None
        if redacted:
            content_for_hash = b"[REDACTED SECRET]"
            snippet = "[REDACTED SECRET]"
        else:
            content_for_hash = raw_bytes
            snippet = text[:4000]

        file_hash = sha256_bytes(content_for_hash)
        files_for_snapshot.append(
            {
                "path": rel,
                "sha256": file_hash,
                "redacted": redacted,
            }
        )

        if len(raw_bytes) > max_file_bytes:
            skipped_files.append({"path": rel, "reason": "exceeds_file_size_limit"})
            continue

        if len(extracted_files) < max_files and total_bytes + len(snippet.encode("utf-8")) <= max_total_bytes:
            extracted_files.append(
                {
                    "path": rel,
                    "redacted": redacted,
                    "excerpt": snippet,
                }
            )
            total_bytes += len(snippet.encode("utf-8"))
        else:
            skipped_files.append({"path": rel, "reason": "context_budget_limit"})

    tree_payload = json.dumps(files_for_snapshot, sort_keys=True, separators=(",", ":")).encode("utf-8")
    tree_hash = hashlib.sha256(tree_payload).hexdigest()

    return {
        "repository_path": str(root),
        "branch": branch,
        "commit": commit,
        "git_dirty": git_dirty,
        "tree_hash": tree_hash,
        "snapshot_items": files_for_snapshot,
        "extracted_files": extracted_files,
        "skipped_files": skipped_files,
        "is_empty": len(files_for_snapshot) == 0,
    }
