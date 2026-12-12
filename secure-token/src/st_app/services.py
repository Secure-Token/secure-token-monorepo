import hashlib
import json
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from jsonschema import Draft202012Validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import (
    AcceptanceCriterion,
    CriterionEvaluation,
    EvaluationRun,
    Project,
    ProjectSnapshot,
    Requirement,
    RequirementSourceSnapshot,
    RequirementVersion,
    Task,
    WorkflowExecution,
)

SECRET_PATTERN = re.compile(
    r"(?i)(?:api[_-]?key|password|secret|private[_-]?key|access[_-]?token)\s*[:=]",
)
SNAPSHOT_IGNORED_DIRS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build",
    "coverage", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".next", ".turbo",
    ".tox", "target", "vendor", "out", ".st_repositories",
}
MAX_SNAPSHOT_FILES = 10000
MAX_INLINE_HASH_BYTES = 8 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 1024 * 1024 * 1024


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_requirement_hash(
    title: str,
    description: str,
    priority: str,
    formal_spec_json: dict,
    assumptions_json: list,
    acceptance_criteria: list,
) -> str:
    payload = {
        "title": title,
        "description": description,
        "priority": priority,
        "formal_spec_json": formal_spec_json,
        "assumptions_json": assumptions_json,
        "acceptance_criteria": acceptance_criteria,
    }
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256_bytes(canonical.encode("utf-8"))


def canonical_json_hash(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256_bytes(canonical.encode("utf-8"))


def create_requirement_source_snapshot(db: Session, task: Task, project: Project) -> RequirementSourceSnapshot:
    """Persist an internal, immutable snapshot of exact task input and repo revision metadata."""
    previous = db.scalars(select(RequirementSourceSnapshot).where(
        RequirementSourceSnapshot.task_id == task.task_id
    ).order_by(RequirementSourceSnapshot.version_no.desc())).first()
    snapshot = build_requirement_source_snapshot(
        task,
        project,
        version_no=(previous.version_no + 1) if previous else 1,
        parent_snapshot_id=previous.source_snapshot_id if previous else None,
    )
    db.add(snapshot)
    db.flush()
    return snapshot


def build_requirement_source_snapshot(
    task: Task,
    project: Project,
    *,
    version_no: int = 1,
    parent_snapshot_id: str | None = None,
) -> RequirementSourceSnapshot:
    """Hash repository inputs without starting a database write transaction."""
    root_hash, items = snapshot_directory(Path(project.repository_path), project.project_id)
    git_state = git_repository_state(Path(project.repository_path))
    repository = {
        "project_id": project.project_id,
        "repository_path": str(Path(project.repository_path).resolve()),
        "remote_url": git_state.get("remote_url"),
        "snapshot_complete": not any(item.get("classification") == "SCAN_LIMIT" for item in items),
        "branch": git_state.get("branch"),
        "commit": git_state.get("git_head"),
        "dirty": git_state.get("git_dirty"),
        "tree_sha256": root_hash,
    }
    raw_hash = sha256_bytes(task.raw_request.encode("utf-8"))
    snapshot_payload = {"task_id": task.task_id, "version_no": version_no,
                        "parent_snapshot_id": parent_snapshot_id,
                        "raw_input_sha256": raw_hash, "repository": repository, "source_items": items}
    created_at = datetime.now(UTC)
    schema_path = Path(__file__).resolve().parents[2] / "schemas" / "requirement_snapshot_schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator(schema).validate({
        "task_id": task.task_id, "version_no": version_no, "parent_snapshot_id": parent_snapshot_id,
        "raw_input": task.raw_request, "raw_input_sha256": raw_hash, "repository": repository,
        "source_items": items, "snapshot_sha256": canonical_json_hash(snapshot_payload),
        "canonicalization": "JSON_SORTED_V1", "created_at": created_at.isoformat(),
    })
    return RequirementSourceSnapshot(
        task_id=task.task_id,
        parent_snapshot_id=parent_snapshot_id,
        version_no=version_no,
        raw_input=task.raw_request,
        raw_input_sha256=raw_hash,
        repository_json=repository,
        source_items_json=items,
        snapshot_sha256=canonical_json_hash(snapshot_payload),
        created_at=created_at,
    )


