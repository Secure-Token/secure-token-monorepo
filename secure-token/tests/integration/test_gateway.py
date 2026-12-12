"""Children 03/08/10/13/14: ProviderGateway metering, routing v1, retries, budgets, append-only telemetry."""
from __future__ import annotations

import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from src.st_app import core_llm
from src.st_app.database import SessionLocal
from src.st_app.gateway import (
    BudgetExceeded,
    CallRequest,
    GatewayError,
    ProviderGateway,
    register_model,
)
from src.st_app.main import app
from src.st_app.metrics import usage_report
from src.st_app.models import ModelCall, Task, TokenUsageSnapshot
from src.st_app.telemetry_models import RouteDecision
from tests.support import provision_user, user_client


def openai_ok(prompt_tokens=100, completion_tokens=20, cached=None, reasoning=None, text_out="ok"):
    usage = {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
             "total_tokens": prompt_tokens + completion_tokens}
    if cached is not None:
        usage["prompt_tokens_details"] = {"cached_tokens": cached}
    if reasoning is not None:
        usage["completion_tokens_details"] = {"reasoning_tokens": reasoning}
    return {"id": "req-1", "choices": [{"message": {"content": text_out}}], "usage": usage}


def http_error(status, retry_after=None):
    headers = {"retry-after": str(retry_after)} if retry_after is not None else {}
    response = httpx.Response(status, headers=headers, request=httpx.Request("POST", "https://provider.test"))
    return httpx.HTTPStatusError("provider error", request=response.request, response=response)


class ScriptedAdapter:
    """Plays back a script of responses/exceptions and records what each call saw."""

    def __init__(self, script, on_call=None):
        self.script = list(script)
        self.calls = []
        self.on_call = on_call

    def infer(self, prompt, model, timeout_seconds=30.0, max_output_tokens=None, response_schema=None, temperature=None):
        self.calls.append({"prompt": prompt, "model": model, "max_output_tokens": max_output_tokens})
        if self.on_call:
            self.on_call()
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


@pytest.fixture
def world():
    """A project/task plus a registry: two benchmarked central models and one benchmarked local model."""
    user_id, _ = provision_user("Gateway owner")
    tag = uuid4().hex[:8]
    with SessionLocal() as db:
        from src.st_app.models import Project
        project = Project(owner_user_id=user_id, name=f"gw-{tag}", repository_path=".", is_authorized=True)
        db.add(project)
        db.flush()
        task = Task(project_id=project.project_id, user_id=user_id, raw_request="do it", state="CREATED")
        db.add(task)
        db.flush()
        profile = {"CODE": {"quality_gate_passed": True, "critical_recall": 1.0, "mandatory_pass_rate": 0.98,
                            "semantic_score": 0.9, "expected_central_tokens": 5000, "latency_p90_ms": 4000,
                            "availability": 0.99},
                   "SUMMARIZE": {"quality_gate_passed": True, "critical_recall": 1.0, "mandatory_pass_rate": 0.98,
                                 "semantic_score": 0.90, "expected_central_tokens": 800, "latency_p90_ms": 1500,
                                 "availability": 0.99}}
        register_model(db, provider="openai", model_key=f"central-a-{tag}", version="2026-01", locality="CENTRAL",
                       context_window=128000, max_output_tokens=8192, data_classes=["PUBLIC", "PROJECT_SHARED"],
                       capabilities=["structured_output"], structured_output=True, benchmark_profile=profile)
        slower = json.loads(json.dumps(profile))
        slower["CODE"]["latency_p90_ms"] = 9000
        register_model(db, provider="openai", model_key=f"central-b-{tag}", version="2026-01", locality="CENTRAL",
                       context_window=128000, max_output_tokens=8192, data_classes=["PUBLIC", "PROJECT_SHARED"],
                       capabilities=["structured_output"], structured_output=True, benchmark_profile=slower)
        register_model(db, provider="ollama", model_key=f"local-{tag}", version="q4", locality="LOCAL",
                       context_window=32768, max_output_tokens=4096,
                       data_classes=["PUBLIC", "PROJECT_SHARED", "TASK_RESTRICTED", "SENSITIVE"],
                       benchmark_profile={"SUMMARIZE": {"quality_gate_passed": True, "critical_recall": 1.0,
                                                        "mandatory_pass_rate": 0.97, "semantic_score": 0.88,
                                                        "latency_p90_ms": 2500, "availability": 0.95}})
        db.commit()
        yield {"project_id": project.project_id, "task_id": task.task_id, "tag": tag, "user_id": user_id}
    # registry rows are global; disable this test's models so other tests' routing is unaffected
    with SessionLocal() as db:
        db.execute(text("UPDATE model_registry SET enabled = FALSE WHERE model_key LIKE :t"), {"t": f"%-{tag}"})
        db.commit()


