"""Routing under cross-domain, cross-dimension stress: domain x risk x data class x size x failures.

Exact winners depend on calibrated weights, so the matrix asserts the invariants that must hold for every request:
privacy and risk are never downgraded, the chosen model always fits, refusals are explicit, every decision is
explained, and outcomes feed back into later choices. Runs against an isolated model registry.
"""
from __future__ import annotations

import itertools
from uuid import uuid4

import pytest
from sqlalchemy.orm import sessionmaker

from src.st_app.database import Base
from src.st_app.gateway import register_model
from src.st_app.models import ModelCall, Project, UserAccount
from src.st_app.routing import RouteRequest, RoutingError, record_outcome, route
from src.st_app.telemetry_models import DATA_CLASSES, ModelRegistry

ALL_CLASSES = ("CLASSIFY", "EXTRACT", "SUMMARIZE", "REQUIREMENT_ANALYSIS", "PLAN", "CODE", "REVIEW", "EVALUATE",
               "DIAGNOSE", "DESIGN")
CENTRAL_DATA = ["PROJECT_SHARED", "PUBLIC"] if "PUBLIC" in DATA_CLASSES else ["PROJECT_SHARED"]


def _profile(classes, pass_rate, semantic, tokens, latency, gate=True):
    return {c: {"quality_gate_passed": gate, "mandatory_pass_rate": pass_rate, "semantic_score": semantic,
                "expected_central_tokens": tokens, "latency_p90_ms": latency, "availability": 1.0} for c in classes}


FLEET = {
    # key: (locality, window, max_out, data classes, capabilities, profile)
    "local-small": ("LOCAL", 32_000, 8_192, list(DATA_CLASSES), ["text", "structured_output"],
                    _profile(("CLASSIFY", "EXTRACT", "SUMMARIZE"), 0.97, 0.88, 0, 900)),
    "central-cheap": ("CENTRAL", 128_000, 16_000, CENTRAL_DATA, ["text", "structured_output"],
                      _profile(ALL_CLASSES, 0.86, 0.84, 2_000, 700)),
    "central-strong": ("CENTRAL", 200_000, 32_000, CENTRAL_DATA, ["text", "structured_output", "tool_calls"],
                       _profile(ALL_CLASSES, 0.97, 0.93, 6_000, 2_500)),
    "central-long": ("CENTRAL", 1_000_000, 32_000, CENTRAL_DATA, ["text", "structured_output"],
                     _profile(ALL_CLASSES, 0.90, 0.88, 9_000, 4_000)),
}

# (domain, task_class, risk, context tokens, output tokens, capabilities)
DOMAINS = [
    ("backend-bugfix", "CODE", "STANDARD", 6_000, 2_000, ["structured_output"]),
    ("frontend-ui", "CODE", "STANDARD", 9_000, 3_000, ["structured_output"]),
    ("sql-migration", "CODE", "HIGH", 4_000, 2_000, ["structured_output"]),
    ("security-fix", "CODE", "HIGH", 5_000, 2_000, ["structured_output"]),
    ("docs-summary", "SUMMARIZE", "LOW", 3_000, 1_000, []),
    ("log-triage", "CLASSIFY", "LOW", 2_000, 300, ["structured_output"]),
    ("data-extraction", "EXTRACT", "STANDARD", 8_000, 2_000, ["structured_output"]),
    ("design-svg", "DESIGN", "STANDARD", 1_000, 6_000, []),
    ("requirements", "REQUIREMENT_ANALYSIS", "STANDARD", 5_000, 3_000, ["structured_output"]),
    ("review", "REVIEW", "STANDARD", 12_000, 2_000, ["structured_output"]),
]
# (constraint, data_class, context multiplier, extra capability)
CONSTRAINTS = [
    ("normal", "PROJECT_SHARED", 1, None),
    ("restricted-data", "TASK_RESTRICTED", 1, None),
    ("huge-context", "PROJECT_SHARED", 40, None),
    ("tool-calls", "PROJECT_SHARED", 1, "tool_calls"),
]
CASES = list(itertools.product(DOMAINS, CONSTRAINTS))  # 40 cases