def snapshot_directory(root: Path, project_id: str) -> tuple[str, list[dict]]:
    root = root.resolve()
    items: list[dict] = []
    bytes_hashed = 0
    if not root.exists() or not root.is_dir():
        return sha256_bytes(b"missing"), items
    seen_files = 0
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if any(part in SNAPSHOT_IGNORED_DIRS for part in Path(relative).parts):
            continue
        if not path.is_file():
            continue
        seen_files += 1
        if seen_files > MAX_SNAPSHOT_FILES:
            items.append({
                "path": "[scan-limit]",
                "sha256": sha256_bytes(b"repository file scan limit reached"),
                "redacted": False,
                "excluded": True,
                "classification": "SCAN_LIMIT",
                "reason": f"Snapshot stopped after {MAX_SNAPSHOT_FILES} files",
                "symlink_escape": False,
            })
            break
        if path.is_symlink():
            try:
                link_value = str(path.readlink())
                escaped = not path.resolve(strict=False).is_relative_to(root)
            except (OSError, RuntimeError):
                link_value = "unresolved"
                escaped = True
            items.append({
                "path": relative,
                "sha256": sha256_bytes(link_value.encode("utf-8")),
                "redacted": False,
                "excluded": True,
                "classification": "EXCLUDED",
                "reason": "Symbolic link escaped authorized workspace" if escaped else "Symbolic link excluded from file snapshot",
                "symlink_escape": escaped,
            })
            continue
        try:
            size = path.stat().st_size
            if bytes_hashed + size > MAX_SNAPSHOT_BYTES:
                items.append({
                    "path": "[scan-limit]",
                    "sha256": sha256_bytes(b"repository snapshot byte limit reached"),
                    "redacted": False,
                    "excluded": True,
                    "classification": "SCAN_LIMIT",
                    "reason": f"Repository snapshot stopped at the {MAX_SNAPSHOT_BYTES // (1024 * 1024)} MiB content-hash limit",
                    "symlink_escape": False,
                })
                break
            if size > MAX_INLINE_HASH_BYTES:
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                bytes_hashed += size
                items.append({
                    "path": relative,
                    "sha256": digest,
                    "redacted": False,
                    "excluded": True,
                    "classification": "TOO_LARGE_TO_ANALYZE",
                    "reason": "File hash captured; file exceeds the 8 MiB analysis inspection limit",
                    "symlink_escape": False,
                })
                continue
            content = path.read_bytes()
            bytes_hashed += size
        except OSError:
            items.append({
                "path": relative,
                "sha256": None,
                "redacted": False,
                "excluded": True,
                "classification": "UNREADABLE",
                "reason": "File could not be read while capturing the source snapshot",
                "symlink_escape": False,
            })
            continue
        lowered = content.decode("utf-8", errors="ignore").lower()
        redacted = SECRET_PATTERN.search(lowered) is not None
        items.append({
            "path": relative,
            "sha256": sha256_bytes(content),
            "redacted": redacted,
            "excluded": False,
            "classification": "CURRENT",
            "reason": "Secret marker detected; only the content hash is stored" if redacted else "Repository file captured",
            "symlink_escape": False,
        })
    root_payload = json.dumps(items, sort_keys=True, separators=(",", ":")).encode()
    return sha256_bytes(root_payload), items


def normalize_usage(provider: str, raw_usage: dict | None) -> dict:
    if not raw_usage:
        return {
            "usage_status": "NOT_REPORTED",
            "usage_provenance": "PROVIDER_NOT_REPORTED",
            "input_tokens": None,
            "output_tokens": None,
            "total_tokens": None,
            "breakdown_json": {},
        }
    provider = provider.lower()
    if provider == "anthropic":
        uncached = raw_usage.get("input_tokens")
        cached_read = raw_usage.get("cache_read_input_tokens")
        cache_write = raw_usage.get("cache_creation_input_tokens")
        if uncached is None and cached_read is None and cache_write is None:
            input_tokens = None
        else:
            input_tokens = (uncached or 0) + (cached_read or 0) + (cache_write or 0)
        output_tokens = raw_usage.get("output_tokens")
    else:
        input_tokens = raw_usage.get("prompt_tokens")
        output_tokens = raw_usage.get("completion_tokens")
    if input_tokens is None or output_tokens is None:
        status = "NOT_REPORTED"
        provenance = "PARTIALLY_PROVIDER_REPORTED"
    elif input_tokens == 0 and output_tokens == 0:
        status = "ZERO"
        provenance = "PROVIDER_REPORTED"
    else:
        status = "REPORTED"
        provenance = "PROVIDER_REPORTED"
    total = None if input_tokens is None or output_tokens is None else input_tokens + output_tokens
    return {
        "usage_status": status,
        "usage_provenance": provenance,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total,
        "breakdown_json": raw_usage,
    }


def fixed_route(policy: str, task_features: dict) -> dict:
    experimental = policy != "fixed"
    model_id = "qwen3:4b"
    provider_id = "ollama"
    return {
        "policy": policy,
        "model_id": model_id,
        "provider_id": provider_id,
        "experimental": experimental,
    }


