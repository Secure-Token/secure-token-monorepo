import difflib
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import (
    Project,
    Task,
    ToolMutation,
    ToolOperationAudit,
    WorkflowExecution,
)
from .sandbox import run_sandbox
from .services import latest_requirement_version_for_task

MAX_FILE_SIZE = 5 * 1024 * 1024
MAX_OUTPUT_SIZE = 1024 * 1024
EXCLUDED_PARTS = {".git", ".venv", "venv", "node_modules", "dist", "build", "__pycache__"}
ALLOWED_EXECUTABLES = {"python", "python.exe", "pytest", "ruff", "git", "npm", "node"}
# Allowed programs must not become a way to run arbitrary code: no inline code, no config overrides, no package
# installs, and git/npm only for read-only or test subcommands.
INLINE_CODE_FLAGS = {"-c", "-e", "--eval", "-p", "--print", "--exec", "-x"}
GIT_SUBCOMMANDS = {"status", "diff", "log", "show", "ls-files", "blame", "rev-parse"}
NPM_SUBCOMMANDS = {"test", "run", "ls"}
SAFE_INLINE = re.compile(r"pass|import [A-Za-z_][\w.]*(\s*,\s*[A-Za-z_][\w.]*)*")
PYTHON_MODULES = {"pytest", "unittest", "ruff", "mypy", "compileall", "doctest"}


def check_command(executable: str, arguments: list[str]) -> None:
    """Refuse argument patterns that would turn an allowed program into a shell."""
    name = executable.lower().removesuffix(".exe")
    first = arguments[0] if arguments else ""
    for index, arg in enumerate(arguments):
        if name in ("python", "node") and (arg in INLINE_CODE_FLAGS or arg.startswith(("-c", "--eval=", "--exec="))):
            code = arguments[index + 1] if arg == "-c" and index + 1 < len(arguments) else None
            if name == "python" and code is not None and SAFE_INLINE.fullmatch(code.strip()):
                continue  # "import a.b, c" or "pass": the build/import checks the planner runs
            raise ToolError("Inline code is not allowed; put code in a file in the workspace")
        if arg.startswith("!"):
            raise ToolError("Shell escapes are not allowed")
    git_config = any(a == "-c" or a.startswith(("--config", "--exec")) for a in arguments)
    if name == "git" and (first not in GIT_SUBCOMMANDS or git_config):
        raise ToolError(f"git is limited to: {', '.join(sorted(GIT_SUBCOMMANDS))}")
    if name == "npm" and (first not in NPM_SUBCOMMANDS or {"exec", "install", "i"} & set(arguments)):
        raise ToolError(f"npm is limited to: {', '.join(sorted(NPM_SUBCOMMANDS))}")
    if name == "python" and first == "-m" and (len(arguments) < 2 or arguments[1] not in PYTHON_MODULES):
        raise ToolError(f"python -m is limited to: {', '.join(sorted(PYTHON_MODULES))}")


class ToolArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReadFileArgs(ToolArguments):
    path: str = Field(min_length=1)
    max_bytes: int = Field(default=MAX_FILE_SIZE, ge=1, le=MAX_FILE_SIZE)


class ListDirectoryArgs(ToolArguments):
    path: str = Field(default=".")


class SearchCodeArgs(ToolArguments):
    path: str = Field(default=".")
    pattern: str = Field(min_length=1, max_length=500)
    max_results: int = Field(default=100, ge=1, le=1000)


class CreateFileArgs(ToolArguments):
    path: str = Field(min_length=1)
    content: str = Field(default="")
    max_bytes: int = Field(default=MAX_FILE_SIZE, ge=1, le=MAX_FILE_SIZE)


class ModifyFileArgs(ToolArguments):
    path: str = Field(min_length=1)
    content: str = Field(min_length=0)
    # Optimistic concurrency: refuse to overwrite a file that changed since the agent read it.
    expected_sha256: str | None = Field(default=None, min_length=64, max_length=64)


class EditFileArgs(ToolArguments):
    path: str = Field(min_length=1)
    old_text: str = Field(min_length=1)
    new_text: str
    expected_occurrences: int = Field(default=1, ge=1, le=1000)