def gateway(adapter, sleeps=None):
    return ProviderGateway(adapters={"openai": adapter, "ollama": adapter},
                           sleep=(sleeps.append if sleeps is not None else (lambda _s: None)),
                           jitter=lambda: 0.5)


def request(world, **overrides):
    base = {"project_id": world["project_id"], "task_id": world["task_id"], "stage": "IMPLEMENTATION",
            "task_class": "CODE", "prompt": "secret-free prompt body", "max_output_tokens": 512}
    base.update(overrides)
    return CallRequest(**base)


def calls_for(task_id):
    with SessionLocal() as db:
        rows = db.execute(select(ModelCall, TokenUsageSnapshot)
                          .outerjoin(TokenUsageSnapshot, TokenUsageSnapshot.model_call_id == ModelCall.model_call_id)
                          .where(ModelCall.task_id == task_id).order_by(ModelCall.attempt_no)).all()
        for call, usage in rows:
            db.expunge(call)
            if usage is not None:
                db.expunge(usage)
        return rows


# ------------------------------------------------------------------ recording & normalization
def test_call_row_is_committed_before_the_network_call_and_prompt_is_never_stored(world):
    seen = {}

    def check_row_exists():
        with SessionLocal() as db:
            seen["rows"] = db.scalars(select(ModelCall).where(ModelCall.task_id == world["task_id"])).all()
            seen["status"] = [r.status for r in seen["rows"]]

    result = gateway(ScriptedAdapter([openai_ok(cached=40, reasoning=5)], on_call=check_row_exists)).call(request(world))
    assert seen["status"] == ["IN_PROGRESS"]
    (call, usage), = calls_for(world["task_id"])
    assert call.status == "SUCCEEDED" and call.model_call_id == result.model_call_id
    assert call.execution_class == "CENTRAL" and call.stage == "IMPLEMENTATION" and call.route_decision_id
    assert call.prompt_hash and "secret-free prompt body" not in json.dumps(
        {k: str(v) for k, v in vars(call).items() if not k.startswith("_")})
    assert (usage.usage_status, usage.input_tokens, usage.output_tokens) == ("REPORTED", 100, 20)
    assert (usage.cached_input_tokens, usage.reasoning_tokens, usage.total_tokens) == (40, 5, 120)  # subsets, not added
    assert usage.estimated_input_tokens is not None and usage.tokenizer_id == "utf8-bytes-div4"


def test_missing_usage_stays_null_and_lowers_coverage(world):
    gateway(ScriptedAdapter([{"choices": [{"message": {"content": "ok"}}]}])).call(request(world))
    gateway(ScriptedAdapter([openai_ok()])).call(request(world))
    rows = calls_for(world["task_id"])
    missing = [u for _, u in rows if u.usage_status == "NOT_REPORTED"]
    assert len(missing) == 1 and missing[0].input_tokens is None and missing[0].output_tokens is None
    with SessionLocal() as db:
        report = usage_report(db, world["project_id"])
    assert report["central"]["total_tokens"] == 120  # the unknown call contributes nothing, not zero-by-coercion
    assert report["central"]["unknown_usage_calls"] == 1
    assert report["usage_coverage"]["value"] == 0.5 and not report["usage_coverage"]["certified"]