@pytest.fixture
def fleet(postgres_engine):
    Base.metadata.create_all(postgres_engine)
    db = sessionmaker(bind=postgres_engine)()
    user = UserAccount(display_name="router")
    db.add(user)
    db.flush()
    project = Project(owner_user_id=user.user_id, name="routing", repository_path=".", is_authorized=True)
    db.add(project)
    db.flush()
    for key, (locality, window, max_out, classes, caps, profile) in FLEET.items():
        register_model(db, provider="openai" if locality == "CENTRAL" else "ollama", model_key=key, version="1",
                       locality=locality, context_window=window, max_output_tokens=max_out, data_classes=classes,
                       capabilities=caps, structured_output="structured_output" in caps,
                       tool_call_support="tool_calls" in caps, benchmark_profile=profile)
    db.commit()
    yield {"db": db, "project_id": project.project_id}
    db.close()


def _models(db) -> dict[str, ModelRegistry]:
    return {m.model_key: m for m in db.query(ModelRegistry).all()}


@pytest.mark.parametrize("domain, constraint", CASES, ids=[f"{d[0]}-{c[0]}" for d, c in CASES])
def test_routing_invariants_hold_across_the_matrix(fleet, domain, constraint):
    db, models = fleet["db"], _models(fleet["db"])
    name, task_class, risk, context, output, caps = domain
    _constraint, data_class, multiplier, extra = constraint
    req = RouteRequest(project_id=fleet["project_id"], stage=f"matrix-{name}", task_class=task_class, risk_class=risk,
                       data_class=data_class, capabilities=caps + ([extra] if extra else []),
                       required_context_tokens=context * multiplier, max_output_tokens=output)
    need = req.required_context_tokens + req.max_output_tokens
    try:
        decision = route(db, req)
    except RoutingError as refused:
        decision = refused.decision
        # Refusal is explicit and justified: no model could satisfy every hard gate.
        assert decision.decision_status in ("HUMAN_REQUIRED", "MODEL_UNAVAILABLE")
        assert decision.decision_status == ("HUMAN_REQUIRED" if risk == "HIGH" else "MODEL_UNAVAILABLE")
        assert len(decision.rejected_candidates) == len(models) and not decision.ranking
        for m in models.values():  # independently confirm that nothing was eligible
            ok_data = data_class in m.data_class_allowlist
            ok_fit = need <= m.context_window and output <= m.max_output_tokens
            ok_caps = set(req.capabilities) <= set(m.capabilities)
            ok_local = m.locality != "LOCAL" or (risk != "HIGH" and task_class in ("CLASSIFY", "EXTRACT", "SUMMARIZE"))
            assert not (ok_data and ok_fit and ok_caps and ok_local), f"{m.model_key} was eligible but refused"
        return
    chosen = next(m for m in models.values() if m.model_registry_id == decision.selected_model_registry_id)
    # Privacy: restricted data never leaves the machine.
    if data_class == "TASK_RESTRICTED":
        assert chosen.locality == "LOCAL"
    # Risk: auth/security/schema work is never local-only.
    if risk == "HIGH":
        assert chosen.locality == "CENTRAL"
    # Fit: context + output and every requested capability.
    assert need <= chosen.context_window and output <= chosen.max_output_tokens
    assert set(req.capabilities) <= set(chosen.capabilities)
    # Cost: a cheaper eligible local model wins the task classes it is benchmarked for.
    if task_class in ("CLASSIFY", "EXTRACT", "SUMMARIZE") and risk != "HIGH" and need <= 32_000 and extra is None:
        assert chosen.model_key == "local-small", decision.rationale
    # Explainability: ranking sorted by score; rejected candidates carry reasons.
    scores = [r["score"] for r in decision.ranking]
    assert scores == sorted(scores, reverse=True) and decision.ranking[0]["model_key"] == chosen.model_key
    assert all(r["reason"] for r in decision.rejected_candidates)
    assert "passed all hard gates" in decision.rationale