class DeleteFileArgs(ToolArguments):
    path: str = Field(min_length=1)
    expected_sha256: str | None = Field(default=None, min_length=64, max_length=64)


class MoveFileArgs(ToolArguments):
    source: str = Field(min_length=1)
    destination: str = Field(min_length=1)
    overwrite: bool = False


class MakeDirectoryArgs(ToolArguments):
    path: str = Field(min_length=1)


class PatchHunk(ToolArguments):
    before: str = Field(min_length=1)
    after: str


class ApplyPatchArgs(ToolArguments):
    path: str = Field(min_length=1)
    hunks: list[PatchHunk] = Field(min_length=1)


class InspectDiffArgs(ToolArguments):
    path: str = Field(min_length=1)
    before: str


class RunCommandArgs(ToolArguments):
    executable: str = Field(min_length=1)
    arguments: list[str] = Field(default_factory=list)
    working_directory: str = Field(default=".")
    timeout_seconds: int = Field(default=300, ge=1, le=900)


class RunTestsArgs(ToolArguments):
    executable: Literal["python", "python.exe", "pytest", "npm"] = "pytest"
    arguments: list[str] = Field(default_factory=list)
    working_directory: str = Field(default=".")
    timeout_seconds: int = Field(default=300, ge=1, le=900)


class RememberArgs(ToolArguments):
    kind: str = Field(default="PROJECT_FACT")
    text: str = Field(min_length=3, max_length=2000)
    subject: str | None = Field(default=None, max_length=160)
    source_refs: list[str] = Field(default_factory=list, max_length=10)


class RecallArgs(ToolArguments):
    query: str = Field(min_length=2, max_length=300)
    limit: int = Field(default=8, ge=1, le=20)


class SymbolArgs(ToolArguments):
    name: str = Field(min_length=1, max_length=255)


class IndexSearchArgs(ToolArguments):
    query: str = Field(min_length=2, max_length=300)
    limit: int = Field(default=8, ge=1, le=20)


# Values differ per tool; dispatch below reads the tool-specific fields (pydantic validates them at runtime).
ARGUMENT_TYPES: dict[str, Any] = {
    "read_file": ReadFileArgs,
    "list_directory": ListDirectoryArgs,
    "search_code": SearchCodeArgs,
    "create_file": CreateFileArgs,
    "modify_file": ModifyFileArgs,
    "edit_file": EditFileArgs,
    "apply_patch": ApplyPatchArgs,
    "delete_file": DeleteFileArgs,
    "move_file": MoveFileArgs,
    "make_directory": MakeDirectoryArgs,
    "inspect_diff": InspectDiffArgs,
    "run_command": RunCommandArgs,
    "run_tests": RunTestsArgs,
    # knowledge tools (agent_knowledge.py): shared project memory and the code index, never the workspace
    "remember": RememberArgs,
    "recall": RecallArgs,
    "find_symbol": SymbolArgs,
    "find_references": SymbolArgs,
    "index_search": IndexSearchArgs,
}
KNOWLEDGE_TOOL_NAMES = {"remember", "recall", "find_symbol", "find_references", "index_search"}
READ_TOOL_NAMES = {"read_file", "list_directory", "search_code", "inspect_diff", *KNOWLEDGE_TOOL_NAMES}

TOOL_REGISTRY = {
    name: {
        "name": name,
        "input_schema": model.model_json_schema(),
        "required_permissions": (["memory:write"] if name == "remember" else ["project:read"]
                                 if name in KNOWLEDGE_TOOL_NAMES else ["workspace:read"]
                                 if name in READ_TOOL_NAMES else ["workspace:write"]),
        "allowed_operation": "READ" if name in READ_TOOL_NAMES else "MUTATE",
        "workspace_restricted": name not in KNOWLEDGE_TOOL_NAMES,
    }
    for name, model in ARGUMENT_TYPES.items()
}


