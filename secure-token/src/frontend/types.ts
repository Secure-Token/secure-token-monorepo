export type Project = {
  project_id: string;
  owner_user_id: string;
  name: string;
  repository_path: string;
  is_authorized: boolean;
  created_at: string;
};

export type Task = {
  task_id: string;
  project_id: string;
  user_id: string;
  raw_request: string;
  state: string;
  final_outcome: string | null;
  correction_budget_total: number;
  correction_budget_used: number;
  max_task_tokens: number;
  created_at: string;
};

export type RequirementVersion = {
  requirement_version_id: string;
  requirement_id: string;
  version_no: number;
  readiness_state: "R0" | "R1" | "R2" | string;
  approval_state: "PENDING" | "APPROVED" | "REJECTED" | string;
  description: string;
  formal_spec_json: Record<string, unknown>;
  assumptions_json: string[];
  requirement_hash: string;
  supersedes_version_id: string | null;
  approved_at: string | null;
  approved_by_user_id: string | null;
};

/** Executables accepted by the `run_tests` tool (RunTestsArgs in src/st_app/tools.py). */
export type RunTestsExecutable = "python" | "python.exe" | "pytest" | "npm";
/** Executables accepted by the `run_command` tool allowlist. */
export type RunCommandExecutable = "python" | "python.exe" | "pytest" | "ruff" | "git" | "npm" | "node";

export type CommandCheckArguments = {
  executable?: string;
  arguments?: string[];
  working_directory?: string;
  timeout_seconds?: number;
};

export type CommandEvaluationCheck = {
  type: "command";
  tool_name: "run_tests" | "run_command";
  arguments: CommandCheckArguments;
};

export type FileEvaluationCheck = {
  type: "file_exists" | "file_changed" | "file_unchanged";
  path: string;
};

/** A declared verification for one acceptance criterion (discriminated on `type`). */
export type EvaluationCheck = CommandEvaluationCheck | FileEvaluationCheck;

/** `formal_spec_json.evaluation_checks`: criterion code (e.g. "AC-01") to its checks. */
export type EvaluationChecks = Record<string, EvaluationCheck[]>;

export type RequirementFinding = {
  finding_id: string;
  requirement_version_id: string;
  finding_type: string;
  category: "FACT" | "ASSUMPTION" | "UNRESOLVED" | string;
  description: string;
  resolved: boolean;
};

export type ClarificationQuestion = {
  question_id: string;
  requirement_version_id: string;
  finding_id: string | null;
  question: string;
  status: "OPEN" | "ANSWERED" | "CLOSED" | string;
};

export type ProjectSnapshot = {
  project_snapshot_id: string;
  task_id: string;
  parent_snapshot_id: string | null;
  snapshot_kind: "PRE" | "POST" | string;
  snapshot_hash: string;
  git_head: string | null;
  git_dirty: boolean | null;
  captured_at: string;
};

export type ContextReconstruction = {
  approved_requirement: RequirementVersion | null;
  snapshots: ProjectSnapshot[];
  historical_memory: Array<{
    memory_id: string;
    content: string;
    conflict_status: string;
    conflict_reason: string | null;
    precedence: string;
  }>;
  precedence_rule: string;
};

export type RoutingDecision = {
  policy: string;
  model_id: string;
  provider_id: string;
  experimental: boolean;
};

export type ToolOperation = {
  operation_id: string;
  execution_id: string | null;
  task_id: string;
  tool_name: string;
  status: string;
  isolation_level: string | null;
  exit_code: number | null;
  duration_ms: number;
  created_at: string;
};

export type ToolExecutionResult = {
  operation_id: string;
  tool_name: string;
  status: string;
  output: Record<string, unknown>;
  audit: {
    input_hash: string;
    output_hash: string;
    duration_ms: number;
    isolation_level: string | null;
    exit_code: number | null;
  };
};

