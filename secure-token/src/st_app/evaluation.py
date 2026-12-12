"""Backend-owned task evaluation.

Deterministic evidence decides measurable outcomes, the model only advises, and
``hard_gate`` makes the final determination.

Checks are declared per criterion in the approved requirement, so approving the
requirement also approves how it will be verified::

    formal_spec_json = {"evaluation_checks": {"AC-01": [
        {"type": "command", "tool_name": "run_tests", "arguments": {"arguments": ["-q"]}},
        {"type": "file_exists", "path": "src/app.py"},
    ]}}
"""

import asyncio
import json
import re
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import (
    AcceptanceCriterion,
    ChangeManifest,
    ChangeManifestEntry,
    CriterionEvaluation,
    EvaluationRun,
    ExecutionEvent,
    ProjectSnapshot,
    RequirementVersion,
    Task,
    ToolMutation,
    ToolOperationAudit,
    WorkflowExecution,
)
from .services import SECRET_PATTERN, hard_gate

EVALUATOR_VERSION = "st-eval-1"
CHECKS_KEY = "evaluation_checks"
REQUIRED_CRITICALITIES = {"MANDATORY", "CRITICAL"}
OUTPUT_SUMMARY_CHARS = 3000
MAX_MODEL_MANIFEST_ENTRIES = 300
# Tool caches written by test and lint runs are not changes to the product.
GENERATED_PARTS = {".pytest_cache", ".ruff_cache", ".mypy_cache", ".coverage", "__pycache__"}
INCOMPLETE_CLASSIFICATIONS = {"SCAN_LIMIT", "UNREADABLE"}
# The command could not be started inside the sandbox, so it proves nothing about the code.
LAUNCH_FAILURE_EXIT_CODES = {125, 126, 127}
PYTEST_NO_TESTS_EXIT_CODE = 5
FAILING_SUMMARY = re.compile(r"(?m)^[=\s]*(?:.*\b)?[1-9]\d* (?:failed|errors?)\b.*\bin [\d.]+s")
TOKEN_PATTERN = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{16,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)

Status = Literal["PASS", "FAIL", "CONFLICTING", "INCONCLUSIVE", "NOT_ASSESSED"]


class CommandCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["command"]
    tool_name: Literal["run_tests", "run_command"] = "run_tests"
    arguments: dict[str, Any] = Field(default_factory=dict)


class FileCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["file_exists", "file_changed", "file_unchanged"]
    path: str = Field(min_length=1)


Check = Annotated[CommandCheck | FileCheck, Field(discriminator="type")]
CHECKS_ADAPTER = TypeAdapter(dict[str, list[Check]])


class ModelResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    criterion_code: str = Field(min_length=1)
    status: Status
    reason: str = Field(min_length=10)
    evidence_paths: list[str]


class ModelResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    results: list[ModelResult]


def parse_checks(formal_spec: dict | None) -> dict[str, list]:
    """Return declared checks by criterion code. Raises ``ValueError`` if malformed."""
    declared = (formal_spec or {}).get(CHECKS_KEY)
    if declared is None:
        return {}
    return CHECKS_ADAPTER.validate_python(declared)


def redact(text: str | None) -> str:
    lines = []
    for line in (text or "").splitlines():
        if SECRET_PATTERN.search(line) or TOKEN_PATTERN.search(line):
            lines.append("[REDACTED]")
        else:
            lines.append(line)
    return "\n".join(lines)


def summarize_output(text: str | None) -> str:
    return redact(text)[-OUTPUT_SUMMARY_CHARS:]


def validate_model_response(raw: Any, criterion_codes: list[str]) -> dict[str, ModelResult]:
    """Accept the whole response or none of it. Raises ``ValueError`` if unusable."""
    if not isinstance(raw, dict):
        raise ValueError("model response is not an object")
    body = {key: value for key, value in raw.items() if key not in {"model", "usage"}}
    try:
        parsed = ModelResponse.model_validate(body)
    except ValidationError as exc:
        raise ValueError(f"model response does not match the schema: {exc.error_count()} error(s)") from exc
    codes = [item.criterion_code for item in parsed.results]
    if len(codes) != len(set(codes)):
        raise ValueError("model response repeats a criterion")
    if set(codes) != set(criterion_codes):
        raise ValueError("model response omits or invents a criterion")
    return {item.criterion_code: item for item in parsed.results}