class ToolError(ValueError):
    pass


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def resolve_workspace_path(root: Path, requested: str) -> Path:
    root = root.resolve(strict=True)
    requested_path = Path(requested)
    if ".." in requested_path.parts:
        raise ToolError("Workspace traversal is not allowed")
    candidate = requested_path if requested_path.is_absolute() else root / requested_path
    if candidate.is_symlink():
        raise ToolError("Symbolic-link paths are not allowed")
    candidate = candidate.resolve(strict=False)
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ToolError("Path is outside the authorized workspace") from exc
    if candidate != root and candidate.is_symlink():
        raise ToolError("Symbolic-link paths are not allowed")
    return candidate


def validate_existing_file(root: Path, requested: str, max_bytes: int = MAX_FILE_SIZE) -> tuple[Path, bytes]:
    path = resolve_workspace_path(root, requested)
    if not path.exists() or not path.is_file():
        raise ToolError("Target file does not exist")
    if path.is_symlink():
        raise ToolError("Symbolic-link paths are not allowed")
    content = path.read_bytes()
    if len(content) > max_bytes:
        raise ToolError("File exceeds configured size limit")
    return path, content


def validate_parent(root: Path, requested: str, *, create_parents: bool = False) -> tuple[Path, Path]:
    """The resolved target and its parent. With create_parents, missing directories are created, but only after the
    target resolved inside the workspace (existing ancestors' symlinks resolved first) and never under .git."""
    path = resolve_workspace_path(root, requested)
    parent = path.parent
    if create_parents and not parent.exists():
        reject_git_metadata(root, path)
        if any(part in EXCLUDED_PARTS for part in path.relative_to(root.resolve()).parts):
            raise ToolError("Path is in an excluded directory")
        parent.mkdir(parents=True, exist_ok=True)
        if parent.resolve() != parent or not parent.is_relative_to(root.resolve()):
            raise ToolError("Path is outside the authorized workspace")
    if not parent.exists() or not parent.is_dir():
        raise ToolError("Parent directory does not exist")
    if path.is_symlink():
        raise ToolError("Symbolic-link paths are not allowed")
    return path, parent


def reject_git_metadata(root: Path, path: Path) -> None:
    if any(part.lower().rstrip(". ") == ".git" for part in path.relative_to(root).parts):
        raise ToolError("Writing to Git metadata is not allowed")


def search_workspace(root: Path, args: SearchCodeArgs) -> list[dict]:
    base = resolve_workspace_path(root, args.path)
    if not base.exists():
        raise ToolError("Search path does not exist")
    if not base.is_dir():
        raise ToolError("Search path must be a directory")
    matches: list[dict] = []
    for path in base.rglob("*"):
        if len(matches) >= args.max_results:
            break
        if not path.is_file():
            continue
        if path.is_symlink():
            continue
        if any(part in EXCLUDED_PARTS for part in path.relative_to(root).parts):
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line_no, line in enumerate(lines, start=1):
            if args.pattern in line:
                matches.append({
                    "path": path.relative_to(root).as_posix(),
                    "line": line_no,
                    "text": line[:500],
                })
                if len(matches) >= args.max_results:
                    break
    return matches


def audit_output(value: dict) -> str:
    canonical = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256_bytes(canonical.encode("utf-8"))


def record_mutation(
    db: Session,
    task: Task,
    execution_id: str | None,
    tool_name: str,
    path: str,
    before_hash: str | None,
    after_hash: str | None,
    change_type: str,
) -> None:
    if execution_id is None:
        version = latest_requirement_version_for_task(db, task.task_id)
        if version is not None:
            execution = db.scalars(
                select(WorkflowExecution)
                .where(
                    WorkflowExecution.task_id == task.task_id,
                    WorkflowExecution.requirement_version_id == version.requirement_version_id,
                )
                .order_by(WorkflowExecution.started_at.desc())
            ).first()
            execution_id = execution.execution_id if execution else None
    db.add(ToolMutation(
        task_id=task.task_id,
        execution_id=execution_id,
        tool_name=tool_name,
        file_path=path,
        change_type=change_type,
        before_sha256=before_hash,
        after_sha256=after_hash,
    ))


def _writable(root: Path, path: Path) -> None:
    """Agents never write Git metadata or excluded directories (dependencies, build output, virtualenvs)."""
    reject_git_metadata(root, path)
    if any(part in EXCLUDED_PARTS for part in path.relative_to(root).parts):
        raise ToolError("Path is in an excluded directory")