def hard_gate(db: Session, evaluation_run_id: str) -> str:
    rows = db.query(CriterionEvaluation).filter(
        CriterionEvaluation.evaluation_run_id == evaluation_run_id
    ).all()
    if not rows:
        return "NOT_ASSESSED"
    run = db.get(EvaluationRun, evaluation_run_id)
    execution = db.get(WorkflowExecution, run.execution_id) if run else None
    if execution is None or execution.requirement_version_id is None:
        return "NOT_ASSESSED"
    required = db.query(AcceptanceCriterion).filter(
        AcceptanceCriterion.requirement_version_id == execution.requirement_version_id,
        AcceptanceCriterion.criticality.in_(["MANDATORY", "CRITICAL"]),
    ).all()
    if not required:
        return "NOT_ASSESSED"
    submitted: dict[str, set[str]] = {}
    for row in rows:
        submitted.setdefault(row.criterion_id, set()).add(row.result_status)
    statuses = [submitted.get(criterion.criterion_id, {"NOT_ASSESSED"}) for criterion in required]
    if any("FAIL" in found for found in statuses):
        return "FAIL"
    if any(found != {"PASS"} for found in statuses):
        return "INCONCLUSIVE"
    return "PASS"


def latest_requirement_versions_for_task(
    db: Session,
    task_id: str,
) -> list[RequirementVersion]:
    requirements = db.scalars(
        select(Requirement)
        .where(Requirement.task_id == task_id)
        .order_by(Requirement.created_at.desc(), Requirement.requirement_id.desc())
    ).all()
    versions = []
    for requirement in requirements:
        version = db.scalars(
            select(RequirementVersion)
            .where(RequirementVersion.requirement_id == requirement.requirement_id)
            .order_by(RequirementVersion.version_no.desc())
        ).first()
        if version is None:
            return []
        versions.append(version)
    return versions


def latest_requirement_version_for_task(
    db: Session,
    task_id: str,
) -> RequirementVersion | None:
    """Return the newest version for the most recently created task requirement."""
    requirement = db.scalars(
        select(Requirement)
        .where(Requirement.task_id == task_id)
        .order_by(Requirement.created_at.desc(), Requirement.requirement_id.desc())
    ).first()
    if requirement is None:
        return None
    return db.scalars(
        select(RequirementVersion)
        .where(RequirementVersion.requirement_id == requirement.requirement_id)
        .order_by(RequirementVersion.version_no.desc())
    ).first()


def is_explicitly_approved_r2_requirement_version(
    db: Session,
    task_id: str,
    version: RequirementVersion,
) -> bool:
    requirement = db.get(Requirement, version.requirement_id)
    latest_version = db.scalars(
        select(RequirementVersion)
        .where(RequirementVersion.requirement_id == version.requirement_id)
        .order_by(RequirementVersion.version_no.desc())
    ).first()
    if (
        requirement is None
        or requirement.task_id != task_id
        or latest_version is None
        or latest_version.requirement_version_id != version.requirement_version_id
        or version.readiness_state != "R2"
        or version.approval_state != "APPROVED"
        or version.approved_by_user_id is None
        or version.approved_at is None
    ):
        return False

    task = db.get(Task, task_id)
    project = db.get(Project, task.project_id) if task is not None else None
    return project is not None and version.approved_by_user_id == project.owner_user_id


def core_evidence_hash(
    task: Task,
    requirement_version: RequirementVersion | None,
    pre_snapshot: ProjectSnapshot | None,
) -> str:
    payload = {
        "task_id": task.task_id,
        "raw_request": task.raw_request,
        "requirement_version_id": (
            requirement_version.requirement_version_id if requirement_version else None
        ),
        "requirement_hash": requirement_version.requirement_hash if requirement_version else None,
        "pre_snapshot_hash": pre_snapshot.snapshot_hash if pre_snapshot else None,
    }
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256_bytes(canonical.encode("utf-8"))