def _command_hash(check: CommandCheck) -> str:
    from .tools import tool_input_hash

    return tool_input_hash(check.tool_name, check.arguments)


def _assess_command(check: CommandCheck, evidence: dict) -> dict:
    expected = _command_hash(check)
    matches = [op for op in evidence["operations"] if op["input_hash"] == expected]
    outcome = {"check": check.model_dump(), "operation_id": None, "exit_code": None}
    if not matches:
        return outcome | {"status": "NOT_ASSESSED", "reason": "The approved command was not run."}
    latest = matches[-1]
    outcome |= {key: latest[key] for key in ("operation_id", "exit_code", "isolation_level", "output_hash")}
    exit_code = latest["exit_code"]

    def result(status: str, reason: str) -> dict:
        return outcome | {"status": status, "reason": reason}

    if exit_code is None:
        return result("INCONCLUSIVE", "The command did not finish (timeout, sandbox or validation error).")
    if exit_code in LAUNCH_FAILURE_EXIT_CODES or (exit_code != 0 and "No module named" in latest["stderr"]):
        return result("INCONCLUSIVE", "The command could not be started in the execution environment.")
    if check.tool_name == "run_tests" and exit_code == PYTEST_NO_TESTS_EXIT_CODE:
        return result("INCONCLUSIVE", "No tests were collected.")
    if any(changed > latest["created_at"] for changed in evidence["mutation_times"]):
        return result("INCONCLUSIVE", "Files were changed after this command ran.")
    if evidence["untracked_changes"]:
        return result("INCONCLUSIVE", "Files changed outside recorded tools, so the result may be stale.")
    if exit_code != 0:
        return result("FAIL", f"The approved command exited with {exit_code}.")
    if FAILING_SUMMARY.search(latest["stdout"]):
        return result("CONFLICTING", "The command exited 0 but its output reports failures.")
    if evidence["incomplete_snapshot"]:
        return result("INCONCLUSIVE", "The repository snapshot is incomplete.")
    return result("PASS", "The approved command exited with 0.")


def _assess_file(check: FileCheck, evidence: dict) -> dict:
    path = PurePosixPath(check.path.replace("\\", "/")).as_posix()
    change = evidence["changes"].get(path)

    def result(status: str, reason: str) -> dict:
        return {"check": check.model_dump(), "status": status, "reason": reason, "path": path}

    if evidence["incomplete_snapshot"]:
        return result("INCONCLUSIVE", "The repository snapshot is incomplete.")
    if check.type == "file_exists":
        if change is not None and change != "DELETED":
            return result("PASS", "The file is present after execution.")
        return result("FAIL", "The file is not present after execution.")
    if change is None:
        return result("INCONCLUSIVE", "The file is in neither snapshot.")
    changed = change != "UNCHANGED"
    if changed == (check.type == "file_changed"):
        return result("PASS", f"The file is {change}.")
    return result("FAIL", f"The file is {change}.")


def _assess_checks(checks: list, evidence: dict) -> list[dict]:
    return [
        _assess_command(check, evidence) if isinstance(check, CommandCheck) else _assess_file(check, evidence)
        for check in checks
    ]


def combine_checks(statuses: list[str]) -> str:
    for status in ("FAIL", "CONFLICTING", "INCONCLUSIVE"):
        if status in statuses:
            return status
    if not statuses or all(status == "NOT_ASSESSED" for status in statuses):
        return "NOT_ASSESSED"
    return "INCONCLUSIVE" if "NOT_ASSESSED" in statuses else "PASS"