def _verify_written(path: Path, expected_hash: str | None) -> None:
    """Effect check: the bytes on disk must be exactly what was recorded (or the file must be gone)."""
    if expected_hash is None:
        if path.exists():
            raise ToolError("Verification failed: the file still exists after the operation")
        return
    if not path.is_file() or sha256_bytes(path.read_bytes()) != expected_hash:
        raise ToolError("Verification failed: the file on disk does not match what was written")


def _guard_hash(before: bytes, expected: str | None) -> None:
    if expected is not None and sha256_bytes(before) != expected:
        raise ToolError("The file changed since it was read (sha256 mismatch); read it again before writing")


def tool_input_hash(tool_name: str, arguments: dict[str, Any]) -> str:
    """Identify a tool call by its validated arguments, with defaults applied."""
    parsed = ARGUMENT_TYPES[tool_name].model_validate(arguments)
    return sha256_bytes(
        json.dumps({"tool": tool_name, "arguments": parsed.model_dump()}, sort_keys=True).encode("utf-8")
    )


PROJECT_READ_TOOLS = {"read_file", "list_directory", "search_code"}


def may_use_task_tools(db: Session, project_id: str, task_user_id: str, user_id: str) -> bool:
    """Owners and admins may run tools on any task of their project; members on their own tasks."""
    from .identity import active_membership

    membership = active_membership(db, project_id, user_id)
    if membership is None:
        return False
    return membership.role in ("OWNER", "ADMIN") or (membership.role == "MEMBER" and task_user_id == user_id)


SECRET_FILE = re.compile(r"(^\.env(\..*)?$|\.pem$|\.key$|^id_(rsa|ed25519|ecdsa)$|\.p12$|\.pfx$|"
                         r"^credentials(\.json)?$|^\.netrc$|^\.npmrc$|^\.pypirc$)", re.IGNORECASE)


def refuse_secret_file(path: Path) -> None:
    """Secrets never leave through a read tool: .env files, private keys, credential stores."""
    if SECRET_FILE.search(path.name) and not path.name.endswith((".example", ".sample", ".template")):
        raise ToolError(f"{path.name} holds secrets and cannot be read through a tool")


def run_read_tool(root: Path, tool_name: str, parsed: Any) -> dict:
    """The read-only tools, against any folder already resolved and authorized by the caller."""
    if tool_name == "read_file":
        path, content = validate_existing_file(root, parsed.path, parsed.max_bytes)
        refuse_secret_file(path)
        if any(part in EXCLUDED_PARTS for part in path.relative_to(root).parts):
            raise ToolError("Path is in an excluded directory")
        return {"path": path.relative_to(root).as_posix(), "size": len(content), "sha256": sha256_bytes(content),
                "content": content.decode("utf-8", errors="replace")}
    if tool_name == "list_directory":
        directory = resolve_workspace_path(root, parsed.path)
        if not directory.exists() or not directory.is_dir():
            raise ToolError("Directory does not exist")
        return {"path": directory.relative_to(root).as_posix(),
                "entries": [{"name": child.name, "type": "directory" if child.is_dir() else "file",
                             "symlink": child.is_symlink()}
                            for child in sorted(directory.iterdir(), key=lambda item: item.name)
                            if child.name != ".git"]}
    if tool_name == "search_code":
        return {"matches": search_workspace(root, parsed)}
    raise ToolError("Not a read-only project tool")


def run_project_read_tool(db: Session, project_id: str, tool_name: str, arguments: dict[str, Any]) -> dict:
    """A read-only tool on the project's repository with no task: browsing the code from the workspace chat."""
    project = db.get(Project, project_id)
    if project is None:
        raise ToolError("Project not found")
    if not project.is_authorized:
        raise ToolError("Project workspace is not authorized")
    if tool_name not in PROJECT_READ_TOOLS:
        raise ToolError(f"Only {', '.join(sorted(PROJECT_READ_TOOLS))} run without a task; open a task to use "
                        f"{tool_name}")
    try:
        parsed = ARGUMENT_TYPES[tool_name].model_validate(arguments)
    except ValueError as exc:
        raise ToolError(f"Invalid tool arguments: {exc}") from exc
    root = Path(project.repository_path or "")
    if not root.is_dir():
        raise ToolError("The project's repository folder does not exist")
    return {"tool_name": tool_name, "status": "SUCCESS", "output": run_read_tool(root.resolve(strict=True), tool_name,
                                                                                 parsed)}


