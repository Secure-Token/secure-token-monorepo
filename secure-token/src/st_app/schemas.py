from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ProjectCreate(ORMModel):
    owner_user_id: str
    name: str = Field(min_length=1)
    repository_path: str | None = Field(default=None, min_length=1)
    repository_url: str | None = Field(default=None, min_length=1)
    is_authorized: bool = False

    @model_validator(mode="after")
    def require_one_repository_source(self):
        if bool(self.repository_path) == bool(self.repository_url):
            raise ValueError("provide exactly one local repository path or HTTPS repository URL")
        return self


class ProjectOut(ORMModel):
    project_id: str
    owner_user_id: str
    name: str
    repository_path: str
    is_authorized: bool
    created_at: datetime


class TaskCreate(ORMModel):
    project_id: str
    user_id: str
    raw_request: str = Field(min_length=1)
    correction_budget_total: int = Field(default=3, ge=0, le=100)
    max_task_tokens: int = Field(default=100000, ge=1)


class TaskOut(ORMModel):
    task_id: str
    project_id: str
    user_id: str
    raw_request: str
    state: str
    final_outcome: str | None
    correction_budget_total: int
    correction_budget_used: int
    max_task_tokens: int
    created_at: datetime


def _check_criticality(criteria: list[dict[str, str]]) -> list[dict[str, str]]:
    allowed = {"MANDATORY", "CRITICAL", "HIGH", "NORMAL", "OPTIONAL"}
    if any(item.get("criticality", "MANDATORY") not in allowed for item in criteria):
        raise ValueError(f"criticality must be one of {', '.join(sorted(allowed))}")
    return criteria


def _check_evaluation_checks(formal_spec: dict[str, Any]) -> dict[str, Any]:
    from .evaluation import parse_checks
    from .tools import tool_input_hash

    for checks in parse_checks(formal_spec).values():
        for check in checks:
            if check.type == "command":
                tool_input_hash(check.tool_name, check.arguments)
    return formal_spec


class RequirementDraft(ORMModel):
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    readiness_state: Literal["R0", "R1", "R2"] = "R1"
    formal_spec_json: dict[str, Any] = Field(default_factory=dict)
    assumptions_json: list[str] = Field(default_factory=list)
    acceptance_criteria: list[dict[str, str]] = Field(default_factory=list)

    _criticality = field_validator("acceptance_criteria")(_check_criticality)
    _checks = field_validator("formal_spec_json")(_check_evaluation_checks)


class RequirementsReviewRevisionCreate(ORMModel):
    actor_user_id: str = Field(min_length=1)
    review_json: dict[str, Any]
    document_markdown: str = Field(min_length=1, max_length=100000)


class RequirementsAcceptanceRequest(ORMModel):
    accepted_by: str = Field(min_length=1)
    document_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ProjectDocumentsAcceptanceRequest(ORMModel):
    accepted_by: str = Field(min_length=1)
    document_ids: list[str] = Field(min_length=1)


class RequirementVersionOut(ORMModel):
    requirement_version_id: str
    requirement_id: str
    version_no: int
    readiness_state: str
    approval_state: str
    description: str
    formal_spec_json: dict[str, Any]
    assumptions_json: list[str]
    requirement_hash: str
    supersedes_version_id: str | None
    approved_at: datetime | None
    approved_by_user_id: str | None


class ApprovalRequest(ORMModel):
    approved_by: str = Field(min_length=1)


class ContextSnapshotOut(ORMModel):
    context_snapshot_id: str
    project_id: str
    root_hash: str
    git_head: str | None
    captured_at: datetime


class RoutingRequest(ORMModel):
    execution_class: Literal["CENTRAL", "LOCAL"] = "CENTRAL"
    task_features: dict[str, Any] = Field(default_factory=dict)
    policy: Literal["fixed", "cost_transfer"] = "fixed"


class RoutingOut(ORMModel):
    policy: str
    model_id: str
    provider_id: str
    experimental: bool


class EvaluationRequest(ORMModel):
    task_id: str
    execution_id: str
    results: dict[str, Literal["PASS", "FAIL", "CONFLICTING", "INCONCLUSIVE", "NOT_ASSESSED"]] = Field(
        default_factory=dict
    )


class ClaimOut(ORMModel):
    claim_id: str
    user_id: str
    task_id: str
    idempotency_key: str
    evidence_hash: str
    policy_id: str
    coverage_limit: Decimal
    deductible: Decimal
    reason: str
    claimant_statement: str
    response_text: str
    decision_reason: str | None
    status: str
    is_simulated: bool
    created_at: datetime


