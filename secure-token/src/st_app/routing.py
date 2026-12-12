"""Model routing v1 (child 08 'Routing policy', child 10 'Routing v1', child 14 §14.5/§14.11).

Order: hard eligibility gates -> lexicographic comparison of eligible candidates:
(quality gate, critical-constraint recall, expected central tokens per accepted task, latency p90,
availability). Weighted scores are recorded only as an experiment; they never rescue a candidate that
fails a gate. No candidate -> MODEL_UNAVAILABLE / HUMAN_REQUIRED; never a silent downgrade.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import model_quota
from .models import utcnow
from .telemetry_models import (
    DATA_CLASSES,
    TASK_CLASSES,
    ModelRegistry,
    RouteDecision,
    RoutingPolicy,
)

POLICY_VERSION = "routing-v1"
DEFAULT_POLICY = {
    "version": POLICY_VERSION,
    "local_allowed_task_classes": ["CLASSIFY", "EXTRACT", "SUMMARIZE"],
    "local_min_relative_pass_rate": 0.95,      # >= 95% of best central mandatory/critical pass rate
    "local_max_semantic_gap": 0.05,             # semantic score within 0.05 of best central
    "high_risk_local_forbidden": True,          # auth/RBAC/security/schema/secret never local-only
    "max_fallbacks_per_stage": 1,
    "fallback_reasons": ["TIMEOUT", "PROVIDER_ERROR", "CAPABILITY_REJECTED"],
    "experimental_weights": {"quality": 0.40, "central_token_efficiency": 0.25, "latency": 0.20,
                             "availability": 0.10, "context_fit": 0.05},
    "weights_status": "PROVISIONAL_NOT_CALIBRATED",
}


class RoutingError(RuntimeError):
    def __init__(self, decision: RouteDecision):
        super().__init__(f"{decision.decision_status}: {decision.rationale}")
        self.decision = decision


@dataclass
class RouteRequest:
    project_id: str
    stage: str
    task_class: str
    risk_class: str = "STANDARD"           # LOW | STANDARD | HIGH
    data_class: str = "PROJECT_SHARED"
    capabilities: list[str] = field(default_factory=list)
    required_context_tokens: int = 0
    max_output_tokens: int = 1024
    task_id: str | None = None
    execution_id: str | None = None
    pinned_model_key: str | None = None    # operator configuration (e.g. QWEN_MODEL); still gated
    # Operator provider order (ST_LLM_PROVIDER + ST_LLM_FALLBACKS): these models are operator-approved even without
    # a benchmark profile, and earlier ones get a small score bonus. The score, not the order, picks the model.
    preferred_model_keys: list[str] = field(default_factory=list)
    excluded_model_keys: list[str] = field(default_factory=list)  # e.g. a model that failed evaluation twice


def canonical_hash(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def ensure_policy(db: Session) -> RoutingPolicy:
    row = db.scalar(select(RoutingPolicy).where(RoutingPolicy.version == POLICY_VERSION))
    if row is None:
        row = RoutingPolicy(version=POLICY_VERSION, config_json=DEFAULT_POLICY, config_hash=canonical_hash(DEFAULT_POLICY))
        db.add(row)
        db.flush()
    return row


def _profile(model: ModelRegistry, task_class: str) -> dict:
    return (model.benchmark_profile or {}).get(task_class) or {}


def _gate(model: ModelRegistry, req: RouteRequest, policy: dict, now: datetime,
          best_central: dict, excluded: set[str]) -> str | None:
    """Return a rejection reason, or None when the candidate passes every hard gate."""
    if model.model_registry_id in excluded:
        return "ALREADY_ATTEMPTED"
    if not model.enabled or model.valid_from > now or (model.valid_to is not None and model.valid_to <= now):
        return "DISABLED_OR_EXPIRED"
    if model.availability_state == "UNAVAILABLE":
        return "UNAVAILABLE"
    if req.pinned_model_key != model.model_key and not model_quota.available(model.model_key):
        return "FREE_TIER_LIMIT_OR_COOLDOWN"  # rate limited (429) or at its roster RPM/RPD; another model serves
    if req.data_class not in (model.data_class_allowlist or []):
        return "DATA_CLASS_NOT_APPROVED"
    missing = set(req.capabilities) - set(model.capabilities or [])
    if missing:
        return "CAPABILITY_MISSING:" + ",".join(sorted(missing))
    if "structured_output" in req.capabilities and not model.structured_output:
        return "STRUCTURED_OUTPUT_UNSUPPORTED"
    if "tool_calls" in req.capabilities and not model.tool_call_support:
        return "TOOL_CALLS_UNSUPPORTED"
    if req.required_context_tokens + req.max_output_tokens > model.context_window:
        return "CONTEXT_WINDOW_EXCEEDED"
    if req.max_output_tokens > model.max_output_tokens:
        return "OUTPUT_CAPACITY_EXCEEDED"
    if model.locality == "LOCAL":
        if req.risk_class == "HIGH" and policy["high_risk_local_forbidden"]:
            return "HIGH_RISK_LOCAL_FORBIDDEN"
        if req.pinned_model_key != model.model_key and model.model_key not in req.preferred_model_keys:
            if req.task_class not in policy["local_allowed_task_classes"]:
                return "LOCAL_TASK_CLASS_NOT_ALLOWED"
            prof = _profile(model, req.task_class)
            if not prof.get("quality_gate_passed"):
                return "LOCAL_NOT_BENCHMARKED"
            if best_central:
                # Rounded: a model exactly at a policy boundary passes (0.93 - 0.88 is 0.05000000000000004 in floats).
                floor = round(policy["local_min_relative_pass_rate"] * best_central["mandatory_pass_rate"], 6)
                if round(prof.get("mandatory_pass_rate", 0), 6) < floor:
                    return "LOCAL_BELOW_RELATIVE_PASS_RATE"
                if round(best_central["semantic_score"] - prof.get("semantic_score", 0), 6) > policy["local_max_semantic_gap"]:
                    return "LOCAL_SEMANTIC_GAP"
    elif (req.pinned_model_key != model.model_key and model.model_key not in req.preferred_model_keys
          and not _profile(model, req.task_class).get("quality_gate_passed")):
        return "CENTRAL_NOT_BENCHMARKED"
    return None


# Selection score among models that passed every hard gate (docs/MODEL_ROUTING.md):
#   score = 0.40*Q + 0.25*E + 0.20*L + 0.10*A + 0.05*F + P
# Q quality      benchmark mandatory pass rate for this task class (0.5 when not benchmarked yet)
# E efficiency   1 - expected central tokens / largest among candidates (local models: 1, no central spend)
# L latency      1 - p90 latency / slowest candidate's p90 (0.5 when unknown)
# A availability measured availability (1.0 AVAILABLE, 0.5 DEGRADED when not measured)
# F context fit  1 - (context + output tokens) / context window
# P preference   0.05 * (n - i) / n for the i-th of n operator-preferred models, else 0
WEIGHTS = {"Q": 0.40, "E": 0.25, "L": 0.20, "A": 0.10, "F": 0.05}
BENCHMARK_PRIOR_SAMPLES = 10
PREFERENCE_BONUS = 0.05


def score_candidates(models: list[ModelRegistry], req: RouteRequest) -> list[dict]:
    """Component scores and total for each eligible model, best first (ties: preference order, then key)."""
    profiles = {m.model_registry_id: _profile(m, req.task_class) for m in models}

    def central_tokens(m: ModelRegistry) -> float | None:
        return 0.0 if m.locality == "LOCAL" else profiles[m.model_registry_id].get("expected_central_tokens")

    known_tokens = [t for t in (central_tokens(m) for m in models) if t is not None]
    max_tokens = max(known_tokens, default=0.0)
    known_p90 = [float(p["latency_p90_ms"]) for p in profiles.values() if p.get("latency_p90_ms")]
    max_p90 = max(known_p90, default=0.0)
    need = req.required_context_tokens + req.max_output_tokens
    rows: list[dict[str, Any]] = []
    for m in models:
        prof = profiles[m.model_registry_id]
        tokens = central_tokens(m)
        q = float(prof.get("mandatory_pass_rate", 0.5)) if prof else 0.5
        e = 1.0 if tokens == 0 else (0.5 if tokens is None or max_tokens <= 0 else 1 - float(tokens) / max_tokens)
        lat = prof.get("latency_p90_ms")
        lscore = 0.5 if not lat or max_p90 <= 0 else 1 - float(lat) / max_p90
        a = float(prof["availability"]) if "availability" in prof else (1.0 if m.availability_state == "AVAILABLE" else 0.5)
        f = max(0.0, 1 - need / m.context_window) if m.context_window else 0.0
        n = len(req.preferred_model_keys)
        pref = (PREFERENCE_BONUS * (n - req.preferred_model_keys.index(m.model_key)) / n
                if m.model_key in req.preferred_model_keys else 0.0)
        components = {"Q": round(q, 4), "E": round(e, 4), "L": round(lscore, 4), "A": round(a, 4), "F": round(f, 4)}
        total = sum(WEIGHTS[k] * v for k, v in components.items()) + pref
        rows.append({"model": m, "components": components, "preference": round(pref, 4), "score": round(total, 4)})
    order = {k: i for i, k in enumerate(req.preferred_model_keys)}
    rows.sort(key=lambda r: (-r["score"], order.get(r["model"].model_key, len(order)), r["model"].model_key))
    return rows


def record_outcome(db: Session, model_call_id: str, passed: bool) -> None:
    """Feed a finished evaluation back into the model's benchmark profile (rolling, last 50 outcomes)."""
    from .models import ModelCall

    call = db.get(ModelCall, model_call_id)
    if call is None or call.route_decision_id is None:
        return
    decision = db.get(RouteDecision, call.route_decision_id)
    if decision is None or not decision.selected_model_registry_id:
        return
    model = db.get(ModelRegistry, decision.selected_model_registry_id)
    if model is None:
        return
    profiles = dict(model.benchmark_profile or {})
    prof = dict(profiles.get(decision.task_class) or {})
    window = 50
    # A benchmarked profile counts as BENCHMARK_PRIOR_SAMPLES observations, so one flaky call cannot erase it.
    prior_samples = int(prof.get("samples", BENCHMARK_PRIOR_SAMPLES if prof.get("quality_gate_passed") else 0))
    samples = min(prior_samples + 1, window)
    prior = float(prof.get("mandatory_pass_rate", 0.5))
    prof["mandatory_pass_rate"] = round(prior + ((1.0 if passed else 0.0) - prior) / samples, 4)
    if call.latency_ms:
        old = float(prof.get("latency_p90_ms", call.latency_ms))
        prof["latency_p90_ms"] = round(max(call.latency_ms, old * 0.9 + call.latency_ms * 0.1))
    usage = (call.raw_usage_json or {})
    if model.locality == "CENTRAL" and isinstance(usage.get("input_tokens"), int):
        old_tokens = float(prof.get("expected_central_tokens", usage["input_tokens"]))
        prof["expected_central_tokens"] = round(old_tokens + (usage["input_tokens"] + int(usage.get("output_tokens") or 0)
                                                              - old_tokens) / samples)
    prof["samples"] = samples
    profiles[decision.task_class] = prof
    model.benchmark_profile = profiles