def merge(deterministic: list[dict], advisory: dict | None, model_error: str | None) -> tuple[str, str]:
    """Combine evidence conservatively. The model can never produce a PASS."""
    if deterministic:
        status = combine_checks([item["status"] for item in deterministic])
        reason = " ".join(item["reason"] for item in deterministic)
        if advisory and advisory["status"] not in {status, "NOT_ASSESSED", "INCONCLUSIVE"}:
            reason += f" The model disagreed ({advisory['status']}); executable evidence takes precedence."
        return status, reason
    if model_error:
        return "INCONCLUSIVE", "No executable check is declared and the model evaluator failed."
    if advisory is None:
        return "NOT_ASSESSED", "No executable check is declared and no advisory result exists."
    if advisory["status"] in {"CONFLICTING", "NOT_ASSESSED"}:
        return advisory["status"], f"Advisory only: {advisory['reason']}"
    return "INCONCLUSIVE", f"Advisory only ({advisory['status']}); no executable check is declared."


def find_post_snapshot(db: Session, execution: WorkflowExecution) -> ProjectSnapshot | None:
    if execution.pre_snapshot_id is None:
        return None
    return db.scalars(select(ProjectSnapshot).where(
        ProjectSnapshot.task_id == execution.task_id,
        ProjectSnapshot.snapshot_kind == "POST",
        ProjectSnapshot.parent_snapshot_id == execution.pre_snapshot_id,
    ).order_by(ProjectSnapshot.captured_at.desc())).first()


def collect_evidence(db: Session, execution: WorkflowExecution, post: ProjectSnapshot) -> dict:
    pre = db.get_one(ProjectSnapshot, execution.pre_snapshot_id)
    manifest = db.scalars(select(ChangeManifest).where(ChangeManifest.after_snapshot_id == post.project_snapshot_id)).first()
    entries = db.scalars(select(ChangeManifestEntry).where(
        ChangeManifestEntry.manifest_id == manifest.manifest_id
    ).order_by(ChangeManifestEntry.file_path)).all() if manifest else []
    # Records without an execution ID belong to this execution until the next one starts.
    next_start = db.scalar(select(WorkflowExecution.started_at).where(
        WorkflowExecution.task_id == execution.task_id,
        WorkflowExecution.started_at > execution.started_at,
    ).order_by(WorkflowExecution.started_at.asc()))

    def belongs(row, recorded_at: datetime) -> bool:
        if row.execution_id is not None:
            return row.execution_id == execution.execution_id
        return recorded_at >= execution.started_at and (next_start is None or recorded_at < next_start)

    operations = [
        {"operation_id": row.operation_id, "tool_name": row.tool_name, "status": row.status,
         "exit_code": row.exit_code, "isolation_level": row.isolation_level,
         "input_hash": row.input_hash, "output_hash": row.output_hash,
         "stdout": summarize_output(row.stdout), "stderr": summarize_output(row.stderr),
         "created_at": row.created_at}
        for row in db.scalars(select(ToolOperationAudit).where(
            ToolOperationAudit.task_id == execution.task_id,
            ToolOperationAudit.created_at <= post.captured_at,
        ).order_by(ToolOperationAudit.created_at.asc()))
        if belongs(row, row.created_at)
    ]
    mutations = [
        row for row in db.scalars(select(ToolMutation).where(
            ToolMutation.task_id == execution.task_id
        ).order_by(ToolMutation.recorded_at.asc()))
        if belongs(row, row.recorded_at)
    ]
    recorded_hashes = {row.file_path: row.after_sha256 for row in mutations}
    untracked = [
        entry.file_path for entry in entries
        if entry.change_type != "UNCHANGED"
        and not GENERATED_PARTS.intersection(PurePosixPath(entry.file_path).parts)
        and (entry.file_path not in recorded_hashes or recorded_hashes[entry.file_path] != entry.after_sha256)
    ]
    incomplete = any(
        item.get("classification") in INCOMPLETE_CLASSIFICATIONS
        for snapshot in (pre, post) for item in snapshot.manifest_json.get("items", [])
    )
    return {
        "pre_snapshot_id": pre.project_snapshot_id,
        "post_snapshot_id": post.project_snapshot_id,
        "manifest_id": manifest.manifest_id if manifest else None,
        "manifest_hash": manifest.manifest_hash if manifest else None,
        "changes": {entry.file_path: entry.change_type for entry in entries},
        "entries": [{"file_path": e.file_path, "change_type": e.change_type,
                     "before_sha256": e.before_sha256, "after_sha256": e.after_sha256} for e in entries],
        "operations": operations,
        "mutations": [{"tool_name": m.tool_name, "file_path": m.file_path, "change_type": m.change_type,
                       "after_sha256": m.after_sha256} for m in mutations],
        "mutation_times": [m.recorded_at for m in mutations],
        "untracked_changes": untracked,
        "incomplete_snapshot": incomplete or manifest is None,
        "redacted_files": [item["path"] for item in post.manifest_json.get("items", []) if item.get("redacted")],
    }