export type PostSnapshotResult = {
  manifest_id: string;
  manifest_hash: string;
  before_snapshot_id: string;
  after_snapshot_id: string;
  entries: Array<{
    file_path: string;
    change_type: "ADDED" | "MODIFIED" | "DELETED" | "UNCHANGED" | string;
    before_sha256: string | null;
    after_sha256: string | null;
  }>;
  automatic_evaluation?: { evaluation_run_id?: string; status: string; model?: string; error?: string };
};

export type RequirementsReview = {
  review_id: string;
  task_id: string;
  version_no: number;
  review_json: Record<string, unknown>;
  document_markdown: string;
  document_sha256: string;
  review_sha256: string;
  state: "DRAFT" | "ACCEPTED" | "SUPERSEDED" | string;
  model_id: string;
  accepted_at: string | null;
  created_at?: string;
};

export type ProjectDocument = {
  document_id: string;
  review_id: string;
  document_type: string;
  version_no: number;
  content_markdown: string;
  content_sha256: string;
  state: "DRAFT" | "ACCEPTED" | string;
};

export type ActiveDrawer = "none" | "settings";

export type Policy = {
  policy_name: string;
  version_no: number;
  config_json: Record<string, unknown>;
  is_simulated: boolean;
};

export type ClaimRecord = {
  claim_id: string;
  user_id: string;
  task_id: string;
  policy_id: string;
  reason: string;
  status: string;
  coverage_limit: string;
  deductible: string;
  evidence_hash: string;
  decision_reason: string | null;
  created_at: string;
  latest_evaluation: {
    evaluation_status: string;
    recommendation: string;
    confidence: string | null;
    model: string;
    model_version: string | null;
    created_at: string;
    output_json: Record<string, unknown>;
  } | null;
};

export type InvestigationRecord = {
  investigation_id: string;
  claim_id: string;
  status: string;
  created_at: string;
  findings: Array<Record<string, unknown>>;
};

export type ClaimDetail = {
  claim_id: string;
  user_id: string;
  task_id: string;
  idempotency_key: string;
  evidence_hash: string;
  policy_id: string;
  coverage_limit: number;
  deductible: number;
  reason: string;
  claimant_statement: string;
  response_text: string;
  decision_reason: string | null;
  status: string;
  is_simulated: boolean;
  created_at: string;
};

export type ClaimEvaluation = {
  evaluation_id: string;
  claim_id: string;
  evaluation_status: string;
  provider: string;
  model: string;
  model_version: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  latency_ms: number | null;
  schema_version: string;
  recommendation: string;
  confidence: number | null;
  output_json: Record<string, unknown>;
  error_message: string | null;
  created_at: string;
};

export type ClaimAppeal = {
  appeal_id: string;
  claim_id: string;
  user_id: string;
  idempotency_key: string;
  statement: string;
  evidence_refs: string[];
  status: string;
  decision_reason: string | null;
  decided_at: string | null;
  created_at: string;
};

export type Settlement = {
  claim_id: string;
  status: string;
  amount: number;
  policy_id: string;
  deductible_applied: number;
  coverage_limit: number;
  simulated: boolean;
};

export type PoolSummaryOut = {
  funded: string;
  paid: string;
  available: string;
  payout_count: number;
  claims_count: number;
  pending_review_count: number;
  open_investigations: number;
  pending_appeals: number;
  evaluation_count: number;
  evaluator_tokens: number;
  simulated: boolean;
};

export type WalletOut = {
  user_id: string;
  balance: number;
  simulated: boolean;
  entries: Array<Record<string, unknown>>;
};

export type PoolLedgerEntry = {
  entry_id: string;
  pool_id: string;
  claim_id: string | null;
  entry_type: string;
  amount: number;
  idempotency_key: string;
  occurred_at: string;
  is_simulated: boolean;
};

export type InsuranceSeedOut = {
  user_id: string;
  project_id: string;
  task_id: string;
  requirement_id: string;
  requirement_version_id: string;
  snapshot_id: string;
  evidence_hash: string;
  claim_ready: boolean;
};

export type InsuranceTab = "overview" | "claims" | "investigations" | "appeals" | "settlements";

export type ComposerMode = "task" | "requirement" | "tool";