# ------------------------------------------------------------------ retries, fallback, repair
def test_transient_errors_retry_twice_with_backoff_then_succeed(world):
    sleeps = []
    gateway(ScriptedAdapter([http_error(503), http_error(429, retry_after=30), openai_ok()]), sleeps).call(request(world))
    rows = calls_for(world["task_id"])
    assert [c.attempt_no for c, _ in rows] == [1, 2, 3]
    assert [c.status for c, _ in rows] == ["FAILED", "FAILED", "SUCCEEDED"]
    assert rows[1][0].parent_call_id == rows[0][0].model_call_id and rows[2][0].parent_call_id == rows[1][0].model_call_id
    assert [c.error_class for c, _ in rows[:2]] == ["MODEL_UNAVAILABLE", "MODEL_RATE_LIMIT"]
    assert sleeps == [1.0, 30.0]  # 1s base (jitter centred) then Retry-After honoured over the 4s backoff


def test_exhausted_retries_fall_back_once_then_stop(world):
    adapter = ScriptedAdapter([httpx.ReadTimeout("t")] * 3 + [openai_ok()])
    result = gateway(adapter).call(request(world))
    rows = calls_for(world["task_id"])
    assert [c.status for c, _ in rows] == ["TIMEOUT", "TIMEOUT", "TIMEOUT", "SUCCEEDED"]
    assert rows[3][0].model_id != rows[0][0].model_id  # fallback model
    with SessionLocal() as db:
        decisions = db.scalars(select(RouteDecision).where(RouteDecision.task_id == world["task_id"])
                               .order_by(RouteDecision.created_at)).all()
    assert [d.decision_status for d in decisions] == ["SELECTED", "FALLBACK_SELECTED"]
    assert result.route_decision_id == decisions[1].route_decision_id

    with pytest.raises(GatewayError) as exc:  # second exhaustion: the stage gets no second fallback
        gateway(ScriptedAdapter([httpx.ReadTimeout("t")] * 6)).call(request(world))
    assert exc.value.error_class == "MODEL_TIMEOUT" and "fallback refused" in str(exc.value)


def test_non_transient_error_is_not_retried(world):
    with pytest.raises(GatewayError) as exc:
        gateway(ScriptedAdapter([http_error(400)])).call(request(world))
    assert exc.value.error_class == "PROVIDER_FAILURE"
    assert [c.status for c, _ in calls_for(world["task_id"])] == ["FAILED"]


def test_invalid_structured_output_gets_exactly_one_repair(world):
    adapter = ScriptedAdapter([openai_ok(text_out="nope"), openai_ok(text_out="still nope")])
    with pytest.raises(GatewayError) as exc:
        gateway(adapter).call(request(world, validator=lambda t: t.startswith("{")))
    assert exc.value.error_class == "OUTPUT_SCHEMA_INVALID"
    rows = calls_for(world["task_id"])
    assert [c.status for c, _ in rows] == ["INVALID_RESPONSE", "INVALID_RESPONSE"]
    assert all(u.usage_status == "REPORTED" for _, u in rows)  # failed attempts still count


# ------------------------------------------------------------------ budgets and preflight
class Budget:
    def __init__(self, remaining):
        self.remaining = remaining
        self.settled = []

    def reserve(self, locality, tokens):
        if tokens > self.remaining:
            raise BudgetExceeded(f"{locality} reservation {tokens} exceeds remaining {self.remaining}")
        self.remaining -= tokens
        return tokens

    def settle(self, reservation, actual):
        self.settled.append(actual)
        if actual is not None:
            self.remaining += reservation - actual


def test_budget_is_reserved_before_the_call_and_refusal_makes_no_call(world):
    adapter = ScriptedAdapter([openai_ok()])
    with pytest.raises(BudgetExceeded):
        gateway(adapter).call(request(world, budget=Budget(100)))
    assert adapter.calls == [] and calls_for(world["task_id"]) == []
    budget = Budget(10_000)
    gateway(ScriptedAdapter([{"choices": [{"message": {"content": "ok"}}]}])).call(request(world, budget=budget))
    assert budget.settled == [None]  # unknown actual usage keeps the full reservation (never treated as zero)