def _model_input(version: RequirementVersion, criteria: list, evidence: dict) -> tuple[dict, dict, list]:
    requirement = {
        "description": redact(version.description),
        "criteria": [{"criterion_code": c.criterion_code, "description": redact(c.description),
                      "criticality": c.criticality} for c in criteria],
    }
    changed = [e for e in evidence["entries"] if e["change_type"] != "UNCHANGED"]
    missing = [] if evidence["operations"] else ["No tool operation was recorded."]
    if len(changed) > MAX_MODEL_MANIFEST_ENTRIES:
        missing.append("The change manifest was truncated.")
    manifest = {"entries": changed[:MAX_MODEL_MANIFEST_ENTRIES], "missing_evidence": missing,
                "incomplete_snapshot": evidence["incomplete_snapshot"]}
    tools = [{"evidence_id": f"tool:{op['operation_id']}", "tool_name": op["tool_name"], "status": op["status"],
              "exit_code": op["exit_code"], "stdout": op["stdout"], "stderr": op["stderr"]}
             for op in evidence["operations"][-20:]]
    return requirement, manifest, tools


def _run_model(model_evaluator, version, criteria, evidence) -> tuple[dict, dict]:
    """Return (results by code, provenance). Failures are recorded, never converted to success."""
    provenance = {"status": "OK", "model": None, "usage": None, "error": None}
    try:
        raw = asyncio.run(model_evaluator(*_model_input(version, criteria, evidence)))
        provenance["model"] = raw.get("model") if isinstance(raw, dict) else None
        provenance["usage"] = raw.get("usage") if isinstance(raw, dict) else None
        return validate_model_response(raw, [c.criterion_code for c in criteria]), provenance
    except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
        reason = str(exc) or type(exc).__name__
        provenance |= {"status": "FAILED", "error": redact(reason)[:500]}
        return {}, provenance