def execute_tool(
    db: Session,
    task_id: str,
    user_id: str,
    tool_name: str,
    arguments: dict[str, Any],
    execution_id: str | None = None,
    *,
    workspace_root: Path | None = None,
) -> dict:
    """Run one of the registered tools (TOOL_REGISTRY).

    ``workspace_root`` is passed only by the harness (child 08/09) after it has re-checked the agent
    grant, path scope, lock fencing token and budget; the call then runs inside that task's isolated
    workspace instead of the project repository, and the owner check is replaced by those checks.
    """
    task = db.get(Task, task_id)
    if not task:
        raise ToolError("Task not found")
    project = db.get(Project, task.project_id)
    if not project:
        raise ToolError("Project not found")
    if workspace_root is None and not may_use_task_tools(db, project.project_id, task.user_id, user_id):
        raise ToolError("User may not run tools on this task")
    if not project.is_authorized:
        raise ToolError("Project workspace is not authorized")

    if tool_name not in TOOL_REGISTRY:
        raise ToolError("Unregistered tool")
    args_model = ARGUMENT_TYPES[tool_name]
    try:
        parsed = args_model.model_validate(arguments)
    except (OSError, UnicodeDecodeError, ValueError, RuntimeError) as exc:
        raise ToolError(f"Invalid tool arguments: {exc}") from exc

    input_hash = tool_input_hash(tool_name, arguments)
    started = time.monotonic()
    status = "SUCCESS"
    isolation = "NOT_EXECUTED"
    exit_code: int | None = None
    stdout: str | None = None
    stderr: str | None = None

    try:
        root = Path(workspace_root or project.repository_path)
        if not root.exists() or not root.is_dir():
            raise ToolError("Authorized workspace does not exist")
        root = root.resolve(strict=True)

        if tool_name in PROJECT_READ_TOOLS:
            output = run_read_tool(root, tool_name, parsed)
        elif tool_name == "create_file":
            path, _ = validate_parent(root, parsed.path, create_parents=True)
            reject_git_metadata(root, path)
            if path.exists():
                raise ToolError("create_file does not allow overwrites")
            content_bytes = parsed.content.encode("utf-8")
            if len(content_bytes) > parsed.max_bytes:
                raise ToolError("File exceeds configured size limit")
            path.write_bytes(content_bytes)
            after_hash = sha256_bytes(content_bytes)
            _verify_written(path, after_hash)
            record_mutation(db, task, execution_id, tool_name, path.relative_to(root).as_posix(), None, after_hash, "ADDED")
            output = {
                "path": path.relative_to(root).as_posix(),
                "sha256": after_hash,
                "operation": "ADDED",
            }
        elif tool_name == "modify_file":
            path, before = validate_existing_file(root, parsed.path)
            _writable(root, path)
            _guard_hash(before, parsed.expected_sha256)
            content_bytes = parsed.content.encode("utf-8")
            if len(content_bytes) > MAX_FILE_SIZE:
                raise ToolError("File exceeds configured size limit")
            before_hash = sha256_bytes(before)
            path.write_bytes(content_bytes)
            after_hash = sha256_bytes(content_bytes)
            _verify_written(path, after_hash)
            change_type = "UNCHANGED" if before_hash == after_hash else "MODIFIED"
            record_mutation(db, task, execution_id, tool_name, path.relative_to(root).as_posix(), before_hash, after_hash, change_type)
            output = {
                "path": path.relative_to(root).as_posix(),
                "before_sha256": before_hash,
                "after_sha256": after_hash,
                "operation": change_type,
            }
        elif tool_name == "apply_patch":
            path, before = validate_existing_file(root, parsed.path)
            reject_git_metadata(root, path)
            text = before.decode("utf-8")
            for hunk in parsed.hunks:
                count = text.count(hunk.before)
                if count == 0:
                    raise ToolError("Stale patch context")
                if count != 1:
                    raise ToolError("Patch context is ambiguous")
                text = text.replace(hunk.before, hunk.after, 1)
            content_bytes = text.encode("utf-8")
            if len(content_bytes) > MAX_FILE_SIZE:
                raise ToolError("Patched file exceeds configured size limit")
            before_hash = sha256_bytes(before)
            path.write_bytes(content_bytes)
            after_hash = sha256_bytes(content_bytes)
            _verify_written(path, after_hash)
            change_type = "UNCHANGED" if before_hash == after_hash else "MODIFIED"
            record_mutation(db, task, execution_id, tool_name, path.relative_to(root).as_posix(), before_hash, after_hash, change_type)
            output = {
                "path": path.relative_to(root).as_posix(),
                "before_sha256": before_hash,
                "after_sha256": after_hash,
                "operation": change_type,
                "applied_hunks": len(parsed.hunks),
            }
        elif tool_name == "edit_file":
            path, before = validate_existing_file(root, parsed.path)
            _writable(root, path)
            text = before.decode("utf-8")
            found = text.count(parsed.old_text)
            if found == 0:
                raise ToolError("old_text was not found; read the file again and copy the exact text")
            if found != parsed.expected_occurrences:
                raise ToolError(f"old_text occurs {found} times, expected {parsed.expected_occurrences}; "
                                "add surrounding lines to make it unique or set expected_occurrences")
            content_bytes = text.replace(parsed.old_text, parsed.new_text).encode("utf-8")
            if len(content_bytes) > MAX_FILE_SIZE:
                raise ToolError("Edited file exceeds configured size limit")
            before_hash, after_hash = sha256_bytes(before), sha256_bytes(content_bytes)
            path.write_bytes(content_bytes)
            _verify_written(path, after_hash)
            change_type = "UNCHANGED" if before_hash == after_hash else "MODIFIED"
            rel = path.relative_to(root).as_posix()
            record_mutation(db, task, execution_id, tool_name, rel, before_hash, after_hash, change_type)
            output = {"path": rel, "before_sha256": before_hash, "after_sha256": after_hash,
                      "operation": change_type, "replacements": found}
        elif tool_name == "delete_file":
            path, before = validate_existing_file(root, parsed.path)
            _writable(root, path)
            _guard_hash(before, parsed.expected_sha256)
            before_hash = sha256_bytes(before)
            path.unlink()
            _verify_written(path, None)
            rel = path.relative_to(root).as_posix()
            record_mutation(db, task, execution_id, tool_name, rel, before_hash, None, "DELETED")
            output = {"path": rel, "before_sha256": before_hash, "operation": "DELETED"}
        elif tool_name == "move_file":
            source, data = validate_existing_file(root, parsed.source)
            _writable(root, source)
            destination, _ = validate_parent(root, parsed.destination, create_parents=True)
            _writable(root, destination)
            if destination == source:
                raise ToolError("Source and destination are the same file")
            replaced_hash = None
            if destination.exists():
                if not parsed.overwrite or not destination.is_file():
                    raise ToolError("Destination exists; set overwrite to replace a file")
                replaced_hash = sha256_bytes(destination.read_bytes())
            digest = sha256_bytes(data)
            source.replace(destination)
            _verify_written(source, None)
            _verify_written(destination, digest)
            src_rel, dst_rel = source.relative_to(root).as_posix(), destination.relative_to(root).as_posix()
            record_mutation(db, task, execution_id, tool_name, src_rel, digest, None, "DELETED")
            record_mutation(db, task, execution_id, tool_name, dst_rel, replaced_hash, digest,
                            "MODIFIED" if replaced_hash else "ADDED")
            output = {"source": src_rel, "destination": dst_rel, "sha256": digest, "operation": "MOVED",
                      "replaced_sha256": replaced_hash}
        elif tool_name == "make_directory":
            path = resolve_workspace_path(root, parsed.path)
            _writable(root, path)
            if path.exists() and not path.is_dir():
                raise ToolError("A file with that name already exists")
            existed = path.is_dir()
            path.mkdir(parents=True, exist_ok=True)
            if path.resolve() != path or not path.is_dir():
                raise ToolError("Verification failed: the directory was not created inside the workspace")
            output = {"path": path.relative_to(root).as_posix(), "operation": "EXISTS" if existed else "CREATED"}
        elif tool_name == "inspect_diff":
            path, after = validate_existing_file(root, parsed.path)
            before_lines = parsed.before.splitlines(keepends=True)
            after_lines = after.decode("utf-8", errors="replace").splitlines(keepends=True)
            diff = "".join(difflib.unified_diff(
                before_lines,
                after_lines,
                fromfile=f"a/{path.relative_to(root).as_posix()}",
                tofile=f"b/{path.relative_to(root).as_posix()}",
            ))
            output = {
                "path": path.relative_to(root).as_posix(),
                "before_sha256": sha256_bytes(parsed.before.encode("utf-8")),
                "after_sha256": sha256_bytes(after),
                "diff": diff,
            }
        elif tool_name in {"run_command", "run_tests"}:
            if tool_name == "run_tests":
                executable = parsed.executable
                arguments = parsed.arguments
            else:
                executable = parsed.executable
                if executable not in ALLOWED_EXECUTABLES:
                    raise ToolError("Executable is not allowed")
                arguments = parsed.arguments
            for arg in arguments:
                if any(token in arg for token in ("&&", "|", ";", "`", "$(", "\n", "\r")):
                    raise ToolError("Shell metacharacters are not allowed")
            check_command(executable, list(arguments))
            working_directory = resolve_workspace_path(root, parsed.working_directory)
            if not working_directory.exists() or not working_directory.is_dir():
                raise ToolError("Working directory does not exist")
            result = run_sandbox(
                [executable, *arguments],
                working_directory,
                timeout=parsed.timeout_seconds,
            )
            isolation = result["isolation_level"]
            exit_code = result["returncode"]
            stdout = result["stdout"][:MAX_OUTPUT_SIZE]
            stderr = result["stderr"][:MAX_OUTPUT_SIZE]
            if len(result["stdout"]) > MAX_OUTPUT_SIZE:
                stdout += "\n[OUTPUT_TRUNCATED]"
            if len(result["stderr"]) > MAX_OUTPUT_SIZE:
                stderr += "\n[OUTPUT_TRUNCATED]"
            output = {
                "executable": executable,
                "arguments": arguments,
                "working_directory": working_directory.relative_to(root).as_posix(),
                "exit_code": exit_code,
                "stdout": stdout,
                "stderr": stderr,
                "isolation_level": isolation,
                "duration_ms": int((time.monotonic() - started) * 1000),
            }
            if exit_code != 0:
                status = "FAILED"
        else:
            raise ToolError("Unregistered tool")
    except ToolError as exc:
        status = "FAILED"
        stderr = str(exc)
        output = {"error": {"code": "TOOL_VALIDATION_ERROR", "message": str(exc)}}
    except (OSError, UnicodeDecodeError, ValueError, RuntimeError) as exc:
        status = "FAILED"
        stderr = str(exc)
        output = {"error": {"code": "TOOL_EXECUTION_ERROR", "message": str(exc)}}

    duration_ms = int((time.monotonic() - started) * 1000)
    output_hash = audit_output(output)
    audit = ToolOperationAudit(
        execution_id=execution_id,
        task_id=task.task_id,
        project_id=project.project_id,
        tool_name=tool_name,
        input_hash=input_hash,
        output_hash=output_hash,
        status=status,
        isolation_level=isolation if tool_name in {"run_command", "run_tests"} else "NONE",
        exit_code=exit_code,
        duration_ms=duration_ms,
        stdout=stdout[:MAX_OUTPUT_SIZE] if stdout else None,
        stderr=stderr[:MAX_OUTPUT_SIZE] if stderr else None,
    )
    db.add(audit)
    db.commit()
    db.refresh(audit)
    return {
        "operation_id": audit.operation_id,
        "tool_name": tool_name,
        "status": status,
        "output": output,
        "audit": {
            "input_hash": input_hash,
            "output_hash": output_hash,
            "duration_ms": duration_ms,
            "isolation_level": audit.isolation_level,
            "exit_code": exit_code,
        },
    }