def route(db: Session, req: RouteRequest, *, fallback_from: RouteDecision | None = None,
          fallback_reason: str | None = None) -> RouteDecision:
    """Select a model and persist the decision (selection or refusal). Raises RoutingError on refusal."""
    if req.task_class not in TASK_CLASSES or req.data_class not in DATA_CLASSES:
        raise ValueError("unknown task_class or data_class")
    policy_row = ensure_policy(db)
    policy = policy_row.config_json
    now = utcnow()
    excluded: set[str] = set()
    status_ok = "SELECTED"
    if fallback_from is not None:
        hops = 0
        cursor: RouteDecision | None = fallback_from
        while cursor is not None:
            if cursor.selected_model_registry_id:
                excluded.add(cursor.selected_model_registry_id)
            hops += 1 if cursor.fallback_from_decision_id else 0
            cursor = db.get(RouteDecision, cursor.fallback_from_decision_id) if cursor.fallback_from_decision_id else None
        status_ok = "FALLBACK_SELECTED"
    models = db.scalars(select(ModelRegistry).order_by(ModelRegistry.model_key)).all()
    excluded |= {m.model_registry_id for m in models if m.model_key in req.excluded_model_keys}
    if req.pinned_model_key:
        models = [m for m in models if m.model_key == req.pinned_model_key]
    centrals = [_profile(m, req.task_class) for m in models if m.locality == "CENTRAL" and _profile(m, req.task_class).get("quality_gate_passed")]
    best_central = {
        "mandatory_pass_rate": max((p.get("mandatory_pass_rate", 0) for p in centrals), default=0),
        "semantic_score": max((p.get("semantic_score", 0) for p in centrals), default=0),
    } if centrals else {}
    rejected, eligible = [], []
    for model in models:
        reason = _gate(model, req, policy, now, best_central, excluded)
        (rejected.append({"model_key": model.model_key, "version": model.immutable_model_version, "reason": reason})
         if reason else eligible.append(model))
    scored = score_candidates(eligible, req)
    eligible = [row["model"] for row in scored]
    ranking = [{"model_key": r["model"].model_key, "version": r["model"].immutable_model_version,
                "locality": r["model"].locality, "score": r["score"], "components": r["components"],
                "preference": r["preference"]} for r in scored]

    if fallback_from is not None and (fallback_reason not in policy["fallback_reasons"] or hops >= policy["max_fallbacks_per_stage"]):
        selected, status, reason_code = None, "HUMAN_REQUIRED", (
            "FALLBACK_LIMIT_REACHED" if fallback_reason in policy["fallback_reasons"] else "FALLBACK_REASON_NOT_ALLOWED")
        rationale = f"fallback refused ({fallback_reason}); one fallback per stage, only on {policy['fallback_reasons']}"
    elif eligible:
        selected, status = eligible[0], status_ok
        reason_code = "PINNED_BY_CONFIG" if req.pinned_model_key else "SCORED_BEST" if req.preferred_model_keys else (
            "LOCAL_BENCHMARK_ELIGIBLE" if selected.locality == "LOCAL" else "CENTRAL_REQUIRED_OR_BEST")
        top = scored[0]
        rationale = (f"{selected.model_key}@{selected.immutable_model_version} ({selected.locality}) passed all hard gates; "
                     f"score {top['score']} = 0.40*Q{top['components']['Q']} + 0.25*E{top['components']['E']} "
                     f"+ 0.20*L{top['components']['L']} + 0.10*A{top['components']['A']} + 0.05*F{top['components']['F']}"
                     f" + pref {top['preference']}; rank 1 of {len(eligible)}")
        if req.pinned_model_key and not _profile(selected, req.task_class).get("quality_gate_passed"):
            rationale += "; pinned by operator configuration without a benchmark quality profile (recorded, not hidden)"
    else:
        selected = None
        status = "HUMAN_REQUIRED" if req.risk_class == "HIGH" else "MODEL_UNAVAILABLE"
        reason_code = "NO_ELIGIBLE_MODEL"
        rationale = "no registered model passes the hard eligibility gates; privacy/quality are never downgraded"
    decision = RouteDecision(
        project_id=req.project_id, task_id=req.task_id, execution_id=req.execution_id, stage=req.stage,
        task_class=req.task_class, risk_class=req.risk_class, data_class=req.data_class,
        requested_capabilities=sorted(req.capabilities),
        required_context_tokens=req.required_context_tokens + req.max_output_tokens,
        routing_policy_version=policy_row.version,
        selected_model_registry_id=selected.model_registry_id if selected else None,
        fallback_from_decision_id=fallback_from.route_decision_id if fallback_from else None,
        rejected_candidates=rejected, ranking=ranking, reason_code=reason_code, rationale=rationale,
        decision_status=status,
        decision_hash=canonical_hash({"req": req.__dict__, "selected": selected.model_registry_id if selected else None,
                                      "rejected": rejected, "policy": policy_row.config_hash,
                                      "fallback_from": fallback_from.route_decision_id if fallback_from else None}),
    )
    db.add(decision)
    db.flush()
    if selected is None:
        raise RoutingError(decision)
    return decision
