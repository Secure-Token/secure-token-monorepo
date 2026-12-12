"""Deterministic Pool policy engine — child 16 §B1–§B8 and FINALIZED POLICY v1.0.

Pure functions only: no database, network, clock or model access, so every threshold, rounding
rule and boundary in the specification is testable exactly. No LLM output is an input anywhere
in this module (EXT-POOL-012).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

import jsonschema

PASS, FAIL, UNKNOWN = "PASS", "FAIL", "UNKNOWN"
FORMULA_VERSION = "pool-formula-v1"
SCHEMA_VERSION = "st-evidence-export/1"
SCORE_WEIGHTS = {"I": Decimal("0.30"), "C": Decimal("0.30"), "D": Decimal("0.20"), "U": Decimal("0.20")}
MILLION = Decimal(1_000_000)
DEBIT_QUANTUM = Decimal("0.000001")
SCORE_QUANTUM = Decimal("0.001")

# Policy v1.0 (child 16 "FINALIZED EXTERNAL PROVIDER POLICY — VERSION 1.0"). This is the
# synthetic policy fixture a POLICY_AUTHOR drafts; it is inert until a distinct approver activates it.
COVERED_CATEGORIES = (
    "MODEL_TIMEOUT", "MODEL_RATE_LIMIT", "MODEL_UNAVAILABLE", "OUTPUT_SCHEMA_INVALID", "TOOL_FAILURE",
    "DEPENDENCY_FAILED", "INTERNAL_ERROR", "STORAGE_FAILURE", "SNAPSHOT_FAILURE", "CONTEXT_STALE",
    "BUILD_FAILURE", "TEST_FAILURE",
)
EXCLUDED_CATEGORIES = (
    "USER_CANCELLED", "INVALID_INPUT", "MALICIOUS_INPUT", "POLICY_ABUSE", "REQUIREMENT_AMBIGUOUS",
    "PERMISSION_DENIED", "BUDGET_EXCEEDED", "USER_REPOSITORY_CHANGE", "UNSUPPORTED_ENVIRONMENT",
    "USER_CODE_DEFECT", "EXTERNAL_FAILURE", "NO_CAUSAL_EVIDENCE", "DISSATISFACTION",
)


def default_policy_config(rate_card: dict | None = None) -> dict:
    return {
        "policy_format": "pool-policy/1",
        "covered_categories": list(COVERED_CATEGORIES),
        "excluded_categories": list(EXCLUDED_CATEGORIES),
        "auto_approval_categories": list(COVERED_CATEGORIES),
        "claim_window_hours": 24,
        "appeal_window_hours": 72,
        "score_threshold": "0.800",
        "auto_reserve_ratio": "0.10",
        "credits_per_eligible_token": 1,
        "partial_settlement": False,
        "quorum": {"ordinary": 1, "high_impact": 2, "appeal": 2},
        "max_open_assignments": 10,
        "retention": {"evidence_payload_days": 90, "metadata_days": 365},
        "rate_card": rate_card or {"version": "unset", "currency": None, "rates": []},
        "simulation_only": True,
    }


EXPORT_SCHEMA_V1 = {
    "type": "object",
    "required": ["schema_version", "export_id", "issuer", "audience", "project_ref", "task_ref",
                 "claimant_ref", "issued_at", "expires_at", "nonce", "consent", "task", "requirement",
                 "snapshots", "acceptance", "failure", "model_calls"],
    "properties": {
        "schema_version": {"const": SCHEMA_VERSION},
        "consent": {"type": "object", "required": ["owner_consent_hash", "claimant_consent_hash", "purpose",
                                                   "categories"]},
        "task": {"type": "object", "required": ["terminal_status", "reached_running", "terminal_at"]},
        "requirement": {"type": "object", "required": ["approved", "readiness", "requirement_hash"]},
        "snapshots": {"type": "object", "required": ["pre", "post"]},
        "acceptance": {"type": "array", "items": {"type": "object",
                                                   "required": ["criterion_ref", "criticality", "outcome"]}},
        "failure": {"type": "object", "required": ["category", "attribution_certainty"]},
        # Filed by a project OWNER/ADMIN: their reason, chosen claim type and optional note (signed with the rest).
        "claim_context": {"type": "object", "properties": {
            "claim_type": {"type": "string", "maxLength": 32}, "reason": {"type": "string", "maxLength": 1000},
            "note_to_reviewer": {"type": ["string", "null"], "maxLength": 1000}}},
        "model_calls": {"type": "array", "items": {
            "type": "object",
            "required": ["call_ref", "provider", "model", "execution_class", "started_at", "usage_status",
                         "token_categories", "causally_linked"],
        }},
    },
    # Bounded export: no source, prompts, chain-of-thought, secrets or private memory fields.
    "not": {"anyOf": [{"required": [name]} for name in
                      ("source_code", "prompts", "prompt", "chain_of_thought", "secrets", "private_memory",
                       "raw_prompt", "completion")]},
}


def schema_errors(payload: dict) -> list[str]:
    validator = jsonschema.Draft202012Validator(EXPORT_SCHEMA_V1)
    return sorted(error.message[:200] for error in validator.iter_errors(payload))


# ------------------------------------------------------------------ windows (§B6)
def claim_deadline(task_terminal_at: datetime, policy: dict) -> datetime:
    return task_terminal_at + timedelta(hours=int(policy["claim_window_hours"]))


def appeal_deadline(decision_notified_at: datetime, policy: dict) -> datetime:
    return decision_notified_at + timedelta(hours=int(policy["appeal_window_hours"]))


def within_window(submitted_at: datetime, deadline_at: datetime) -> bool:
    """Accept when submitted_at <= deadline_at (exact boundary accepted)."""
    return submitted_at <= deadline_at


# ------------------------------------------------------------------ calculation (§B3–§B4)
@dataclass
class CalcLine:
    call_ref: str
    provider: str
    model: str
    token_category: str
    tokens: int
    eligible: bool
    exclusion_reason: str | None
    rate_per_million: Decimal | None
    cost: Decimal


@dataclass
class Calculation:
    lines: list[CalcLine]
    eligible_tokens: int
    credit_quantity: int
    raw_debit: Decimal
    reserve_debit: Decimal
    currency: str | None
    rate_card_version: str
    issues: list[str] = field(default_factory=list)  # anything here blocks auto-approval

    @property
    def complete(self) -> bool:
        return not self.issues


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value)


def find_rate(rate_card: dict, provider: str, model: str, category: str, at: datetime) -> dict | None:
    for rate in rate_card.get("rates", []):
        if (rate.get("provider"), rate.get("model"), rate.get("category")) != (provider, model, category):
            continue
        start = _parse_time(rate["effective_from"])
        end = _parse_time(rate["effective_to"]) if rate.get("effective_to") else None
        if start <= at and (end is None or at < end):
            return rate
    return None


def calculate(payload: dict, policy: dict, reserve_currency: str | None,
              excluded_call_refs: frozenset[str] = frozenset()) -> Calculation:
    """eligible_j = billable_central_tokens_j × causal_eligibility_j; local and non-billable are 0."""
    rate_card = policy.get("rate_card") or {}
    currency = rate_card.get("currency")
    lines: list[CalcLine] = []
    issues: list[str] = []
    raw = Decimal(0)
    eligible_total = 0
    if not rate_card.get("rates"):
        issues.append("RATE_CARD_MISSING")
    if currency and reserve_currency and currency != reserve_currency:
        issues.append("CURRENCY_MISMATCH")
    for call in payload.get("model_calls", []):
        call_ref = call["call_ref"]
        started = _parse_time(call["started_at"])
        for category, quantity in sorted((call.get("token_categories") or {}).items()):
            tokens = quantity if isinstance(quantity, int) and quantity >= 0 else None
            reason = None
            rate = None
            if call["execution_class"] != "CENTRAL":
                reason = "LOCAL_EXCLUDED"
            elif call_ref in excluded_call_refs:
                reason = "REVIEWER_EXCLUDED"
            elif not call.get("causally_linked"):
                reason = "NO_CAUSAL_LINK"
            elif call["usage_status"] != "VERIFIED" or tokens is None:
                reason = "USAGE_NOT_VERIFIED"
                issues.append("USAGE_NOT_VERIFIED")
            else:
                rate = find_rate(rate_card, call["provider"], call["model"], category, started)
                if rate is None:
                    reason = "RATE_NOT_FOUND"
                    issues.append("RATE_NOT_FOUND")
                elif not rate.get("billable", False):
                    reason = "NON_BILLABLE_CATEGORY"
                    rate = None
            eligible = reason is None
            rate_value = Decimal(str(rate["rate_per_million"])) if rate else None
            cost = Decimal(0)
            if eligible and tokens is not None and rate_value is not None:
                cost = Decimal(tokens) / MILLION * rate_value
            if eligible and tokens is not None:
                eligible_total += tokens
                raw += cost
            lines.append(CalcLine(call_ref, call["provider"], call["model"], category, tokens or 0, eligible,
                                  reason, rate_value, cost))
    credits = int((Decimal(eligible_total) * Decimal(policy.get("credits_per_eligible_token", 1)))
                  .to_integral_value(rounding=ROUND_FLOOR))
    debit = raw.quantize(DEBIT_QUANTUM, rounding=ROUND_CEILING)  # ceiling to 6 dp: never under-debit
    return Calculation(lines, eligible_total, credits, raw, debit, currency, rate_card.get("version", "unset"),
                       sorted(set(issues)))


# ------------------------------------------------------------------ score (§B2)
@dataclass
class Score:
    integrity: Decimal
    causal: Decimal
    deterministic: Decimal
    usage: Decimal

    @property
    def total(self) -> Decimal:
        return (SCORE_WEIGHTS["I"] * self.integrity + SCORE_WEIGHTS["C"] * self.causal
                + SCORE_WEIGHTS["D"] * self.deterministic + SCORE_WEIGHTS["U"] * self.usage)

    def stored(self) -> dict[str, Decimal]:
        return {name: value.quantize(SCORE_QUANTUM) for name, value in (
            ("I", self.integrity), ("C", self.causal), ("D", self.deterministic), ("U", self.usage),
            ("S", self.total))}


ONE, HALF, ZERO = Decimal(1), Decimal("0.5"), Decimal(0)
OPTIONAL_METADATA = ("model_version", "execution_ref", "usage_payload_hash")


def _central(payload: dict) -> list[dict]:
    return [call for call in payload.get("model_calls", []) if call.get("execution_class") == "CENTRAL"]


def mandatory_failures(payload: dict) -> list[dict]:
    return [ac for ac in payload.get("acceptance", [])
            if ac.get("criticality") in ("MANDATORY", "CRITICAL") and ac.get("outcome") == "FAIL"]


def score(payload: dict, integrity_ok: bool) -> Score:
    # I — integrity subchecks already enforced cryptographically; metadata gaps lower to 0.5.
    if not integrity_ok:
        integrity = ZERO
    elif any(not call.get(name) for call in payload.get("model_calls", []) for name in OPTIONAL_METADATA):
        integrity = HALF
    else:
        integrity = ONE
    # C — causal path from each billable central call to the covered failure event.
    central = _central(payload)
    linked = [c for c in central if c.get("causally_linked") and c.get("linked_failure_event_ref")]
    certainty = payload.get("failure", {}).get("attribution_certainty")
    # C depends on call-level links only (spec: 1.0 all linked, 0.5 some linked, 0 none).
    # Certainty is routed separately: uncertain -> manual review, mixed/contested -> two-person.
    if not central or not linked or certainty in ("UNKNOWN", None):
        causal = ZERO
    elif len(linked) == len(central):
        causal = ONE
    else:
        causal = HALF
    # D — immutable approved requirement, PRE/POST and deterministic failed AC/test agree.
    requirement = payload.get("requirement", {})
    snapshots = payload.get("snapshots", {})
    failures = mandatory_failures(payload)
    contradictory = (payload.get("task", {}).get("terminal_status") == "SUCCEEDED" and bool(failures)) or \
        any(ac.get("outcome") == "CONFLICTING" for ac in payload.get("acceptance", []))
    baseline_ok = requirement.get("approved") is True and requirement.get("readiness") == "R2" \
        and bool(requirement.get("requirement_hash")) and snapshots.get("pre", {}).get("valid") is True
    post_ok = snapshots.get("post", {}).get("present") is True
    with_evidence = [ac for ac in failures if ac.get("evidence_hash")]
    if contradictory or not baseline_ok or not failures:
        deterministic = ZERO
    elif post_ok and len(with_evidence) == len(failures) and not any(
            ac.get("outcome") == "NOT_ASSESSED" and ac.get("criticality") in ("MANDATORY", "CRITICAL")
            for ac in payload.get("acceptance", [])):
        deterministic = ONE
    else:
        deterministic = HALF
    # U — provider usage reconciled for every eligible (linked central) call.
    if not linked:
        usage = ZERO
    elif all(c.get("usage_status") == "VERIFIED" and not c.get("usage_partial_categories") for c in linked):
        usage = ONE
    elif all(c.get("usage_status") == "VERIFIED" for c in linked):
        usage = HALF  # partial categories, quantities unambiguous: manual adjudication only
    else:
        usage = ZERO
    return Score(integrity, causal, deterministic, usage)


# ------------------------------------------------------------------ gates and routing (§B1, §7)
@dataclass
class GateContext:
    integrity: dict[str, str]          # signature/audience/expiry/nonce/revocation/consent/schema
    tenant_match: bool
    claimant_authorized: bool
    submitted_at: datetime
    deadline_at: datetime
    duplicate: bool
    policy_active: bool
    reserve_currency: str | None
    monthly_limit: Decimal | None
    available_reserve: Decimal | None
    state_version_current: bool = True
    suspicion_flag: bool = False
    override_requested: bool = False


@dataclass
class Routing:
    state: str                    # REJECTED | EVIDENCE_ONLY | MANUAL_REVIEW | AUTO_APPROVED
    reason_code: str
    gates: dict[str, str]
    triggers: list[str]
    requires_two_person: bool
    score: Score | None
    calculation: Calculation | None
    reserve_ratio: Decimal | None


def evaluate_gates(payload: dict, ctx: GateContext, policy: dict | None,
                   calc: Calculation | None) -> tuple[dict[str, str], str | None]:
    """Return gate map and, when one exists, the definitive exclusion reason code."""
    gates: dict[str, str] = {}
    for name, state in ctx.integrity.items():
        gates[name] = state
    gates["tenant_match"] = PASS if ctx.tenant_match else FAIL
    gates["claimant_authorized"] = PASS if ctx.claimant_authorized else FAIL
    gates["within_24h"] = PASS if within_window(ctx.submitted_at, ctx.deadline_at) else FAIL
    requirement = payload.get("requirement", {})
    task = payload.get("task", {})
    snapshots = payload.get("snapshots", {})
    failure = payload.get("failure", {})
    exclusion: str | None = None

    if task.get("requirement_modified_after_r2"):
        gates["R2_requirement_hash_valid"] = FAIL
        exclusion = exclusion or "REQUIREMENT_CHANGED_AFTER_R2"
    elif requirement.get("approved") is True and requirement.get("readiness") == "R2" and requirement.get(
            "requirement_hash"):
        gates["R2_requirement_hash_valid"] = PASS
    else:
        gates["R2_requirement_hash_valid"] = UNKNOWN

    pre = snapshots.get("pre", {})
    if pre.get("valid") is True:
        gates["pre_snapshot_valid"] = PASS
    elif pre.get("defect_attribution") in ("USER", "UNAUTHORIZED_ACTOR"):
        gates["pre_snapshot_valid"] = FAIL
        exclusion = exclusion or "PRE_SNAPSHOT_USER_DEFECT"
    else:
        gates["pre_snapshot_valid"] = UNKNOWN
    gates["post_evidence_complete"] = PASS if snapshots.get("post", {}).get("present") is True else UNKNOWN

    category = failure.get("category")
    if task.get("cancelled_by_user") or category == "USER_CANCELLED":
        exclusion = exclusion or "USER_CANCELLED"
    if not task.get("reached_running"):
        exclusion = exclusion or "TASK_NEVER_RAN"
    if policy is not None and category in policy.get("excluded_categories", []):
        exclusion = exclusion or f"EXCLUDED_{category}"
    if task.get("terminal_status") == "SUCCEEDED" and not mandatory_failures(payload):
        exclusion = exclusion or "NO_COVERED_FAILURE"
    if policy is not None and category in policy.get("covered_categories", []) and mandatory_failures(payload):
        gates["covered_failure_present"] = PASS
    elif category is None or category == "UNKNOWN":
        gates["covered_failure_present"] = UNKNOWN
    elif policy is not None and category not in policy.get("covered_categories", []):
        gates["covered_failure_present"] = FAIL
        exclusion = exclusion or "NO_COVERED_FAILURE"
    else:
        gates["covered_failure_present"] = UNKNOWN

    central = _central(payload)
    if not central:
        gates["verified_central_usage_present"] = FAIL
        exclusion = exclusion or "NO_CENTRAL_USAGE"  # local-only usage is never compensable
    elif calc is not None and calc.eligible_tokens > 0 and "USAGE_NOT_VERIFIED" not in calc.issues:
        gates["verified_central_usage_present"] = PASS
    elif all(c.get("usage_status") == "VERIFIED"
             and (c.get("token_categories") or {})
             and all(isinstance(v, int) for v in c["token_categories"].values())  # NULL is never zero
             and sum(c["token_categories"].values()) == 0 for c in central):
        gates["verified_central_usage_present"] = FAIL
        exclusion = exclusion or "NO_BILLABLE_TOKENS"
    else:
        gates["verified_central_usage_present"] = UNKNOWN  # estimated/missing: never zero, never verified
    gates["no_duplicate"] = FAIL if ctx.duplicate else PASS
    if ctx.duplicate:
        exclusion = exclusion or "DUPLICATE_CLAIM"
    gates["no_confirmed_exclusion"] = FAIL if exclusion else PASS
    gates["policy_active"] = PASS if ctx.policy_active else FAIL
    if calc is None:
        gates["rate_card_available"] = UNKNOWN
    else:
        gates["rate_card_available"] = UNKNOWN if {"RATE_CARD_MISSING", "RATE_NOT_FOUND",
                                                   "CURRENCY_MISMATCH"} & set(calc.issues) else PASS
    if calc is None or ctx.available_reserve is None:
        gates["reserve_available"] = UNKNOWN
    else:
        gates["reserve_available"] = PASS if ctx.available_reserve >= calc.reserve_debit else FAIL
    gates["state_version_current"] = PASS if ctx.state_version_current else FAIL
    return gates, exclusion


INTEGRITY_REJECTIONS = {
    "signature_valid": "INVALID_SIGNATURE", "audience_valid": "INVALID_AUDIENCE",
    "export_not_expired": "EXPORT_EXPIRED", "nonce_unused": "NONCE_REPLAY",
    "export_not_revoked": "EXPORT_REVOKED", "consent_valid": "CONSENT_REVOKED", "schema_valid": "SCHEMA_INVALID",
}


def route_claim(payload: dict, ctx: GateContext, policy: dict | None, score_override: Score | None = None,
                excluded_call_refs: frozenset[str] = frozenset()) -> Routing:
    """Child 16 §B1 routing. Score >= 0.800 is necessary, never sufficient."""
    if not ctx.policy_active or policy is None:
        gates, _ = evaluate_gates(payload, ctx, None, None)
        return Routing("EVIDENCE_ONLY", "POLICY_NOT_ACTIVE", gates, [], False, None, None, None)
    calc = calculate(payload, policy, ctx.reserve_currency, excluded_call_refs)
    gates, exclusion = evaluate_gates(payload, ctx, policy, calc)
    integrity_ok = all(gates.get(name) == PASS for name in INTEGRITY_REJECTIONS if name in gates)
    claim_score = score_override or score(payload, integrity_ok)

    for name, code in INTEGRITY_REJECTIONS.items():
        if gates.get(name) == FAIL:
            return Routing("REJECTED", code, gates, [], False, claim_score, None, None)
    if gates["tenant_match"] == FAIL:
        return Routing("REJECTED", "TENANT_MISMATCH", gates, [], False, claim_score, None, None)
    if gates["within_24h"] == FAIL:
        return Routing("REJECTED", "CLAIM_WINDOW_CLOSED", gates, [], False, claim_score, None, None)
    if exclusion:
        return Routing("REJECTED", exclusion, gates, [], False, claim_score, calc, None)

    triggers: list[str] = []
    two_person = False
    limit = ctx.monthly_limit
    ratio: Decimal | None = None
    if limit is None or limit <= 0 or calc.currency is None or calc.currency != ctx.reserve_currency:
        triggers.append("RESERVE_LIMIT_UNUSABLE")
    else:
        ratio = calc.reserve_debit / limit
        if ratio > Decimal(policy["auto_reserve_ratio"]):
            triggers.append("RESERVE_RATIO_ABOVE_THRESHOLD")
            two_person = True
    threshold = Decimal(policy["score_threshold"])
    if claim_score.total < threshold:
        triggers.append("SCORE_BELOW_THRESHOLD")
    unknown = sorted(name for name, state in gates.items() if state != PASS)
    if unknown:
        triggers.append("GATES_NOT_PASSED:" + ",".join(unknown))
    certainty = payload.get("failure", {}).get("attribution_certainty")
    if certainty in ("MIXED", "CONTESTED") or claim_score.causal == HALF:
        triggers.append("MIXED_ATTRIBUTION")
        two_person = True
    elif certainty != "CERTAIN":
        triggers.append("UNCERTAIN_ATTRIBUTION")  # ordinary single-reviewer manual review
    if ctx.suspicion_flag or payload.get("flags", {}).get("duplicate_suspected"):
        triggers.append("SUSPICION_FLAG")
        two_person = True
    if ctx.override_requested:
        triggers.append("OVERRIDE_REQUESTED")
        two_person = True
    if payload.get("failure", {}).get("category") not in policy.get("auto_approval_categories", []):
        triggers.append("CATEGORY_NOT_AUTO_APPROVABLE")
    if calc.issues:
        triggers.append("CALCULATION_INCOMPLETE:" + ",".join(calc.issues))
    if triggers:
        return Routing("MANUAL_REVIEW", "REVIEW_REQUIRED", gates, triggers, two_person, claim_score, calc, ratio)
    return Routing("AUTO_APPROVED", "ALL_GATES_PASSED", gates, [], False, claim_score, calc, ratio)


# Gates a human reviewer may never waive (child 16 §B1).
NON_WAIVABLE_GATES = ("signature_valid", "audience_valid", "export_not_expired", "nonce_unused",
                      "export_not_revoked", "consent_valid", "schema_valid", "tenant_match", "no_duplicate",
                      "verified_central_usage_present")


def approval_blockers(gates: dict[str, str]) -> list[str]:
    return [name for name in NON_WAIVABLE_GATES if name in gates and gates[name] != PASS]


# ------------------------------------------------------------------ quorum (§B8)
@dataclass
class Vote:
    reviewer_id: str
    role: str
    outcome: str


def quorum_requirement(kind: str, requires_two_person: bool) -> tuple[int, bool]:
    """(distinct reviewers, senior required)."""
    # Two roles only: the owner decides claims and appeals alone. Conflicts cannot arise from one vote.
    return 1, False


def evaluate_quorum(votes: list[Vote], needed: int, senior_required: bool) -> tuple[str, str | None]:
    """Return (PENDING | FINAL | CONFLICT, outcome). Conflicts escalate; never a majority guess."""
    distinct = {vote.reviewer_id: vote for vote in votes}
    if len(distinct) < needed:
        return "PENDING", None
    outcomes = {vote.outcome for vote in distinct.values()}
    if len(outcomes) > 1:
        return "CONFLICT", None
    if senior_required and not any(vote.role == "SENIOR_REVIEWER" for vote in distinct.values()):
        return "PENDING", None
    return "FINAL", outcomes.pop()


def pick_reviewer(candidates: list[dict], max_open: int) -> dict | None:
    """Least-loaded eligible reviewer; ties by oldest last_assigned_at, then stable user id."""
    eligible = [c for c in candidates if c["open_assignments"] < max_open]
    if not eligible:
        return None
    floor = datetime.min.replace(tzinfo=None)

    def key(candidate):
        last = candidate.get("last_assigned_at")
        return (candidate["open_assignments"], last.replace(tzinfo=None) if last else floor,
                candidate["reviewer_id"])

    return min(eligible, key=key)


# ------------------------------------------------------------------ outbox retry (§E, FINALIZED v1.0)
RETRY_BASE_SECONDS = 1.0
RETRY_MULTIPLIER = 2.0
RETRY_CAP_SECONDS = 900.0
RETRY_JITTER = 0.20
RETRY_MAX_ATTEMPTS = 12


def is_retryable_status(http_status: int | None) -> bool:
    """Network errors (None), 408, 429 and 5xx retry; any other 4xx is terminal."""
    if http_status is None:
        return True
    if http_status in (408, 429):
        return True
    return http_status >= 500


def retry_delay_seconds(attempt: int, jitter_unit: float, retry_after: float | None = None) -> float:
    """Delay before attempt ``attempt + 1``. ``jitter_unit`` in [0, 1) maps to ±20% (injectable for tests)."""
    if retry_after is not None and retry_after >= 0:
        return min(float(retry_after), RETRY_CAP_SECONDS)
    base = min(RETRY_BASE_SECONDS * RETRY_MULTIPLIER ** max(attempt - 1, 0), RETRY_CAP_SECONDS)
    return min(base * (1 - RETRY_JITTER + 2 * RETRY_JITTER * jitter_unit), RETRY_CAP_SECONDS)