class InsurancePoolSummaryOut(ORMModel):
    funded: Decimal
    paid: Decimal
    available: Decimal
    payout_count: int
    simulated: bool


class ClaimEvaluationOut(ORMModel):
    evaluation_id: str
    claim_id: str
    evaluation_status: str
    provider: str
    model: str
    model_version: str | None
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int | None
    schema_version: str
    recommendation: str
    confidence: Decimal | None
    output_json: dict
    error_message: str | None
    created_at: datetime


class InsuranceDashboardOut(ORMModel):
    funded: Decimal
    paid: Decimal
    available: Decimal
    payout_count: int
    claims_count: int
    pending_review_count: int
    open_investigations: int
    pending_appeals: int
    evaluation_count: int
    evaluator_tokens: int
    simulated: bool


class InvestigationDecision(ORMModel):
    decision: Literal["APPROVE", "REJECT", "KEEP_OPEN", "REQUEST_EVIDENCE", "ESCALATE"]
    reason: str = Field(min_length=1, max_length=3000)
    findings: list[dict[str, Any]] = Field(default_factory=list, max_length=50)

    @field_validator("reason")
    @classmethod
    def reason_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("reason cannot be blank")
        return value


class AppealDecision(ORMModel):
    decision: Literal["APPROVE", "REJECT", "KEEP_OPEN"]
    reason: str = Field(min_length=1, max_length=3000)


class RequirementFindingCreate(ORMModel):
    finding_type: Literal[
        "AMBIGUITY",
        "MISSING_INFORMATION",
        "CONTRADICTION",
        "UNVERIFIED_ASSUMPTION",
        "INCOMPLETE_CRITERION",
        "MISSING_TECHNICAL_CONSTRAINT",
    ]
    category: Literal["FACT", "ASSUMPTION", "UNRESOLVED"]
    description: str = Field(min_length=1)
    source_span: str | None = None
    resolved: bool = False
    evidence_json: dict[str, Any] = Field(default_factory=dict)


class ClarificationQuestionCreate(ORMModel):
    question: str = Field(min_length=1)
    finding_id: str | None = None
    actor_user_id: str


class ClarificationAnswerCreate(ORMModel):
    answer_text: str = Field(min_length=1)
    answered_by: str


class SuccessorVersionCreate(ORMModel):
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    readiness_state: Literal["R0", "R1", "R2"] = "R1"
    formal_spec_json: dict[str, Any] = Field(default_factory=dict)
    assumptions_json: list[str] = Field(default_factory=list)
    acceptance_criteria: list[dict[str, str]] = Field(default_factory=list)
    actor_user_id: str
    reason: str = Field(min_length=1)

    _checks = field_validator("formal_spec_json")(_check_evaluation_checks)
    _criticality = field_validator("acceptance_criteria")(_check_criticality)


class RejectionCreate(ORMModel):
    rejected_by: str
    reason: str = Field(min_length=1)


class ContextClassificationUpdate(ORMModel):
    classification: Literal["CURRENT", "STALE", "MISSING", "CONFLICTING", "UNAVAILABLE", "EXCLUDED"]
    reason: str = Field(min_length=1)
    source_uri: str | None = None
    observed_revision: str | None = None
    redacted: bool = False


class PatchHunk(ORMModel):
    before: str = Field(min_length=1)
    after: str


class ToolExecutionRequest(ORMModel):
    task_id: str
    user_id: str
    execution_id: str | None = None
    tool_name: Literal[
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
    ]
    arguments: dict[str, Any] = Field(default_factory=dict)


# A reevaluated review version always has exactly these acceptance criteria.
REVIEW_CRITERION_CODES = ("AC-01",)


class ReviewReevaluateRequest(ORMModel):
    markdown: str = Field(min_length=1)
    actor_user_id: str
    # None keeps the previous version's checks; {} removes them; otherwise replaces them. Keys are criterion codes
    # of the new version (checked against the regenerated criteria in reevaluate_review).
    evaluation_checks: dict[str, list[dict[str, Any]]] | None = None

    @field_validator("evaluation_checks")
    @classmethod
    def _validate_evaluation_checks(cls, value):
        if value is not None:
            _check_evaluation_checks({"evaluation_checks": value})
        return value