def test_preflight_runs_before_every_attempt(world):
    state = {"revoked": False}

    def grant_check(_locality: str) -> None:
        if state["revoked"]:
            raise GatewayError("PERMISSION_DENIED", "agent grant revoked")

    def revoke_during_first_call():
        state["revoked"] = True

    adapter = ScriptedAdapter([http_error(503), openai_ok()], on_call=revoke_during_first_call)
    with pytest.raises(GatewayError) as exc:
        gateway(adapter).call(request(world, preflight=[grant_check]))
    assert exc.value.error_class == "PERMISSION_DENIED" and len(adapter.calls) == 1


# ------------------------------------------------------------------ routing v1
def test_routing_gates_privacy_risk_and_benchmark(world):
    tag = world["tag"]
    # SENSITIVE data may only go to a model approved for it: the local model.
    result = gateway(ScriptedAdapter([{"response": "ok", "prompt_eval_count": 9, "eval_count": 2}])).call(
        request(world, task_class="SUMMARIZE", data_class="SENSITIVE"))
    assert result.model_key == f"local-{tag}" and result.locality == "LOCAL"
    # Low-risk summarization prefers the benchmark-eligible local model (zero central tokens).
    result = gateway(ScriptedAdapter([{"response": "ok", "prompt_eval_count": 9, "eval_count": 2}])).call(
        request(world, task_class="SUMMARIZE"))
    assert result.locality == "LOCAL"
    # High risk never runs local-only; with no eligible central for SENSITIVE data a human is required.
    with pytest.raises(GatewayError) as exc:
        gateway(ScriptedAdapter([])).call(request(world, task_class="SUMMARIZE", data_class="SENSITIVE", risk_class="HIGH"))
    assert exc.value.error_class == "HUMAN_REQUIRED"
    # A task class nobody is benchmarked for is refused, not silently routed.
    with pytest.raises(GatewayError) as exc:
        gateway(ScriptedAdapter([])).call(request(world, task_class="DIAGNOSE"))
    assert exc.value.error_class == "MODEL_UNAVAILABLE"
    with SessionLocal() as db:
        refused = db.scalars(select(RouteDecision).where(RouteDecision.task_id == world["task_id"],
                                                         RouteDecision.selected_model_registry_id.is_(None))).all()
    assert {d.decision_status for d in refused} == {"HUMAN_REQUIRED", "MODEL_UNAVAILABLE"}
    assert any(r["reason"] == "HIGH_RISK_LOCAL_FORBIDDEN" for d in refused for r in d.rejected_candidates)


def test_context_window_gate(world):
    with pytest.raises(GatewayError) as exc:
        gateway(ScriptedAdapter([])).call(request(world, task_class="SUMMARIZE", data_class="SENSITIVE",
                                                  prompt="x" * 200_000))
    assert exc.value.error_class == "MODEL_UNAVAILABLE"


# ------------------------------------------------------------------ append-only telemetry
def test_finalized_calls_and_usage_rows_are_immutable(world):
    gateway(ScriptedAdapter([openai_ok()])).call(request(world))
    (call, usage), = calls_for(world["task_id"])
    for statement, params in (
        ("UPDATE model_call SET status = 'FAILED' WHERE model_call_id = :i", {"i": call.model_call_id}),
        ("DELETE FROM model_call WHERE model_call_id = :i", {"i": call.model_call_id}),
        ("UPDATE token_usage_snapshot SET input_tokens = 0 WHERE usage_id = :i", {"i": usage.usage_id}),
        ("DELETE FROM token_usage_snapshot WHERE usage_id = :i", {"i": usage.usage_id}),
    ):
        with SessionLocal() as db, pytest.raises(DBAPIError, match="append-only|immutable"):
            db.execute(text(statement), params)