def evaluate_execution(
    db: Session,
    execution: WorkflowExecution,
    *,
    model_evaluator=None,
    submitted: dict[str, str] | None = None,
) -> dict:
    """Evaluate one execution and store a new, immutable evaluation run. The caller commits.

    ``submitted`` holds caller-claimed statuses by criterion ID. They are untrusted: they can
    lower a result but can never turn it into a PASS.
    """
    submitted = submitted or {}
    version = db.get(RequirementVersion, execution.requirement_version_id) if execution.requirement_version_id else None
    if version is None or version.approval_state != "APPROVED" or version.readiness_state != "R2":
        return {"status": "NOT_ASSESSED", "reason": "The execution has no approved R2 requirement.", "criteria": []}
    criteria = db.scalars(select(AcceptanceCriterion).where(
        AcceptanceCriterion.requirement_version_id == version.requirement_version_id
    ).order_by(AcceptanceCriterion.criterion_code)).all()
    post = find_post_snapshot(db, execution)
    evidence = collect_evidence(db, execution, post) if post else None
    try:
        checks = parse_checks(version.formal_spec_json)
        check_error = None
    except ValueError:
        checks, check_error = {}, "The declared evaluation checks are malformed."

    advisory: dict[str, ModelResult] = {}
    model: dict = {"status": "NOT_REQUESTED", "model": None, "usage": None, "error": None}
    if model_evaluator and evidence and criteria:
        advisory, model = _run_model(model_evaluator, version, criteria, evidence)

    allowed_paths = set()
    if evidence:
        allowed_paths = set(evidence["changes"]) | {m["file_path"] for m in evidence["mutations"]}
        allowed_paths |= {f"tool:{op['operation_id']}" for op in evidence["operations"]}

    run = EvaluationRun(execution_id=execution.execution_id, status="RUNNING")
    db.add(run)
    db.flush()
    evaluated_at = datetime.now(UTC).isoformat()
    # With nothing submitted and nothing observed there is no basis for rows at all.
    has_basis = bool(submitted) or evidence is not None
    results = []
    for criterion in criteria:
        claimed = submitted.get(criterion.criterion_id)
        if not has_basis:
            continue
        deterministic = _assess_checks(checks.get(criterion.criterion_code, []), evidence) if evidence else []
        opinion = None
        invalid_paths: list[str] = []
        item = advisory.get(criterion.criterion_code)
        if item:
            valid = [path for path in item.evidence_paths if path in allowed_paths]
            invalid_paths = [path for path in item.evidence_paths if path not in allowed_paths]
            opinion = {"status": item.status, "reason": redact(item.reason), "evidence_paths": valid}
            if invalid_paths and not valid:
                opinion |= {"status": "INCONCLUSIVE", "reason": "The model relied only on unknown evidence."}
        status, reason = merge(deterministic, opinion, model["error"])
        if check_error:
            status, reason = "INCONCLUSIVE", check_error
        if claimed:
            if claimed == "FAIL":
                status, reason = "FAIL", "A failure was reported manually."
            elif claimed == "CONFLICTING" and status == "PASS":
                status, reason = "CONFLICTING", "A manual report contradicts the executable evidence."
            elif not deterministic:
                status = "NOT_ASSESSED" if claimed == "NOT_ASSESSED" else "INCONCLUSIVE"
                reason = f"A manual {claimed} is unverified without executable evidence."
        missing = [] if deterministic else ["No executable check is declared for this criterion."]
        if evidence is None:
            missing.append("No post-execution snapshot exists.")
        detail = {
            "source": "client_submitted" if claimed else "backend_evaluation",
            "claimed_status": claimed,
            "criterion_code": criterion.criterion_code,
            "criterion_description": criterion.description,
            "criticality": criterion.criticality,
            "reason": reason,
            "deterministic": deterministic,
            "advisory": opinion,
            "evidence_paths": opinion["evidence_paths"] if opinion else [],
            "invalid_evidence_paths": invalid_paths,
            "missing_evidence": missing,
            "model": model["model"],
        }
        db.add(CriterionEvaluation(
            evaluation_run_id=run.evaluation_run_id, criterion_id=criterion.criterion_id,
            result_status=status, evidence_json=detail,
        ))
        results.append({"criterion_id": criterion.criterion_id, "result_status": status, **detail})
    db.flush()
    required = [c for c in criteria if c.criticality in REQUIRED_CRITICALITIES]
    run.status = hard_gate(db, run.evaluation_run_id)
    audit = {
        "evaluation_run_id": run.evaluation_run_id,
        "evaluator_version": EVALUATOR_VERSION,
        "evaluated_at": evaluated_at,
        "task_id": execution.task_id,
        "requirement_version_id": version.requirement_version_id,
        "status": run.status,
        "required_criteria": len(required),
        "model": model,
        "snapshot": None,
    }
    if evidence:
        audit["snapshot"] = {key: evidence[key] for key in (
            "pre_snapshot_id", "post_snapshot_id", "manifest_id", "manifest_hash",
            "incomplete_snapshot", "untracked_changes", "redacted_files", "mutations")}
        audit["tool_operations"] = [
            {key: value for key, value in op.items() if key != "created_at"} for op in evidence["operations"]
        ]
    db.add(ExecutionEvent(
        execution_id=execution.execution_id, event_type="EVALUATION_COMPLETED",
        payload_json=json.loads(json.dumps(audit, default=str)),
    ))
    task = db.get_one(Task, execution.task_id)
    if task.final_outcome is not None:
        task.final_outcome = run.status
    execution.state = "EVALUATED"
    execution.completed_at = datetime.now(UTC)
    db.flush()
    return {
        "evaluation_run_id": run.evaluation_run_id, "status": run.status,
        "model": model["model"], "error": model["error"], "criteria": results,
    }