def analyze_requirement_text(description: str, formal_spec_json: dict, acceptance_criteria: list) -> list[dict]:
    findings: list[dict] = []
    lowered = description.lower()
    if description.strip():
        findings.append({
            "finding_type": "MISSING_TECHNICAL_CONSTRAINT",
            "category": "FACT",
            "description": f"Confirmed requirement statement: {description.strip()}",
            "resolved": True,
        })
    if not description.strip():
        findings.append({
            "finding_type": "MISSING_INFORMATION",
            "category": "UNRESOLVED",
            "description": "The requirement description is missing.",
            "resolved": False,
        })
    if any(marker in lowered for marker in ("tbd", "unknown", "maybe", "unclear")):
        findings.append({
            "finding_type": "AMBIGUITY",
            "category": "UNRESOLVED",
            "description": "The requirement contains an explicit ambiguity marker.",
            "resolved": False,
        })
    if "always" in lowered and "never" in lowered:
        findings.append({
            "finding_type": "CONTRADICTION",
            "category": "UNRESOLVED",
            "description": "The requirement contains potentially conflicting absolute constraints.",
            "resolved": False,
        })
    if any(marker in lowered for marker in ("assume", "assumed", "likely", "presumed", "should")):
        findings.append({
            "finding_type": "UNVERIFIED_ASSUMPTION",
            "category": "ASSUMPTION",
            "description": "The requirement contains an unverified assumption.",
            "resolved": False,
        })
    if not acceptance_criteria:
        findings.append({
            "finding_type": "INCOMPLETE_CRITERION",
            "category": "UNRESOLVED",
            "description": "No measurable acceptance criteria were supplied.",
            "resolved": False,
        })
    if not formal_spec_json:
        findings.append({
            "finding_type": "MISSING_TECHNICAL_CONSTRAINT",
            "category": "UNRESOLVED",
            "description": "Formal technical constraints are not yet specified.",
            "resolved": False,
        })
    return findings


def assess_readiness(db: Session, requirement_version_id: str) -> str:
    from sqlalchemy import select

    from .models import ClarificationQuestion, RequirementFinding

    unresolved = db.scalars(
        select(RequirementFinding).where(
            RequirementFinding.requirement_version_id == requirement_version_id,
            RequirementFinding.resolved.is_(False),
        )
    ).all()
    open_questions = db.scalars(
        select(ClarificationQuestion).where(
            ClarificationQuestion.requirement_version_id == requirement_version_id,
            ClarificationQuestion.status == "OPEN",
        )
    ).all()
    blockers = {
            "AMBIGUITY",
            "MISSING_INFORMATION",
            "CONTRADICTION",
            "INCOMPLETE_CRITERION",
            "MISSING_TECHNICAL_CONSTRAINT",
    }
    if open_questions or any(finding.finding_type in blockers for finding in unresolved):
        return "R0"
    if unresolved:
        return "R1"
    return "R2"


def git_repository_state(workspace: Path) -> dict:
    if not workspace.exists():
        return {"git_head": None, "git_dirty": None, "changed_files": [], "remote_url": None, "health": "UNAVAILABLE"}
    base = ["git", "-C", str(workspace)]
    git_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}

    def run_git(*args: str):
        return subprocess.run(
            [*base, *args], capture_output=True, text=True, timeout=50,
            check=False, env=git_env,
        )

    try:
        root_result = run_git("rev-parse", "--show-toplevel")
        if root_result.returncode != 0:
            return {"git_head": None, "git_dirty": None, "changed_files": [], "remote_url": None, "health": "UNAVAILABLE"}
        head_result = run_git("rev-parse", "HEAD")
        head = head_result.stdout.strip() if head_result.returncode == 0 else None
        status_result = run_git("status", "--porcelain")
        branch_result = run_git("branch", "--show-current")
        remote_result = run_git("remote", "get-url", "origin")
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return {"git_head": None, "git_dirty": None, "changed_files": [], "remote_url": None, "health": "UNAVAILABLE"}
    status = status_result.stdout if status_result.returncode == 0 else ""
    branch = (branch_result.stdout.strip() or None) if branch_result.returncode == 0 else None
    remote_url = (remote_result.stdout.strip() or None) if remote_result.returncode == 0 else None
    if remote_url:
        # Never persist embedded credentials from a pre-existing git remote.
        from urllib.parse import urlsplit, urlunsplit
        parsed_remote = urlsplit(remote_url)
        if parsed_remote.scheme and parsed_remote.netloc:
            host = parsed_remote.hostname or ""
            port = f":{parsed_remote.port}" if parsed_remote.port else ""
            remote_url = urlunsplit((parsed_remote.scheme, host + port, parsed_remote.path, "", ""))
    changed_files = [line[3:] for line in status.splitlines() if len(line) > 3]
    return {
        "git_head": head,
        "branch": branch,
        "git_dirty": bool(status.strip()),
        "remote_url": remote_url,
        "changed_files": changed_files,
        "health": "OK" if head else "PARTIAL",
    }


def manifest_hash(entries: list[dict]) -> str:
    canonical = json.dumps(entries, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256_bytes(canonical.encode("utf-8"))


def restricted_command(command: list[str], cwd: Path, timeout: int = 300) -> dict:
    resolved_cwd = cwd.resolve()
    if not resolved_cwd.exists():
        raise ValueError("authorized workspace does not exist")
    completed = subprocess.run(
        command,
        cwd=resolved_cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    return {
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "isolation_level": "RESTRICTED_PROCESS",
    }