def test_unavailable_and_excluded_models_are_never_chosen(fleet):
    db = fleet["db"]
    models = _models(db)
    models["central-strong"].availability_state = "UNAVAILABLE"
    db.flush()
    req = RouteRequest(project_id=fleet["project_id"], stage="avail", task_class="CODE",
                       excluded_model_keys=["central-cheap"], max_output_tokens=2_000)
    decision = route(db, req)
    chosen = db.get(ModelRegistry, decision.selected_model_registry_id)
    assert chosen.model_key == "central-long"
    reasons = {r["model_key"]: r["reason"] for r in decision.rejected_candidates}
    assert reasons["central-strong"] == "UNAVAILABLE" and reasons["central-cheap"] == "ALREADY_ATTEMPTED"


def test_one_fallback_per_stage_then_a_human(fleet):
    db = fleet["db"]
    req = RouteRequest(project_id=fleet["project_id"], stage="fallback", task_class="CODE", max_output_tokens=2_000)
    first = route(db, req)
    second = route(db, req, fallback_from=first, fallback_reason="TIMEOUT")
    assert second.decision_status == "FALLBACK_SELECTED"
    assert second.selected_model_registry_id != first.selected_model_registry_id
    with pytest.raises(RoutingError) as limit:
        route(db, req, fallback_from=second, fallback_reason="TIMEOUT")
    assert limit.value.decision.reason_code == "FALLBACK_LIMIT_REACHED"
    with pytest.raises(RoutingError) as not_allowed:
        route(db, req, fallback_from=first, fallback_reason="OUTPUT_SCHEMA_INVALID")
    assert not_allowed.value.decision.reason_code == "FALLBACK_REASON_NOT_ALLOWED"


def test_one_flaky_failure_does_not_erase_a_benchmark(fleet):
    db = fleet["db"]
    req = RouteRequest(project_id=fleet["project_id"], stage="flaky", task_class="PLAN", max_output_tokens=2_000,
                       pinned_model_key="central-cheap")
    decision = route(db, req)
    call = ModelCall(project_id=fleet["project_id"], stage="flaky", provider_id="openai", model_id="central-cheap",
                     execution_class="CENTRAL", request_hash=uuid4().hex, route_decision_id=decision.route_decision_id,
                     status="SUCCEEDED", latency_ms=500)
    db.add(call)
    db.flush()
    record_outcome(db, call.model_call_id, passed=False)
    rate = _models(db)["central-cheap"].benchmark_profile["PLAN"]["mandatory_pass_rate"]
    assert 0.7 < rate < 0.86  # moved toward the failure, weighted against ten benchmark observations


def test_recorded_failures_shift_later_choices(fleet):
    db = fleet["db"]
    req = RouteRequest(project_id=fleet["project_id"], stage="learn", task_class="REVIEW", max_output_tokens=2_000)
    before = route(db, req)
    winner = db.get(ModelRegistry, before.selected_model_registry_id).model_key
    pinned = RouteRequest(project_id=fleet["project_id"], stage="learn", task_class="REVIEW", max_output_tokens=2_000,
                          pinned_model_key=winner)  # every failure is charged to the model that produced it
    for _ in range(10):
        decision = route(db, pinned)
        call = ModelCall(project_id=fleet["project_id"], stage="learn", provider_id="openai",
                         model_id=winner, execution_class="CENTRAL", request_hash=uuid4().hex,
                         route_decision_id=decision.route_decision_id, status="SUCCEEDED", latency_ms=500)
        db.add(call)
        db.flush()
        record_outcome(db, call.model_call_id, passed=False)
    db.flush()
    after = route(db, req)
    assert db.get(ModelRegistry, after.selected_model_registry_id).model_key != winner
    assert _models(db)[winner].benchmark_profile["REVIEW"]["mandatory_pass_rate"] < 0.5