# ------------------------------------------------------------------ Core helpers are metered
def test_core_helpers_go_through_the_gateway(world, monkeypatch):
    adapter = ScriptedAdapter([{"response": json.dumps({"x": 1}),
                                "prompt_eval_count": 5, "eval_count": 3},
                               {"response": "not json", "prompt_eval_count": 5, "eval_count": 3},
                               {"response": "still not json", "prompt_eval_count": 5, "eval_count": 3}])
    monkeypatch.setattr(core_llm, "GATEWAY", gateway(adapter))
    ctx = core_llm.ModelContext(project_id=world["project_id"], task_id=world["task_id"])
    schema = {"type": "object", "required": ["x"]}
    ok = asyncio.run(core_llm.generate(ctx, stage="INTAKE", task_class="EXTRACT", prompt="hi",
                                       call_role="REQUIREMENT_ANALYST", schema=schema, template_version="t/v1"))
    assert json.loads(ok.text) == {"x": 1}
    with pytest.raises(ValueError):  # output that never matches the schema: one repair, then stop
        asyncio.run(core_llm.generate(ctx, stage="ARTIFACT_GENERATION", task_class="EXTRACT", prompt="docs",
                                      call_role="DOC_GENERATOR", schema=schema, template_version="docs/v1"))
    rows = calls_for(world["task_id"])
    assert len(rows) == 3 and {c.execution_class for c, _ in rows} == {"LOCAL"}
    assert {c.stage for c, _ in rows} == {"INTAKE", "ARTIFACT_GENERATION"}


# ------------------------------------------------------------------ role-filtered usage API
def test_usage_api_is_role_filtered(tmp_path):
    from tests.integration.test_identity_rbac import (
        enroll_totp_and_reauth,
        invite_and_join,
        new_project,
    )
    owner = user_client(app, "Usage owner")
    project_id = new_project(owner, tmp_path, "usage")
    enroll_totp_and_reauth(owner)

    def join(role, name):
        return invite_and_join(owner, project_id, role, name)

    member, viewer = join("MEMBER", "Usage member"), join("VIEWER", "Usage viewer")
    with SessionLocal() as db:
        mine = Task(project_id=project_id, user_id=member.user_id, raw_request="m", state="CREATED")
        theirs = Task(project_id=project_id, user_id=owner.user_id, raw_request="o", state="CREATED")
        db.add_all([mine, theirs])
        db.flush()
        for task in (mine, theirs):
            call = ModelCall(project_id=project_id, task_id=task.task_id, stage="IMPLEMENTATION", provider_id="openai",
                             model_id="m", execution_class="CENTRAL", request_hash="0" * 64, status="SUCCEEDED")
            db.add(call)
            db.flush()
            db.add(TokenUsageSnapshot(model_call_id=call.model_call_id, usage_status="REPORTED",
                                      usage_provenance="PROVIDER_REPORTED", input_tokens=10, output_tokens=5,
                                      total_tokens=15, breakdown_json={}))
        db.commit()
        mine_id, theirs_id = mine.task_id, theirs.task_id
    full = owner.get(f"/api/v1/projects/{project_id}/usage").json()
    assert set(full["breakdown"]["task"]) == {mine_id, theirs_id} and full["central"]["total_tokens"] == 30
    member_view = member.get(f"/api/v1/projects/{project_id}/usage").json()
    assert set(member_view["breakdown"]["task"]) == {mine_id} and member_view["central"]["total_tokens"] == 30
    viewer_view = viewer.get(f"/api/v1/projects/{project_id}/usage").json()
    assert "breakdown" not in viewer_view and viewer_view["detail"] == "aggregate-only"
    assert member.get(f"/api/v1/tasks/{theirs_id}/usage").status_code == 403
    assert len(member.get(f"/api/v1/tasks/{mine_id}/usage").json()["calls"]) == 1
    outsider = user_client(app, "Outsider")
    assert outsider.get(f"/api/v1/projects/{project_id}/usage").status_code == 404
